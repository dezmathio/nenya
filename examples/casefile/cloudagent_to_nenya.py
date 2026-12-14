#!/usr/bin/env python3
"""Convert a Cursor / Grok Bot cloud-agent transcript dump into Nenya v0.1.

Expected dump shape (as found in cloud-agent-transcripts/*.jsonl): one JSON
object per line with role user|assistant|tool. Assistant lines have text,
thinking, or tool_calls. Tool lines have tool_name, tool_args, tool_result
(with value.exitCode / value.output for shell), and started_at_ms /
completed_at_ms / duration_ms.

Usage:
  python3 cloudagent_to_nenya.py dump.jsonl -o traces/cloud/run.jsonl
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
    tool_attrs,
    to_iso,
)

AGENT = "cloud-agent"


def convert_file(src: Path, out: Path, source_id: str | None = None) -> dict[str, Any]:
    recs: list[dict[str, Any]] = []
    for line in src.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(rec, dict):
            recs.append(rec)

    times = [
        rec[k]
        for rec in recs
        for k in ("started_at_ms", "completed_at_ms")
        if isinstance(rec.get(k), (int, float))
    ]
    for rec in recs:
        for call in rec.get("tool_calls") or []:
            if isinstance(call, dict):
                for k in ("started_at_ms", "completed_at_ms"):
                    if isinstance(call.get(k), (int, float)):
                        times.append(call[k])
    t0 = min(times) if times else None
    t1 = max(times) if times else t0
    sid = source_id or src.stem
    writer = EventWriter(out, blobs_dir=out.parent / "blobs", trace_id=f"trace_{sid}")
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
            "cursor.source_kind": "cloud-dump",
            "cursor.source": str(src),
            "cursor.source_id": sid,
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
        attrs={"task": "cloud-agent-session"},
    )

    llm_id: str | None = None
    open_tools: dict[str, dict[str, Any]] = {}
    last_ts = t0

    def ts_of(rec: dict[str, Any], *keys: str) -> Any:
        for k in keys:
            if rec.get(k) is not None:
                return rec[k]
        return last_ts

    def ensure_llm(ts: Any, attrs: dict[str, Any] | None = None) -> str:
        nonlocal llm_id
        if llm_id:
            return llm_id
        llm_id = new_id("s")
        writer.emit(ts=ts, kind="llm_call", phase="start", span_id=llm_id, parent_id=agent_id, status="running", agent=AGENT, attrs=attrs or {"gen_ai.system": AGENT})
        return llm_id

    def end_llm(ts: Any, attrs: dict[str, Any] | None = None) -> None:
        nonlocal llm_id
        if not llm_id:
            return
        writer.emit(ts=ts, kind="llm_call", phase="end", span_id=llm_id, parent_id=agent_id, status="ok", agent=AGENT, attrs=attrs or {})
        llm_id = None

    def start_tool(ts: Any, name: str, tool_input: Any, call_id: str, extra: dict[str, Any] | None = None) -> str:
        if call_id in open_tools and not open_tools[call_id].get("ended"):
            return open_tools[call_id]["span_id"]
        span = new_id("s")
        parent = llm_id or agent_id
        attrs = tool_attrs(name, tool_input, {"gen_ai.tool.call.id": call_id, **(extra or {})})
        writer.emit(ts=ts, kind="tool_call", phase="start", span_id=span, parent_id=parent, status="running", agent=AGENT, attrs=attrs)
        open_tools[call_id] = {"span_id": span, "parent_id": parent, "name": name, "ended": False, "attrs": attrs}
        return span

    def end_tool(ts: Any, call_id: str, rec: dict[str, Any]) -> None:
        result = rec.get("tool_result")
        value = result.get("value") if isinstance(result, dict) else None
        code = extract_exit(value) if value is not None else extract_exit(result)
        output = None
        if isinstance(value, dict):
            output = value.get("output") or value.get("contents") or value.get("content") or value
        elif result is not None:
            output = result
        status = "error" if (code not in (None, 0) or (isinstance(value, dict) and value.get("applyFailed"))) else "ok"
        rec_open = open_tools.get(call_id)
        attrs = dict((rec_open or {}).get("attrs") or {})
        if rec.get("duration_ms") is not None:
            attrs["duration_ms"] = rec.get("duration_ms")
        if output is not None:
            attrs["tool.output"] = output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)
        if code is not None:
            attrs["exit_code"] = code
        if result is None:
            attrs["cursor.result_missing"] = True
            if rec_open and not rec_open.get("ended"):
                # leave open if a later record may close it? 8 tools lacked results at end.
                pass
        if rec_open and not rec_open.get("ended"):
            writer.emit(ts=ts, kind="tool_call", phase="end", span_id=rec_open["span_id"], parent_id=rec_open.get("parent_id") or agent_id, status=status, agent=AGENT, attrs=attrs)
            rec_open["ended"] = True
            if canonical_tool(rec_open.get("name") or "") == "edit_file" and attrs.get("path"):
                fs = new_id("s")
                writer.emit(ts=ts, kind="fs_change", phase="start", span_id=fs, parent_id=rec_open["span_id"], status="running", agent=AGENT, attrs={"path": attrs["path"], "op": "edit", "cursor.tool": rec_open.get("name")})
                writer.emit(ts=ts, kind="fs_change", phase="end", span_id=fs, parent_id=rec_open["span_id"], status="ok", agent=AGENT, attrs={"path": attrs["path"], "op": "edit", "cursor.tool": rec_open.get("name")})

    for rec in recs:
        role = rec.get("role")
        if role == "user":
            ts = t0 if last_ts is None else last_ts
            # place the first prompt at t0 (or slightly before first tool)
            end_llm(ts)
            ensure_llm(ts, {"gen_ai.system": AGENT, "user.message": rec.get("text") or ""})
            last_ts = ts
            continue

        if role == "assistant":
            ts = ts_of(rec, "started_at_ms", "completed_at_ms")
            # if only thinking/text, use last_ts or t0
            if ts is None:
                ts = last_ts
            sid = ensure_llm(ts, {"gen_ai.system": AGENT})
            if rec.get("thinking"):
                th = new_id("s")
                attrs = {"text": rec.get("thinking")}
                writer.emit(ts=ts, kind="thinking", phase="start", span_id=th, parent_id=sid, status="running", agent=AGENT, attrs=attrs)
                writer.emit(ts=ts, kind="thinking", phase="end", span_id=th, parent_id=sid, status="ok", agent=AGENT, attrs=attrs)
            if rec.get("text"):
                writer.emit(ts=ts, kind="llm_call", phase="update", span_id=sid, parent_id=agent_id, status="running", agent=AGENT, attrs={"assistant.message": rec.get("text")})
            for call in rec.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                call_id = str(call.get("tool_call_id") or new_id("use"))
                name = str(call.get("tool_name") or "tool")
                inp = call.get("tool_args") or {}
                start_ts = call.get("started_at_ms") or ts
                start_tool(start_ts, name, inp, call_id, {"duration_ms": call.get("duration_ms")})
                last_ts = call.get("completed_at_ms") or start_ts or last_ts
            last_ts = ts or last_ts
            continue

        if role == "tool":
            call_id = str(rec.get("tool_call_id") or new_id("use"))
            name = str(rec.get("tool_name") or "tool")
            inp = rec.get("tool_args") or {}
            start_ts = rec.get("started_at_ms") or last_ts
            if call_id not in open_tools:
                start_tool(start_ts, name, inp, call_id, {"duration_ms": rec.get("duration_ms")})
            end_ts = rec.get("completed_at_ms") or start_ts
            end_tool(end_ts, call_id, rec)
            last_ts = end_ts or last_ts

    for rec_open in open_tools.values():
        if not rec_open.get("ended"):
            writer.emit(ts=t1 or last_ts, kind="tool_call", phase="end", span_id=rec_open["span_id"], parent_id=rec_open.get("parent_id") or agent_id, status="ok", agent=AGENT, attrs={**(rec_open.get("attrs") or {}), "cursor.result_missing": True})
    end_llm(t1 or last_ts)
    writer.emit(ts=t1 or last_ts, kind="agent", phase="end", span_id=agent_id, parent_id=run_id, status="ok", agent=AGENT, attrs={})
    writer.emit(ts=t1 or last_ts, kind="run", phase="end", span_id=run_id, parent_id=None, status="ok", attrs={})
    writer.close()
    return {"source": str(src), "out": str(out), "events": writer.seq, "session_id": sid}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", help="cloud-agent transcript JSONL dump")
    p.add_argument("-o", "--output", required=True)
    p.add_argument("--source-id", help="id to use in the trace name")
    args = p.parse_args(argv)
    src = Path(args.source).expanduser()
    if not src.is_file():
        print(f"not found: {src}", file=sys.stderr)
        return 1
    stats = convert_file(src, Path(args.output).expanduser(), source_id=args.source_id)
    print(f"OK {stats['events']} events -> {stats['out']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
