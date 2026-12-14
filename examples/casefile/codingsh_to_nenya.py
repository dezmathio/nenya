#!/usr/bin/env python3
"""Convert a coding.sh/trace v0 session into Nenya v0.1 JSONL.

Format (https://coding.sh/docs/trace-format, schema at https://coding.sh/schema.json,
source repo https://github.com/jackulau/coding.sh):

  AgentEvent: {id, v: 0, sessionId, ts (ms), agent, kind, payload, ...}
  kinds: session.start/end, user.message, assistant.message, llm.call,
         tool.start/end, file.change, test.result, turn.end, subagent.start/end,
         context.compact, notification, span, error
  tool.start/end pair by payload.toolUseId
  Session (optional wrapper): {id, agent, startedAt, stats, flags, ...}

This importer accepts:

  - JSONL of AgentEvent objects
  - a JSON array of AgentEvent objects
  - a JSON object with an ``events`` array (and optional ``session``)
  - a directory containing ``events.jsonl``, ``events.ndjson``, or ``session.json``

UNTESTED ON REAL DATA. Validated only against fixtures/codingsh/, which were
built from the published v0 types. Do not treat output as production-complete
until a real coding.sh session export has been converted.

Usage:
  python3 codingsh_to_nenya.py fixtures/codingsh/session_synthetic.jsonl -o traces/codingsh/synthetic.jsonl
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
    new_id,
    tool_attrs,
)

UNTESTED_NOTE = "untested-on-real-data"
SOURCE_KIND = "codingsh-trace-v0"
AGENT_DEFAULT = "coding.sh"


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _payload(ev: dict[str, Any]) -> dict[str, Any]:
    return _as_dict(ev.get("payload"))


def load_events(src: Path) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Return (events, optional session row)."""
    if src.is_dir():
        for name in ("events.jsonl", "events.ndjson", "session.jsonl", "session.json"):
            cand = src / name
            if cand.is_file():
                return load_events(cand)
        raise FileNotFoundError(f"no events.jsonl/session.json in {src}")
    text = src.read_text(encoding="utf-8")
    if src.suffix.lower() in {".jsonl", ".ndjson"} or (
        src.suffix.lower() != ".json" and "\n{" in text
    ):
        evs = [json.loads(line) for line in text.splitlines() if line.strip()]
        return evs, None
    obj = json.loads(text)
    if isinstance(obj, list):
        return obj, None
    if isinstance(obj, dict):
        evs = obj.get("events") or obj.get("agentEvents") or []
        if not evs and obj.get("kind") and obj.get("v") == 0:
            return [obj], obj.get("session")
        if not isinstance(evs, list):
            raise ValueError(f"{src}: events is not a list")
        return evs, obj.get("session") if isinstance(obj.get("session"), dict) else None
    raise ValueError(f"{src}: expected JSONL events or a session document")


def _tool_name(payload: dict[str, Any], ev: dict[str, Any]) -> str:
    return str(payload.get("tool") or ev.get("tool") or "tool")


def _tool_input(payload: dict[str, Any]) -> Any:
    return payload.get("input") if "input" in payload else payload


def convert_events(
    events: list[dict[str, Any]],
    out: Path,
    session: dict[str, Any] | None = None,
) -> dict[str, Any]:
    events = [e for e in events if isinstance(e, dict)]
    session = session or {}
    session_id = str(
        session.get("id")
        or next((e.get("sessionId") for e in events if e.get("sessionId")), "session")
    )
    agent = str(session.get("agent") or next((e.get("agent") for e in events if e.get("agent")), AGENT_DEFAULT))
    model = session.get("model") or next((e.get("model") for e in events if e.get("model")), None)
    writer = EventWriter(out, blobs_dir=out.parent / "blobs", trace_id=f"trace_{session_id}")
    run_span = "run"
    agent_span = "ag"
    first_ts = events[0].get("ts") if events else None
    last_ts = events[-1].get("ts") if events else first_ts
    start_ev = next((e for e in events if e.get("kind") == "session.start"), None)
    end_ev = next((e for e in events if e.get("kind") == "session.end"), None)

    writer.emit(
        ts=(start_ev or {}).get("ts", first_ts),
        kind="run",
        phase="start",
        span_id=run_span,
        parent_id=None,
        status="running",
        agent=agent,
        schema_version=SCHEMA_VERSION,
        attrs={
            "schema_version": SCHEMA_VERSION,
            "cursor.source_kind": SOURCE_KIND,
            "nenya.adapter_note": UNTESTED_NOTE,
            "codingsh.session_id": session_id,
            "codingsh.agent": agent,
            "gen_ai.request.model": model,
            "cwd": session.get("cwd") or (start_ev or {}).get("cwd"),
        },
    )

    open_tools: dict[str, dict[str, Any]] = {}
    saw_user = False
    saw_assistant = False

    for ev in events:
        kind = ev.get("kind") or ""
        payload = _payload(ev)
        ts = ev.get("ts")
        if kind in {"session.start", "session.end", "turn.end", "context.compact", "notification"}:
            continue
        if kind == "user.message":
            writer.emit(
                ts=ts,
                kind="agent",
                phase="start",
                span_id=agent_span,
                parent_id=run_span,
                status="running",
                agent=agent,
                attrs={"user.message": payload.get("text") or ""},
            )
            saw_user = True
            continue
        if kind == "assistant.message":
            writer.emit(
                ts=ts,
                kind="agent",
                phase="end",
                span_id=agent_span,
                parent_id=run_span,
                status="ok",
                agent=agent,
                attrs={"assistant.message": payload.get("text") or ""},
            )
            saw_assistant = True
            continue
        if kind == "llm.call":
            writer.emit(
                ts=ts,
                kind="agent",
                phase="end" if payload.get("ok", True) else "end",
                span_id=new_id("llm"),
                parent_id=agent_span,
                status="ok" if payload.get("ok", True) else "error",
                agent=agent,
                attrs={
                    "gen_ai.operation.name": "chat",
                    "gen_ai.provider.name": payload.get("provider"),
                    "gen_ai.request.model": payload.get("requestModel") or ev.get("model") or model,
                    "gen_ai.response.model": payload.get("responseModel"),
                    "gen_ai.usage": ev.get("usage"),
                    "codingsh.kind": "llm.call",
                    "ok": payload.get("ok"),
                    "error": payload.get("error"),
                },
            )
            continue
        if kind == "tool.start":
            use_id = str(payload.get("toolUseId") or ev.get("id") or new_id("tool"))
            name = _tool_name(payload, ev)
            inp = _tool_input(payload)
            span = f"tool_{use_id}"
            open_tools[use_id] = {"name": name, "input": inp, "span": span}
            writer.emit(
                ts=ts,
                kind="tool_call",
                phase="start",
                span_id=span,
                parent_id=agent_span,
                status="running",
                agent=agent,
                attrs=tool_attrs(name, inp, {"codingsh.tool_use_id": use_id}),
            )
            continue
        if kind == "tool.end":
            use_id = str(payload.get("toolUseId") or ev.get("id") or "")
            prev = open_tools.pop(use_id, None) or {}
            name = _tool_name(payload, ev) or prev.get("name") or "tool"
            inp = prev.get("input") if prev.get("input") is not None else _tool_input(payload)
            ok = payload.get("ok", True)
            extra: dict[str, Any] = {
                "codingsh.tool_use_id": use_id,
                "tool.output": payload.get("output"),
                "ok": ok,
            }
            if payload.get("durationMs") is not None:
                extra["duration_ms"] = payload.get("durationMs")
            # Derive an exit_code so casefile can judge tests_pass from shell tools.
            if "exit_code" in payload:
                extra["exit_code"] = payload.get("exit_code")
            elif canonical_tool(name) == "shell":
                extra["exit_code"] = 0 if ok else 1
            attrs = tool_attrs(name, inp, extra)
            writer.emit(
                ts=ts,
                kind="tool_call",
                phase="end",
                span_id=prev.get("span") or f"tool_{use_id or new_id('tool')}",
                parent_id=agent_span,
                status="ok" if ok else "error",
                agent=agent,
                attrs=attrs,
            )
            continue
        if kind == "file.change":
            op = payload.get("op") or "modify"
            path = payload.get("path") or ""
            writer.emit(
                ts=ts,
                kind="fs_change",
                phase="end",
                span_id=new_id("fs"),
                parent_id=agent_span,
                status="ok",
                agent=agent,
                attrs={
                    "path": path,
                    "fs.path": path,
                    "op": op,
                    "additions": payload.get("additions"),
                    "deletions": payload.get("deletions"),
                },
            )
            continue
        if kind == "test.result":
            passed = int(payload.get("passed") or 0)
            failed = int(payload.get("failed") or 0)
            skipped = int(payload.get("skipped") or 0)
            runner = str(payload.get("runner") or "test")
            cmd = f"{runner} " if runner else "test "
            output = f"{passed} passed, {failed} failed, {skipped} skipped"
            writer.emit(
                ts=ts,
                kind="tool_call",
                phase="end",
                span_id=new_id("test"),
                parent_id=agent_span,
                status="ok" if failed == 0 else "error",
                agent=agent,
                attrs=tool_attrs(
                    "shell",
                    {"command": f"{runner}" if runner != "test" else "pytest"},
                    {
                        "command": runner if runner != "test" else "pytest",
                        "exit_code": 0 if failed == 0 else 1,
                        "tool.output": output,
                        "codingsh.kind": "test.result",
                    },
                ),
            )
            continue
        if kind == "error":
            writer.emit(
                ts=ts,
                kind="tool_call",
                phase="end",
                span_id=new_id("err"),
                parent_id=agent_span,
                status="error",
                agent=agent,
                attrs={"codingsh.kind": "error", "error": payload or ev.get("payload")},
            )
            continue
        if kind in {"subagent.start", "subagent.end", "span"}:
            continue

    writer.emit(
        ts=(end_ev or {}).get("ts", last_ts),
        kind="run",
        phase="end",
        span_id=run_span,
        parent_id=None,
        status="ok",
        agent=agent,
        schema_version=SCHEMA_VERSION,
        attrs={"schema_version": SCHEMA_VERSION},
    )
    writer.close()
    return {
        "session_id": session_id,
        "events_in": len(events),
        "note": UNTESTED_NOTE,
        "saw_user": saw_user,
        "saw_assistant": saw_assistant,
        "out": str(out),
    }


def convert_file(src: Path, out: Path) -> dict[str, Any]:
    events, session = load_events(src)
    return convert_events(events, out, session)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", help="coding.sh JSONL, session JSON, or directory")
    p.add_argument("-o", "--output", required=True, help="Nenya JSONL output path")
    args = p.parse_args(argv)
    src = Path(args.source).expanduser()
    if not src.exists():
        print(f"not found: {src}", file=sys.stderr)
        return 1
    info = convert_file(src, Path(args.output).expanduser())
    print(f"OK {info['events_in']} events -> {info['out']} ({info['note']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
