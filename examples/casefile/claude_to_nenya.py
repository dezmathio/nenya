#!/usr/bin/env python3
"""Convert a Claude Code session transcript JSONL into Nenya v0.1 events.

Official location: ~/.claude/projects/<sanitized-cwd>/<sessionId>.jsonl
(https://code.claude.com/docs/en/sessions). The entry format is internal to
Claude Code and can change between releases; this importer parses documented
shapes defensively (type, uuid, timestamp, sessionId, cwd, message.content
as a string or as text/thinking/tool_use/tool_result blocks, optional
toolUseResult and message.usage).

UNTESTED ON REAL CLAUDE CODE DATA. Validated only against
fixtures/claude_synthetic.jsonl, which was built from the published format
notes. Do not treat output from this adapter as production-complete until a
real ~/.claude/projects transcript has been converted.

Usage:
  python3 claude_to_nenya.py fixtures/claude_synthetic.jsonl -o traces/claude/synthetic.jsonl
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from nenya_common import (
    SCHEMA_VERSION,
    EventWriter,
    canonical_tool,
    extract_exit,
    new_id,
    parse_maybe_json,
    tool_attrs,
)

AGENT = "claude-code"
# Official docs: format is internal and may change.
UNTESTED_NOTE = "untested-on-real-claude-transcripts"


def _blocks(content: Any) -> list[Any]:
    if content is None:
        return []
    if isinstance(content, list):
        return content
    return [content]


def _text_of(content: Any) -> str:
    parts: list[str] = []
    for b in _blocks(content):
        if isinstance(b, str):
            parts.append(b)
        elif isinstance(b, dict) and b.get("type") in (None, "text") and isinstance(b.get("text"), str):
            parts.append(b["text"])
        elif isinstance(b, dict) and isinstance(b.get("text"), str) and b.get("type") not in ("tool_use", "tool_result", "thinking"):
            parts.append(b["text"])
    return "\n".join(parts).strip()


def convert_file(src: Path, out: Path) -> dict[str, Any]:
    recs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for line in src.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(rec, dict):
            continue
        uid = rec.get("uuid")
        # Transcripts may rewrite the same uuid; keep the last occurrence.
        if isinstance(uid, str):
            recs = [r for r in recs if r.get("uuid") != uid]
        recs.append(rec)

    session_id = "synthetic"
    cwd = None
    t0 = None
    for rec in recs:
        session_id = str(rec.get("sessionId") or rec.get("session_id") or session_id)
        cwd = rec.get("cwd") or cwd
        t0 = rec.get("timestamp") or t0

    writer = EventWriter(out, blobs_dir=out.parent / "blobs", trace_id=f"trace_{session_id}")
    run_id = new_id("run")
    agent_id = new_id("s")
    writer.emit(
        ts=t0,
        kind="run",
        phase="start",
        span_id=run_id,
        parent_id=None,
        status="running",
        schema_version=SCHEMA_VERSION,
        attrs={
            "agent.default": AGENT,
            "cursor.source_kind": "claude-transcript",
            "cursor.source": str(src),
            "cursor.project_dir": cwd,
            "nenya.adapter_note": UNTESTED_NOTE,
        },
    )
    writer.emit(
        ts=t0,
        kind="agent",
        phase="start",
        span_id=agent_id,
        parent_id=run_id,
        status="running",
        agent=AGENT,
        attrs={"task": "claude-session"},
    )

    llm_id: str | None = None
    open_tools: dict[str, dict[str, Any]] = {}
    last_ts = t0
    model = None

    def ensure_llm(ts: Any, attrs: dict[str, Any] | None = None) -> str:
        nonlocal llm_id
        if llm_id:
            return llm_id
        llm_id = new_id("s")
        writer.emit(ts=ts, kind="llm_call", phase="start", span_id=llm_id, parent_id=agent_id, status="running", agent=AGENT, attrs=attrs or {"gen_ai.system": AGENT})
        return llm_id

    def end_llm(ts: Any, status: str = "ok", attrs: dict[str, Any] | None = None) -> None:
        nonlocal llm_id
        if not llm_id:
            return
        writer.emit(ts=ts, kind="llm_call", phase="end", span_id=llm_id, parent_id=agent_id, status=status, agent=AGENT, attrs=attrs or {})
        llm_id = None

    def start_tool(ts: Any, name: str, tool_input: Any, call_id: str) -> str:
        if call_id in open_tools and not open_tools[call_id].get("ended"):
            return open_tools[call_id]["span_id"]
        span = new_id("s")
        parent = llm_id or agent_id
        attrs = tool_attrs(name, tool_input, {"gen_ai.tool.call.id": call_id})
        writer.emit(ts=ts, kind="tool_call", phase="start", span_id=span, parent_id=parent, status="running", agent=AGENT, attrs=attrs)
        open_tools[call_id] = {"span_id": span, "parent_id": parent, "name": name, "ended": False, "attrs": attrs}
        return span

    def end_tool(ts: Any, call_id: str, output: Any, is_error: bool = False) -> None:
        rec = open_tools.get(call_id)
        parsed = parse_maybe_json(output)
        code = extract_exit(parsed)
        if code is None and isinstance(parsed, dict):
            code = extract_exit(parsed.get("toolUseResult") or parsed)
        if code is None and isinstance(output, str):
            code = extract_exit(output)
        # Claude Code marks tool_result.is_error when the command failed; treat
        # that as a non-zero exit when the transcript did not carry a numeric code.
        if code is None and is_error:
            code = 1
        status = "error" if is_error or (code not in (None, 0)) else "ok"
        attrs = dict((rec or {}).get("attrs") or {})
        if output is not None:
            attrs["tool.output"] = output if isinstance(output, str) else json.dumps(parsed, ensure_ascii=False)
        if code is not None:
            attrs["exit_code"] = code
        if rec and not rec.get("ended"):
            writer.emit(ts=ts, kind="tool_call", phase="end", span_id=rec["span_id"], parent_id=rec.get("parent_id") or agent_id, status=status, agent=AGENT, attrs=attrs)
            rec["ended"] = True
            if canonical_tool(rec.get("name") or "") == "edit_file" and attrs.get("path"):
                fs = new_id("s")
                writer.emit(ts=ts, kind="fs_change", phase="start", span_id=fs, parent_id=rec["span_id"], status="running", agent=AGENT, attrs={"path": attrs["path"], "op": "write" if rec.get("name") == "Write" else "edit", "cursor.tool": rec.get("name")})
                writer.emit(ts=ts, kind="fs_change", phase="end", span_id=fs, parent_id=rec["span_id"], status="ok", agent=AGENT, attrs={"path": attrs["path"], "op": "write" if rec.get("name") == "Write" else "edit", "cursor.tool": rec.get("name")})

    for rec in recs:
        typ = rec.get("type")
        ts = rec.get("timestamp") or last_ts
        last_ts = ts
        msg = rec.get("message") if isinstance(rec.get("message"), dict) else {}
        content = msg.get("content") if msg else rec.get("content")
        if isinstance(msg.get("model"), str):
            model = msg.get("model")
        usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else None

        if typ == "user":
            # Tool results often arrive as user records.
            had_result = False
            raw_result = rec.get("toolUseResult")
            for b in _blocks(content):
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    had_result = True
                    call_id = str(b.get("tool_use_id") or "")
                    output = b.get("content")
                    if raw_result is not None:
                        if isinstance(raw_result, dict):
                            output = dict(raw_result)
                            if b.get("content") is not None:
                                output.setdefault("content", b.get("content"))
                        else:
                            output = raw_result
                    end_tool(ts, call_id, output, is_error=bool(b.get("is_error")))
            if raw_result is not None and not had_result:
                # Match the most recent open tool if no block id.
                open_id = next((k for k, r in reversed(list(open_tools.items())) if not r.get("ended")), None)
                if open_id:
                    end_tool(ts, open_id, rec.get("toolUseResult"))
                    had_result = True
            text = _text_of(content)
            if text and not had_result:
                end_llm(ts)
                ensure_llm(ts, {"gen_ai.system": AGENT, "user.message": text, "gen_ai.request.model": model})
            continue

        if typ == "assistant":
            sid = ensure_llm(ts, {"gen_ai.system": AGENT, "gen_ai.request.model": model})
            if usage:
                writer.emit(ts=ts, kind="llm_call", phase="update", span_id=sid, parent_id=agent_id, status="running", agent=AGENT, attrs={"gen_ai.usage": usage})
            for b in _blocks(content):
                if not isinstance(b, dict):
                    if isinstance(b, str) and b.strip():
                        writer.emit(ts=ts, kind="llm_call", phase="update", span_id=sid, parent_id=agent_id, status="running", agent=AGENT, attrs={"assistant.message": b})
                    continue
                btyp = b.get("type")
                if btyp == "thinking":
                    th = new_id("s")
                    attrs = {"text": b.get("text") or b.get("thinking") or ""}
                    writer.emit(ts=ts, kind="thinking", phase="start", span_id=th, parent_id=sid, status="running", agent=AGENT, attrs=attrs)
                    writer.emit(ts=ts, kind="thinking", phase="end", span_id=th, parent_id=sid, status="ok", agent=AGENT, attrs=attrs)
                elif btyp == "tool_use":
                    start_tool(ts, str(b.get("name") or "tool"), b.get("input") or {}, str(b.get("id") or new_id("use")))
                elif btyp == "text" or (b.get("text") and btyp not in ("tool_result",)):
                    writer.emit(ts=ts, kind="llm_call", phase="update", span_id=sid, parent_id=agent_id, status="running", agent=AGENT, attrs={"assistant.message": b.get("text") or ""})
            continue

        # other types (system, attachment, ai-title, etc.) ignored

    for rec in open_tools.values():
        if not rec.get("ended"):
            writer.emit(ts=last_ts, kind="tool_call", phase="end", span_id=rec["span_id"], parent_id=rec.get("parent_id") or agent_id, status="ok", agent=AGENT, attrs={**(rec.get("attrs") or {}), "cursor.result_missing": True})
    end_llm(last_ts)
    writer.emit(ts=last_ts, kind="agent", phase="end", span_id=agent_id, parent_id=run_id, status="ok", agent=AGENT, attrs={"nenya.adapter_note": UNTESTED_NOTE})
    writer.emit(ts=last_ts, kind="run", phase="end", span_id=run_id, parent_id=None, status="ok", attrs={"nenya.adapter_note": UNTESTED_NOTE})
    writer.close()
    return {"source": str(src), "out": str(out), "events": writer.seq, "session_id": session_id}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", help="Claude Code transcript JSONL")
    p.add_argument("-o", "--output", required=True, help="output Nenya JSONL")
    args = p.parse_args(argv)
    src = Path(args.source).expanduser()
    if not src.is_file():
        print(f"not found: {src}", file=sys.stderr)
        return 1
    stats = convert_file(src, Path(args.output).expanduser())
    print(f"OK {stats['events']} events -> {stats['out']} ({UNTESTED_NOTE})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
