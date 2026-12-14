#!/usr/bin/env python3
"""Convert Codex CLI rollout JSONL into Nenya observe-events v0.1.

Reads ~/.codex/sessions (or a file/directory). Supports the modern envelope
JSONL, the earlier flat JSONL, and the single-object JSON form. Parses
defensively; unknown keys are ignored.

Usage:
  python3 codex_to_nenya.py
  python3 codex_to_nenya.py ~/.codex/sessions -o traces/codex
  python3 codex_to_nenya.py path/to/rollout-....jsonl -o out.jsonl
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Iterable

from nenya_common import (
    SCHEMA_VERSION,
    EventWriter,
    canonical_tool,
    extract_exit,
    flatten_tool_output,
    new_id,
    parse_maybe_json,
    tool_attrs,
    to_iso,
)

AGENT = "codex"


def find_rollouts(root: Path) -> list[Path]:
    files: list[Path] = []
    if root.is_file():
        return [root]
    for p in sorted(root.rglob("rollout-*.jsonl")):
        if p.is_file():
            files.append(p)
    # legacy single-object
    for p in sorted(root.rglob("rollout-*.json")):
        if p.is_file() and not p.name.endswith(".jsonl"):
            files.append(p)
    return files


def _load_json_lines(path: Path) -> list[Any]:
    recs: list[Any] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            recs.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return recs


def iter_items(path: Path) -> tuple[dict[str, Any], list[tuple[str, str, dict[str, Any]]]]:
    """Return (session_meta, items) where each item is (ts, kind, payload).

    kind is session_meta|turn_context|item|event|other.
    """
    if path.suffix == ".json" and not path.name.endswith(".jsonl"):
        try:
            obj = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except json.JSONDecodeError:
            return {}, []
        session = obj.get("session") if isinstance(obj, dict) else {}
        meta = session if isinstance(session, dict) else {}
        items: list[tuple[str, str, dict[str, Any]]] = []
        ts = str(meta.get("timestamp") or "")
        for it in obj.get("items") or []:
            if isinstance(it, dict):
                items.append((str(it.get("timestamp") or ts), "item", it))
        return meta, items

    recs = _load_json_lines(path)
    if not recs:
        return {}, []
    first = recs[0] if isinstance(recs[0], dict) else {}

    # Format C: envelope
    if first.get("type") and "payload" in first:
        meta: dict[str, Any] = {}
        items: list[tuple[str, str, dict[str, Any]]] = []
        for rec in recs:
            if not isinstance(rec, dict):
                continue
            ts = str(rec.get("timestamp") or rec.get("ordinal") or "")
            typ = rec.get("type")
            payload = rec.get("payload") if isinstance(rec.get("payload"), dict) else {}
            if typ == "session_meta":
                # payload may wrap meta
                inner = payload.get("meta") if isinstance(payload.get("meta"), dict) else payload
                meta = {**meta, **inner}
                if "timestamp" not in meta:
                    meta["timestamp"] = ts
                items.append((ts, "session_meta", inner))
            elif typ == "turn_context":
                items.append((ts, "turn_context", payload))
            elif typ == "response_item":
                items.append((ts, "item", payload))
            elif typ == "event_msg":
                items.append((ts, "event", payload))
            elif typ in ("token_usage_record", "compacted"):
                items.append((ts, typ, payload))
            else:
                items.append((ts, "other", payload or rec))
        return meta, items

    # Format B: first line is header without type
    if "id" in first and "timestamp" in first and "type" not in first:
        meta = dict(first)
        items = []
        for rec in recs[1:]:
            if isinstance(rec, dict):
                items.append((str(rec.get("timestamp") or meta.get("timestamp") or ""), "item", rec))
        return meta, items

    # Fallback: treat every object as an item
    items = []
    meta = {}
    for rec in recs:
        if isinstance(rec, dict):
            items.append((str(rec.get("timestamp") or ""), "item", rec))
    return meta, items


def _text_from_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict):
            if isinstance(block.get("text"), str):
                parts.append(block["text"])
            elif isinstance(block.get("input_text"), str):
                parts.append(block["input_text"])
    return "\n".join(parts).strip()


_EXEC_CMD_RE = re.compile(
    r"tools\.exec_command\s*\(\s*\{\s*cmd\s*:\s*`([^`]*)`",
    re.S,
)


def _cmds_from_exec_js(text: str) -> list[str]:
    if not isinstance(text, str):
        return []
    return [m.group(1) for m in _EXEC_CMD_RE.finditer(text)]


def _command_text_from_execution(item: dict[str, Any]) -> str:
    parsed = item.get("parsed_cmd")
    if isinstance(parsed, list):
        cmds = [str(p.get("cmd")) for p in parsed if isinstance(p, dict) and p.get("cmd")]
        if cmds:
            return "\n".join(cmds)
    cmd = item.get("command")
    if isinstance(cmd, list):
        if len(cmd) >= 3 and "bash" in str(cmd[0]) and str(cmd[1]) in ("-lc", "-c", "-l"):
            return str(cmd[2])
        return " ".join(str(x) for x in cmd)
    return str(cmd or "")


def _command_from_item(item: dict[str, Any]) -> tuple[str, Any]:
    """Return (tool_name, tool_input)."""
    typ = item.get("type") or item.get("name")
    if typ in ("function_call", "custom_tool_call"):
        name = item.get("name") or "tool"
        raw = item.get("arguments") if "arguments" in item else item.get("input") or {}
        args = parse_maybe_json(raw)
        if isinstance(raw, str):
            cmds = _cmds_from_exec_js(raw)
            if cmds:
                if not isinstance(args, dict):
                    args = {}
                args = {**args, "command": "\n".join(cmds)}
                name = "exec_command"
        return str(name), args
    if typ == "local_shell_call":
        action = item.get("action") if isinstance(item.get("action"), dict) else {}
        cmd = action.get("command") or item.get("command")
        return "shell", {"command": cmd, "cwd": action.get("workdir") or action.get("cwd")}
    if typ in ("function_call_output", "custom_tool_call_output", "local_shell_call_output"):
        return "output", item
    return str(typ or "tool"), item


def convert_file(src: Path, out: Path) -> dict[str, Any]:
    meta, items = iter_items(src)
    session_id = str(meta.get("session_id") or meta.get("id") or src.stem)
    cwd = meta.get("cwd")
    writer = EventWriter(out, blobs_dir=out.parent / "blobs", trace_id=f"trace_{session_id.replace('/', '_')}")
    run_id = new_id("run")
    agent_id = new_id("s")
    t0 = meta.get("timestamp") or (items[0][0] if items else None)

    model = meta.get("model")
    if not model:
        bi = meta.get("base_instructions")
        if isinstance(bi, dict):
            prov = bi.get("provenance") if isinstance(bi.get("provenance"), dict) else {}
            model = prov.get("model")
    model = model or meta.get("model_provider")
    writer.emit(
        ts=t0,
        kind="run",
        phase="start",
        span_id=run_id,
        parent_id=None,
        status="running",
        agent=None,
        schema_version=SCHEMA_VERSION,
        attrs={
            "agent.default": AGENT,
            "cursor.source_kind": "codex-rollout",
            "cursor.source": str(src),
            "cursor.project_dir": cwd,
            "cli_version": meta.get("cli_version"),
            "gen_ai.request.model": model,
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
        attrs={"task": "codex-session", "cwd": cwd},
    )

    llm_id: str | None = None
    open_tools: dict[str, dict[str, Any]] = {}
    last_ts = t0
    last_status = "ok"

    def ensure_llm(ts: Any, attrs: dict[str, Any] | None = None) -> str:
        nonlocal llm_id
        if llm_id:
            return llm_id
        llm_id = new_id("s")
        writer.emit(
            ts=ts,
            kind="llm_call",
            phase="start",
            span_id=llm_id,
            parent_id=agent_id,
            status="running",
            agent=AGENT,
            attrs=attrs or {"gen_ai.system": AGENT},
        )
        return llm_id

    def end_llm(ts: Any, status: str = "ok", attrs: dict[str, Any] | None = None) -> None:
        nonlocal llm_id
        if not llm_id:
            return
        writer.emit(
            ts=ts,
            kind="llm_call",
            phase="end",
            span_id=llm_id,
            parent_id=agent_id,
            status=status,
            agent=AGENT,
            attrs=attrs or {},
        )
        llm_id = None

    def start_tool(ts: Any, name: str, tool_input: Any, call_id: str | None) -> str:
        key = call_id or new_id("use")
        if key in open_tools and not open_tools[key].get("ended"):
            return open_tools[key]["span_id"]
        span = new_id("s")
        parent = llm_id or agent_id
        extra = {"gen_ai.tool.call.id": key} if call_id else {}
        attrs = tool_attrs(name, tool_input, extra)
        writer.emit(
            ts=ts,
            kind="tool_call",
            phase="start",
            span_id=span,
            parent_id=parent,
            status="running",
            agent=AGENT,
            attrs=attrs,
        )
        open_tools[key] = {"span_id": span, "parent_id": parent, "name": name, "ended": False, "attrs": attrs}
        return span

    def end_tool(ts: Any, call_id: str | None, output: Any, name: str | None = None) -> None:
        key = None
        rec = None
        if call_id and call_id in open_tools:
            key, rec = call_id, open_tools[call_id]
        else:
            for k, r in reversed(list(open_tools.items())):
                if not r.get("ended") and (name is None or r.get("name") == name):
                    key, rec = k, r
                    break
        if rec and rec.get("ended"):
            return
        parsed = flatten_tool_output(output)
        if isinstance(parsed, dict) and isinstance(parsed.get("output"), str):
            out_text = parsed.get("output")
        elif isinstance(parsed, str):
            out_text = parsed
        elif parsed is not None:
            out_text = parsed if isinstance(parsed, str) else json.dumps(parsed, ensure_ascii=False)
        else:
            out_text = output if isinstance(output, str) else None
        code = extract_exit(parsed)
        if code is None and isinstance(parsed, dict):
            # some outputs nest {"output": "{...json...}"}
            code = extract_exit(parsed.get("output"))
        if code is None and rec and isinstance((rec.get("attrs") or {}).get("exit_code"), int):
            code = rec["attrs"]["exit_code"]
        status = "error" if (code not in (None, 0)) else "ok"
        attrs = dict((rec or {}).get("attrs") or {})
        if out_text is not None:
            attrs["tool.output"] = out_text
        if code is not None:
            attrs["exit_code"] = code
        if isinstance(parsed, dict) and parsed.get("stdout") is not None:
            attrs["stdout"] = parsed.get("stdout")
        if rec and not rec.get("ended"):
            writer.emit(
                ts=ts,
                kind="tool_call",
                phase="end",
                span_id=rec["span_id"],
                parent_id=rec.get("parent_id") or agent_id,
                status=status,
                agent=AGENT,
                attrs=attrs,
            )
            rec["ended"] = True
            rec["attrs"] = attrs
            if canonical_tool(rec.get("name") or "") == "edit_file" and attrs.get("path"):
                fs = new_id("s")
                writer.emit(ts=ts, kind="fs_change", phase="start", span_id=fs, parent_id=rec["span_id"], status="running", agent=AGENT, attrs={"path": attrs["path"], "op": "edit", "cursor.tool": rec.get("name")})
                writer.emit(ts=ts, kind="fs_change", phase="end", span_id=fs, parent_id=rec["span_id"], status="ok", agent=AGENT, attrs={"path": attrs["path"], "op": "edit", "cursor.tool": rec.get("name")})
            return
        # Orphan output: emit start+end
        span = start_tool(ts, name or "tool", {}, call_id)
        rec = open_tools.get(call_id or "")
        if rec and not rec.get("ended"):
            writer.emit(
                ts=ts,
                kind="tool_call",
                phase="end",
                span_id=span,
                parent_id=agent_id,
                status=status,
                agent=AGENT,
                attrs=attrs,
            )
            rec["ended"] = True

    for ts, kind, payload in items:
        last_ts = ts or last_ts
        if kind == "turn_context":
            if payload.get("model"):
                model = payload.get("model")
            if payload.get("cwd"):
                cwd = payload.get("cwd")
            continue

        if kind == "event":
            et = payload.get("type")
            if et == "user_message":
                text = payload.get("message") or payload.get("text") or ""
                end_llm(ts)
                ensure_llm(ts, {"gen_ai.system": AGENT, "user.message": text, "gen_ai.request.model": model})
            elif et == "agent_message":
                text = payload.get("message") or payload.get("text") or ""
                sid = ensure_llm(ts, {"gen_ai.system": AGENT, "gen_ai.request.model": model})
                writer.emit(
                    ts=ts,
                    kind="llm_call",
                    phase="update",
                    span_id=sid,
                    parent_id=agent_id,
                    status="running",
                    agent=AGENT,
                    attrs={"assistant.message": text},
                )
            elif et == "token_count":
                attrs = {"cursor.token_count": payload}
                if llm_id:
                    writer.emit(ts=ts, kind="llm_call", phase="update", span_id=llm_id, parent_id=agent_id, status="running", agent=AGENT, attrs=attrs)
            elif et in ("task_complete", "turn_complete"):
                text = payload.get("last_agent_message")
                if text:
                    sid = ensure_llm(ts, {"gen_ai.system": AGENT, "gen_ai.request.model": model})
                    writer.emit(
                        ts=ts,
                        kind="llm_call",
                        phase="update",
                        span_id=sid,
                        parent_id=agent_id,
                        status="running",
                        agent=AGENT,
                        attrs={"assistant.message": text},
                    )
                end_llm(ts, "ok")
            elif et == "item_completed":
                item = payload.get("item") if isinstance(payload.get("item"), dict) else {}
                itype = item.get("type")
                if itype in ("UserMessage", "user_message"):
                    text = _text_from_content(item.get("content")) or item.get("text") or ""
                    if text:
                        end_llm(ts)
                        ensure_llm(ts, {"gen_ai.system": AGENT, "user.message": text, "gen_ai.request.model": model})
                elif itype in ("AgentMessage", "agent_message"):
                    text = _text_from_content(item.get("content")) or item.get("text") or ""
                    if text:
                        sid = ensure_llm(ts, {"gen_ai.system": AGENT, "gen_ai.request.model": model})
                        writer.emit(
                            ts=ts,
                            kind="llm_call",
                            phase="update",
                            span_id=sid,
                            parent_id=agent_id,
                            status="running",
                            agent=AGENT,
                            attrs={"assistant.message": text},
                        )
                elif itype == "CommandExecution":
                    cmd = _command_text_from_execution(item)
                    cwd_exec = item.get("cwd")
                    if isinstance(cwd_exec, str) and cwd_exec.startswith("file://"):
                        cwd_exec = cwd_exec[7:]
                    rec = None
                    for r in reversed(list(open_tools.values())):
                        if not r.get("ended") and canonical_tool(r.get("name") or "") == "shell":
                            rec = r
                            break
                    if rec:
                        attrs = rec.setdefault("attrs", {})
                        if cmd and not attrs.get("command"):
                            attrs["command"] = cmd
                        elif cmd:
                            attrs["command"] = cmd
                        if cwd_exec:
                            attrs["cwd"] = cwd_exec
                        if item.get("exit_code") is not None:
                            attrs["exit_code"] = item.get("exit_code")
                        if item.get("aggregated_output") is not None:
                            attrs["tool.output"] = item.get("aggregated_output")
                            attrs["stdout"] = item.get("aggregated_output")
                    else:
                        inp = {"command": cmd, "cwd": cwd_exec}
                        start_tool(ts, "exec_command", inp, str(item.get("id") or "") or None)
                        end_tool(
                            ts,
                            str(item.get("id") or "") or None,
                            {"exit_code": item.get("exit_code"), "output": item.get("aggregated_output")},
                            name="exec_command",
                        )
            continue

        if kind == "token_usage_record":
            if llm_id:
                writer.emit(ts=ts, kind="llm_call", phase="update", span_id=llm_id, parent_id=agent_id, status="running", agent=AGENT, attrs={"gen_ai.usage": payload})
            continue

        if kind != "item":
            continue

        typ = payload.get("type")
        if typ == "message" or payload.get("role") in ("user", "assistant"):
            role = payload.get("role") or "assistant"
            text = _text_from_content(payload.get("content"))
            if role == "user":
                end_llm(ts)
                ensure_llm(ts, {"gen_ai.system": AGENT, "user.message": text, "gen_ai.request.model": model})
            else:
                sid = ensure_llm(ts, {"gen_ai.system": AGENT, "gen_ai.request.model": model})
                if text:
                    writer.emit(ts=ts, kind="llm_call", phase="update", span_id=sid, parent_id=agent_id, status="running", agent=AGENT, attrs={"assistant.message": text})
            continue

        if typ == "reasoning":
            parent = ensure_llm(ts)
            sid = new_id("s")
            text = _text_from_content(payload.get("summary") or payload.get("content") or payload.get("text"))
            dur = payload.get("duration_ms")
            attrs = {"text": text}
            if dur is not None:
                attrs["duration_ms"] = dur
            writer.emit(ts=ts, kind="thinking", phase="start", span_id=sid, parent_id=parent, status="running", agent=AGENT, attrs=attrs)
            writer.emit(ts=ts, kind="thinking", phase="end", span_id=sid, parent_id=parent, status="ok", agent=AGENT, attrs=attrs)
            continue

        if typ in ("function_call", "custom_tool_call", "local_shell_call"):
            ensure_llm(ts)
            name, inp = _command_from_item(payload)
            call_id = payload.get("call_id") or payload.get("id")
            start_tool(ts, name, inp, str(call_id) if call_id else None)
            continue

        if typ in ("function_call_output", "custom_tool_call_output", "local_shell_call_output"):
            call_id = payload.get("call_id") or payload.get("id")
            end_tool(ts, str(call_id) if call_id else None, payload.get("output") if "output" in payload else payload)
            continue

        if typ == "agent_message":
            text = payload.get("text") or payload.get("message") or _text_from_content(payload.get("content"))
            sid = ensure_llm(ts)
            writer.emit(ts=ts, kind="llm_call", phase="update", span_id=sid, parent_id=agent_id, status="running", agent=AGENT, attrs={"assistant.message": text})

    for rec in open_tools.values():
        if not rec.get("ended"):
            writer.emit(
                ts=last_ts,
                kind="tool_call",
                phase="end",
                span_id=rec["span_id"],
                parent_id=rec.get("parent_id") or agent_id,
                status="ok",
                agent=AGENT,
                attrs={**(rec.get("attrs") or {}), "cursor.result_missing": True},
            )
    end_llm(last_ts, last_status)
    writer.emit(ts=last_ts, kind="agent", phase="end", span_id=agent_id, parent_id=run_id, status=last_status, agent=AGENT, attrs={})
    writer.emit(ts=last_ts, kind="run", phase="end", span_id=run_id, parent_id=None, status=last_status, agent=None, attrs={})
    writer.close()
    return {"source": str(src), "out": str(out), "events": writer.seq, "session_id": session_id}


def default_sessions() -> Path:
    return Path.home() / ".codex" / "sessions"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", nargs="?", default=None, help="rollout file or sessions directory")
    p.add_argument("-o", "--output", help="output JSONL file, or directory when converting many")
    args = p.parse_args(argv)
    source = Path(args.source).expanduser() if args.source else default_sessions()
    if not source.exists():
        print(f"not found: {source}", file=sys.stderr)
        return 1
    files = find_rollouts(source)
    if not files:
        print(f"no rollout files under {source}", file=sys.stderr)
        return 1
    if len(files) == 1 and args.output and not args.output.endswith("/") and not Path(args.output).is_dir():
        out = Path(args.output).expanduser()
        stats = convert_file(files[0], out)
        print(f"OK {stats['events']} events -> {out}")
        return 0
    out_dir = Path(args.output).expanduser() if args.output else Path("traces/codex")
    out_dir.mkdir(parents=True, exist_ok=True)
    rc = 0
    for f in files:
        out = out_dir / (f.stem + ".jsonl")
        try:
            stats = convert_file(f, out)
            print(f"OK {stats['events']} events {f.name} -> {out.name}")
        except Exception as exc:
            print(f"FAIL {f}: {type(exc).__name__}", file=sys.stderr)
            rc = 1
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
