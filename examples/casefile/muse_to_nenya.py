#!/usr/bin/env python3
"""Convert a Muse Code session log or `muse export` document into Nenya v0.1.

Official session log (https://dev.meta.ai/docs/cookbook/audit-agent-sessions,
https://dev.meta.ai/docs/cookbook/deterministic-replay):

  ${XDG_DATA_HOME:-$HOME/.local/share}/muse/sessions/YYYY/MM/DD/<session-id>/session.jsonl

Each line is an envelope:

  {sequence, recorded_at, record_type, durability, payload_type, payload}

Interesting content is in payload.event.kind (a task-lifecycle or runtime
event) or payload_type (a stream fact such as approval_wait.effect.started).
Some run events use payload.kind == "run". Subagents may log under
.../<id>/subagent/<child>/session.jsonl.

Official export (https://dev.meta.ai/docs/muse-code/extending):

  muse export --session <uuid> --out run.json

That document is a self-contained projection of the same log (also produced
by `/export trajectory`). This importer accepts the JSONL log, a directory
containing session.jsonl, or an export JSON object.

UNTESTED ON REAL MUSE CODE DATA. Validated only against
fixtures/muse/session_synthetic.jsonl and fixtures/muse/export_synthetic.json,
which were built from the published envelope and event-kind notes. Do not
treat output as production-complete until a real session.jsonl from
~/.local/share/muse/sessions has been converted.

Usage:
  python3 muse_to_nenya.py fixtures/muse/session_synthetic.jsonl -o traces/muse/synthetic.jsonl
  python3 muse_to_nenya.py fixtures/muse/export_synthetic.json -o traces/muse/from-export.jsonl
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

AGENT = "muse-code"
UNTESTED_NOTE = "untested-on-real-muse-sessions"
SOURCE_KIND = "muse-session"

# Official cookbook kinds we map when present.
USER_KINDS = {"user.message", "user_prompt", "prompt", "proposed"}
ASSISTANT_KINDS = {"assistant.message", "assistant_response", "model.response", "completed"}
LLM_START_KINDS = {"model.request", "llm.request", "pre_llm"}
TOOL_START_KINDS = {
    "tool_batch.effect.started",
    "tool.started",
    "tool_call",
    "side_effect_intent",
}
TOOL_END_KINDS = {
    "tool_batch.effect.terminal",
    "tool.terminal",
    "tool_result",
    "tool.completed",
}


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def envelope_of(obj: Any) -> dict[str, Any] | None:
    """Normalize a JSONL line or an export event to the official envelope."""
    if not isinstance(obj, dict):
        return None
    if "envelope" in obj and isinstance(obj["envelope"], dict):
        return obj["envelope"]
    if "sequence" in obj or "recorded_at" in obj or "payload" in obj:
        return obj
    # Some export events may nest the envelope under "record".
    rec = obj.get("record")
    if isinstance(rec, dict) and ("sequence" in rec or "payload" in rec):
        return rec
    return None


def load_envelopes(src: Path) -> list[dict[str, Any]]:
    if src.is_dir():
        log = src / "session.jsonl"
        if log.is_file():
            return load_envelopes(log)
        # Accept a directory of JSONL files (including subagent logs).
        out: list[dict[str, Any]] = []
        for path in sorted(src.rglob("session.jsonl")):
            out.extend(load_envelopes(path))
        return out
    text = src.read_text(encoding="utf-8", errors="replace")
    stripped = text.lstrip()
    if stripped.startswith("{"):
        try:
            doc = json.loads(text)
        except json.JSONDecodeError:
            doc = None
        if isinstance(doc, dict) and not ( "sequence" in doc and "payload" in doc and "\n{" not in text):
            events = doc.get("events")
            if isinstance(events, list):
                envs = [envelope_of(e) for e in events]
                return [e for e in envs if e]
            # A single envelope saved as pretty JSON.
            env = envelope_of(doc)
            if env and "events" not in doc:
                return [env]
        # Fall through to JSONL if this wasn't an export document.
    out = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        env = envelope_of(rec)
        if env:
            out.append(env)
    return out


def event_kind(env: dict[str, Any]) -> str:
    payload = _as_dict(env.get("payload"))
    ev = _as_dict(payload.get("event"))
    kind = ev.get("kind") or payload.get("kind") or env.get("payload_type") or ""
    if kind == "run":
        inner = _as_dict(payload.get("event"))
        kind = inner.get("kind") or "run"
    return str(kind or "")


def event_body(env: dict[str, Any]) -> dict[str, Any]:
    payload = _as_dict(env.get("payload"))
    ev = _as_dict(payload.get("event"))
    if ev:
        return ev
    return payload


def session_id_of(envs: list[dict[str, Any]], src: Path) -> str:
    for env in envs:
        body = event_body(env)
        for key in ("session_id", "sessionId"):
            if body.get(key):
                return str(body[key])
        payload = _as_dict(env.get("payload"))
        if payload.get("session_id"):
            return str(payload["session_id"])
    # Official path: .../YYYY/MM/DD/<session-id>/session.jsonl
    if src.name == "session.jsonl" and src.parent.name:
        return src.parent.name
    return src.stem


def _command(body: dict[str, Any]) -> str:
    for key in ("raw_command", "command", "cmd", "operation_command"):
        val = body.get(key)
        if isinstance(val, list):
            return " ".join(str(x) for x in val)
        if val:
            return str(val)
    subject = _as_dict(body.get("approval_subject"))
    if subject.get("raw_command"):
        return str(subject["raw_command"])
    return ""


def _path(body: dict[str, Any]) -> str:
    for key in ("path", "file_path", "filePath", "target"):
        if body.get(key):
            return str(body[key])
    return ""


def _tool_name(body: dict[str, Any], kind: str) -> str:
    for key in ("tool", "tool_name", "operation", "name"):
        if body.get(key):
            return str(body[key])
    if _command(body) or "shell" in kind:
        return "shell"
    if _path(body) or "write" in kind or "edit" in kind:
        return "edit_file" if "write" in kind or "edit" in kind or body.get("contents") is not None else "read_file"
    return kind or "tool"


def _exit_code(body: dict[str, Any]) -> int | None:
    for key in ("exit_code", "exitCode", "status_code"):
        val = body.get(key)
        if isinstance(val, int):
            return val
        if isinstance(val, str) and val.isdigit():
            return int(val)
    status = str(body.get("status") or body.get("result") or "").lower()
    if status in {"ok", "success", "succeeded", "completed"}:
        return 0
    if status in {"error", "failed", "failure"}:
        return 1
    return None


def _output(body: dict[str, Any]) -> str:
    for key in ("output", "stdout", "result", "aggregated_output"):
        val = body.get(key)
        if isinstance(val, str) and val:
            return val
    return ""


def convert_file(src: Path, out: Path) -> dict[str, Any]:
    envs = load_envelopes(src)
    envs.sort(key=lambda e: (e.get("sequence") is None, e.get("sequence") if isinstance(e.get("sequence"), int) else 0, str(e.get("recorded_at") or "")))
    session_id = session_id_of(envs, src)
    t0 = envs[0].get("recorded_at") if envs else None
    cwd = None
    model = None
    for env in envs:
        body = event_body(env)
        cwd = body.get("cwd") or cwd
        model = body.get("model") or model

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
            "cursor.source_kind": SOURCE_KIND,
            "cursor.source": str(src),
            "cursor.project_dir": cwd,
            "gen_ai.request.model": model,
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
        attrs={"task": "muse-session", "session_id": session_id},
    )

    llm_id: str | None = None
    open_tools: dict[str, str] = {}
    last_ts = t0
    notes = 0

    def llm_start(ts: Any, body: dict[str, Any]) -> str:
        nonlocal llm_id, model
        if llm_id:
            return llm_id
        llm_id = new_id("s")
        model = body.get("model") or model
        writer.emit(
            ts=ts,
            kind="llm_call",
            phase="start",
            span_id=llm_id,
            parent_id=agent_id,
            status="running",
            agent=AGENT,
            attrs={"gen_ai.request.model": model or "unknown"},
        )
        return llm_id

    for env in envs:
        ts = env.get("recorded_at") or last_ts
        last_ts = ts
        kind = event_kind(env)
        body = event_body(env)
        payload_type = env.get("payload_type")
        text = body.get("text") or body.get("message") or body.get("content") or ""
        if isinstance(text, dict):
            text = text.get("text") or json.dumps(text)

        if kind in USER_KINDS or (kind.endswith(".proposed") and text):
            writer.emit(
                ts=ts,
                kind="agent",
                phase="update",
                span_id=agent_id,
                parent_id=run_id,
                agent=AGENT,
                attrs={"user.message": str(text) if text else json.dumps(body, ensure_ascii=False)[:2000]},
            )
            continue

        if kind in LLM_START_KINDS:
            llm_start(ts, body)
            continue

        if kind in ASSISTANT_KINDS or kind in {"accepted"}:
            parent = llm_start(ts, body) if kind in ASSISTANT_KINDS else agent_id
            if text:
                writer.emit(
                    ts=ts,
                    kind="llm_call" if parent != agent_id else "agent",
                    phase="update",
                    span_id=parent,
                    parent_id=agent_id if parent != agent_id else run_id,
                    agent=AGENT,
                    attrs={"assistant.message": str(text)},
                )
            continue

        if kind in {"decision_applied", "requested"} or (isinstance(payload_type, str) and "approval" in payload_type):
            writer.emit(
                ts=ts,
                kind="policy",
                phase="end",
                span_id=new_id("s"),
                parent_id=agent_id,
                agent=AGENT,
                attrs={
                    "policy.kind": kind or payload_type,
                    "policy.decision": body.get("decision") or body.get("policy_result") or body.get("decision_source"),
                    "command": _command(body) or None,
                    "tool.input": json.dumps(body, ensure_ascii=False)[:4000],
                },
            )
            continue

        if kind in TOOL_START_KINDS:
            name = _tool_name(body, kind)
            tool_id = new_id("s")
            key = _command(body) or _path(body) or name
            open_tools[key] = tool_id
            extra = {}
            if kind == "side_effect_intent" and body.get("policy_decision"):
                extra["policy.decision"] = body.get("policy_decision")
            writer.emit(
                ts=ts,
                kind="tool_call",
                phase="start",
                span_id=tool_id,
                parent_id=llm_id or agent_id,
                status="running",
                agent=AGENT,
                attrs=tool_attrs(name, {"command": _command(body), "path": _path(body), "contents": body.get("contents")}, extra),
            )
            if body.get("contents") and _path(body):
                writer.emit(
                    ts=ts,
                    kind="fs_change",
                    phase="end",
                    span_id=new_id("s"),
                    parent_id=tool_id,
                    agent=AGENT,
                    attrs={"fs.path": _path(body), "path": _path(body), "fs.op": "write"},
                )
            continue

        if kind in TOOL_END_KINDS:
            name = _tool_name(body, kind)
            key = _command(body) or _path(body) or name
            tool_id = open_tools.pop(key, None) or new_id("s")
            code = _exit_code(body)
            status = "ok" if code == 0 or (code is None and str(body.get("status") or "ok") in {"ok", "success", "completed"}) else "error"
            attrs = tool_attrs(name, {"command": _command(body), "path": _path(body)})
            if code is not None:
                attrs["exit_code"] = code
            out_text = _output(body)
            if out_text:
                attrs["tool.output"] = out_text
            writer.emit(
                ts=ts,
                kind="tool_call",
                phase="end",
                span_id=tool_id,
                parent_id=llm_id or agent_id,
                status=status,
                agent=AGENT,
                attrs=attrs,
            )
            continue

        if kind in {"session.end", "session.ended"}:
            continue

        # Preserve otherwise-unmapped official records as observer notes so a
        # later real-session pass can tighten the mapping.
        if kind or payload_type:
            notes += 1
            writer.emit(
                ts=ts,
                kind="observer_note",
                phase="end",
                span_id=new_id("s"),
                parent_id=agent_id,
                agent=AGENT,
                attrs={
                    "note": f"Unmapped Muse record kind={kind or payload_type} sequence={env.get('sequence')}",
                    "muse.kind": kind,
                    "muse.payload_type": payload_type,
                    "muse.sequence": env.get("sequence"),
                },
            )

    if llm_id:
        writer.emit(ts=last_ts, kind="llm_call", phase="end", span_id=llm_id, parent_id=agent_id, status="ok", agent=AGENT, attrs={"gen_ai.request.model": model or "unknown"})
    writer.emit(ts=last_ts, kind="agent", phase="end", span_id=agent_id, parent_id=run_id, status="ok", agent=AGENT, attrs={})
    writer.emit(ts=last_ts, kind="run", phase="end", span_id=run_id, parent_id=None, status="ok", attrs={})
    writer.close()
    return {"session_id": session_id, "events": writer.seq, "unmapped_notes": notes, "note": UNTESTED_NOTE}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", help="session.jsonl, a session directory, or a muse export JSON file")
    p.add_argument("-o", "--output", required=True, help="Nenya JSONL output path")
    args = p.parse_args(argv)
    src = Path(args.source).expanduser()
    if not src.exists():
        print(f"not found: {src}", file=sys.stderr)
        return 1
    out = Path(args.output).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    info = convert_file(src, out)
    print(f"OK muse -> {out} ({info['events']} events, session {info['session_id']}, {UNTESTED_NOTE})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
