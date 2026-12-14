#!/usr/bin/env python3
"""Convert an agent-strace session (or a Codex/Cursor log via a local import) to Nenya v0.1.

Official store (https://github.com/Siddhant-K-code/agent-trace):

  .agent-traces/<session-id>/
    meta.json
    events.ndjson

Each event is a JSON line with event_type, timestamp (unix seconds), event_id,
session_id, optional parent_id, and a data object. Published event types include
session_start, session_end, user_prompt, assistant_response, tool_call,
tool_result, llm_request, llm_response, file_read, file_write, decision, error.

Evidence labels (observed / inferred / missing), after the project's evidence-
health idea: a recorded event is observed; a tool or LLM request with no
result is missing; a field derived from another event (for example a command
copied from the parent tool_call onto its result) is inferred.

Official `agent-strace import` documents Claude Code JSONL only. Codex and
Cursor are documented as hook-capture providers (`setup --cli codex|cursor`).
This tool does not install those hooks. `--from-codex` and `--from-cursor`
write a local agent-strace session directory from an existing rollout or
Cursor transcript, then convert it.

Usage:
  python3 agentstrace_to_nenya.py .agent-traces/SESSION -o traces/strace/SESSION.jsonl
  python3 agentstrace_to_nenya.py --from-codex ~/.codex/sessions/.../rollout-*.jsonl -o traces/strace/codex.jsonl
  python3 agentstrace_to_nenya.py --from-cursor TRANSCRIPT.jsonl -o traces/strace/cursor.jsonl
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from nenya_common import (
    SCHEMA_VERSION,
    EventWriter,
    canonical_tool,
    new_id,
    parse_maybe_json,
    tool_attrs,
)

AGENT = "agent-strace"
SOURCE_KIND = "agent-strace"
OBSERVED = "observed"
INFERRED = "inferred"
MISSING = "missing"


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def ts_of(event: dict[str, Any]) -> str:
    raw = event.get("timestamp")
    if isinstance(raw, (int, float)):
        return datetime.fromtimestamp(raw, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    if isinstance(raw, str) and raw:
        if raw.endswith("Z") or "+" in raw[10:]:
            return raw
        return raw
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_session(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if path.is_file() and path.name == "events.ndjson":
        path = path.parent
    if path.is_file() and path.suffix == ".jsonl":
        # A bare events dump without meta.
        evs = _load_ndjson(path)
        meta = {"session_id": path.stem, "source": str(path)}
        return meta, evs
    meta_p = path / "meta.json"
    ev_p = path / "events.ndjson"
    meta = json.loads(meta_p.read_text(encoding="utf-8")) if meta_p.is_file() else {"session_id": path.name}
    evs = _load_ndjson(ev_p) if ev_p.is_file() else []
    return meta, evs


def _load_ndjson(path: Path) -> list[dict[str, Any]]:
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def evidence_for(events: list[dict[str, Any]]) -> dict[str, str]:
    """Map event_id -> observed/inferred/missing for related facts."""
    labels: dict[str, str] = {}
    by_id = {e.get("event_id"): e for e in events if e.get("event_id")}
    results_for: set[str] = set()
    llm_results: set[str] = set()
    for e in events:
        et = e.get("event_type")
        eid = e.get("event_id")
        if eid:
            labels[str(eid)] = OBSERVED
        parent = e.get("parent_id")
        if et == "tool_result" and parent:
            results_for.add(str(parent))
        if et in {"llm_response", "assistant_response"} and parent:
            llm_results.add(str(parent))
    for e in events:
        et = e.get("event_type")
        eid = str(e.get("event_id") or "")
        if et == "tool_call" and eid not in results_for:
            labels[eid] = MISSING  # call observed, result missing — flag the gap on the call
        if et == "llm_request" and eid not in llm_results:
            labels[eid] = MISSING
    return labels


def convert_session(path: Path, out: Path) -> dict[str, Any]:
    meta, events = load_session(path)
    session_id = str(meta.get("session_id") or path.name)
    labels = evidence_for(events)
    t0 = ts_of(events[0]) if events else datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    provider = meta.get("provider") or meta.get("cli") or (events[0].get("data") or {}).get("provider") if events else None
    cwd = meta.get("cwd") or meta.get("working_directory")
    for e in events:
        data = _as_dict(e.get("data"))
        cwd = data.get("cwd") or cwd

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
            "cursor.source": str(path),
            "cursor.project_dir": cwd,
            "agent_strace.session_id": session_id,
            "agent_strace.provider": provider,
            "agent_strace.meta": {k: meta[k] for k in list(meta)[:20] if k in meta and not str(k).endswith("email")},
        },
    )
    writer.emit(
        ts=t0,
        kind="agent",
        phase="start",
        span_id=agent_id,
        parent_id=run_id,
        status="running",
        agent=str(provider or AGENT),
        attrs={"task": "agent-strace-session", "session_id": session_id},
    )

    llm_id: str | None = None
    tool_spans: dict[str, str] = {}
    last_ts = t0
    gaps: list[str] = []

    def ensure_llm(ts: str) -> str:
        nonlocal llm_id
        if llm_id:
            return llm_id
        llm_id = new_id("s")
        writer.emit(ts=ts, kind="llm_call", phase="start", span_id=llm_id, parent_id=agent_id, status="running", agent=str(provider or AGENT), attrs={})
        return llm_id

    for ev in events:
        ts = ts_of(ev)
        last_ts = ts
        et = ev.get("event_type") or ""
        data = _as_dict(ev.get("data"))
        eid = str(ev.get("event_id") or "")
        src = labels.get(eid, OBSERVED)
        ev_attrs_src = {"agent_strace.event_id": eid, "nenya.evidence_source": src}

        if et in {"session_start", "session_end"}:
            continue
        if et == "user_prompt":
            text = data.get("prompt") or data.get("text") or data.get("content") or ""
            writer.emit(ts=ts, kind="agent", phase="update", span_id=agent_id, parent_id=run_id, agent=str(provider or AGENT), attrs={**ev_attrs_src, "user.message": str(text)})
            continue
        if et in {"llm_request"}:
            ensure_llm(ts)
            if src == MISSING:
                gaps.append(f"llm_request {eid} has no llm_response")
            continue
        if et in {"llm_response", "assistant_response"}:
            parent = ensure_llm(ts)
            text = data.get("text") or data.get("content") or data.get("response") or ""
            attrs = {**ev_attrs_src, "assistant.message": str(text) if text else None, "gen_ai.request.model": data.get("model")}
            usage = data.get("usage") or data.get("token_usage")
            if usage:
                attrs["gen_ai.usage"] = usage
            writer.emit(ts=ts, kind="llm_call", phase="update", span_id=parent, parent_id=agent_id, agent=str(provider or AGENT), attrs={k: v for k, v in attrs.items() if v is not None})
            continue
        if et == "tool_call":
            name = data.get("tool_name") or data.get("name") or data.get("tool") or "tool"
            args = data.get("arguments") or data.get("input") or data.get("args") or {}
            span = new_id("s")
            if eid:
                tool_spans[eid] = span
            writer.emit(ts=ts, kind="tool_call", phase="start", span_id=span, parent_id=llm_id or agent_id, status="running", agent=str(provider or AGENT), attrs={**tool_attrs(str(name), args), **ev_attrs_src})
            if src == MISSING:
                gaps.append(f"tool_call {eid} ({name}) has no tool_result")
            continue
        if et == "tool_result":
            parent = ev.get("parent_id")
            span = tool_spans.get(str(parent), new_id("s"))
            output = data.get("output") or data.get("result") or data.get("content") or ""
            code = data.get("exit_code")
            if code is None and data.get("success") is False:
                code = 1
            if code is None and data.get("success") is True:
                code = 0
            name = data.get("tool_name") or data.get("name") or "tool"
            # If the result omitted the command, copy it from the parent call (inferred).
            parent_ev = next((x for x in events if str(x.get("event_id")) == str(parent)), None)
            inferred = {}
            if parent_ev and not data.get("arguments"):
                inferred_cmd = _as_dict(parent_ev.get("data")).get("arguments")
                if inferred_cmd:
                    inferred = {"tool.input": inferred_cmd, "nenya.evidence_source": INFERRED}
            status = "ok" if code in (0, None) and data.get("success") is not False else "error"
            attrs = {**tool_attrs(str(name), data.get("arguments") or inferred.get("tool.input")), **ev_attrs_src, "tool.output": str(output) if output else None}
            if code is not None:
                attrs["exit_code"] = code
            if inferred:
                attrs["nenya.evidence_source_command"] = INFERRED
            writer.emit(ts=ts, kind="tool_call", phase="end", span_id=span, parent_id=llm_id or agent_id, status=status, agent=str(provider or AGENT), attrs={k: v for k, v in attrs.items() if v is not None})
            continue
        if et == "file_read":
            path_s = data.get("path") or data.get("file")
            writer.emit(ts=ts, kind="tool_call", phase="end", span_id=new_id("s"), parent_id=agent_id, status="ok", agent=str(provider or AGENT), attrs={**ev_attrs_src, "gen_ai.tool.name": "read_file", "path": path_s})
            continue
        if et == "file_write":
            path_s = data.get("path") or data.get("file")
            span = new_id("s")
            writer.emit(ts=ts, kind="tool_call", phase="end", span_id=span, parent_id=agent_id, status="ok", agent=str(provider or AGENT), attrs={**ev_attrs_src, "gen_ai.tool.name": "edit_file", "path": path_s})
            writer.emit(ts=ts, kind="fs_change", phase="end", span_id=new_id("s"), parent_id=span, agent=str(provider or AGENT), attrs={**ev_attrs_src, "fs.path": path_s, "path": path_s, "fs.op": "write"})
            continue
        if et == "decision":
            writer.emit(ts=ts, kind="observer_note", phase="end", span_id=new_id("s"), parent_id=agent_id, agent=str(provider or AGENT), attrs={**ev_attrs_src, "note": data.get("choice") or data.get("text") or json.dumps(data)[:500]})
            continue
        if et == "error":
            writer.emit(ts=ts, kind="error", phase="end", span_id=new_id("s"), parent_id=agent_id, status="error", agent=str(provider or AGENT), attrs={**ev_attrs_src, "error.message": data.get("message") or data.get("error") or json.dumps(data)[:1000]})
            continue
        writer.emit(ts=ts, kind="observer_note", phase="end", span_id=new_id("s"), parent_id=agent_id, agent=str(provider or AGENT), attrs={**ev_attrs_src, "note": f"Unmapped agent-strace event_type={et}", "data": data})

    for gap in gaps:
        writer.emit(ts=last_ts, kind="observer_note", phase="end", span_id=new_id("s"), parent_id=agent_id, agent=str(provider or AGENT), attrs={"nenya.evidence_source": MISSING, "note": gap})
    if llm_id:
        writer.emit(ts=last_ts, kind="llm_call", phase="end", span_id=llm_id, parent_id=agent_id, status="ok", agent=str(provider or AGENT), attrs={})
    writer.emit(ts=last_ts, kind="agent", phase="end", span_id=agent_id, parent_id=run_id, status="ok", agent=str(provider or AGENT), attrs={})
    writer.emit(ts=last_ts, kind="run", phase="end", span_id=run_id, parent_id=None, status="ok", attrs={"agent_strace.gaps": gaps})
    writer.close()
    return {"session_id": session_id, "events": writer.seq, "gaps": gaps, "labels": {OBSERVED: list(labels.values()).count(OBSERVED), MISSING: list(labels.values()).count(MISSING)}}


# --- Local import of Codex / Cursor logs into an agent-strace session dir -----

def write_store(store: Path, session_id: str, meta: dict[str, Any], events: list[dict[str, Any]]) -> Path:
    dest = store / session_id
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")
    with (dest / "events.ndjson").open("w", encoding="utf-8") as fh:
        for ev in events:
            fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
    return dest


def _eid() -> str:
    return uuid.uuid4().hex[:12]


def _unix(ts: Any) -> float:
    if isinstance(ts, (int, float)):
        return float(ts)
    if isinstance(ts, str) and ts:
        text = ts[:-1] + "+00:00" if ts.endswith("Z") else ts
        try:
            return datetime.fromisoformat(text).timestamp()
        except ValueError:
            return time.time()
    return time.time()


def import_codex_rollout(src: Path, store: Path) -> Path:
    """Project a Codex rollout JSONL into agent-strace events. Not official import."""
    session_id = src.stem.replace("rollout-", "") or _eid()
    events: list[dict[str, Any]] = []
    t0 = time.time()
    start_id = _eid()
    events.append({"event_type": "session_start", "timestamp": t0, "event_id": start_id, "session_id": session_id, "data": {"provider": "codex", "source": str(src), "import": "nenya-local-from-codex"}})
    for line in src.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        typ = rec.get("type") or rec.get("record_type") or ""
        payload = rec.get("payload") or rec.get("item") or rec
        ts = _unix(rec.get("timestamp") or rec.get("created_at"))
        # Defensive: common Codex rollout / exec shapes.
        text = ""
        role = ""
        if typ in {"event_msg", "response_item", "item.completed", "item_completed"}:
            inner = payload if isinstance(payload, dict) else {}
            role = inner.get("role") or (inner.get("type") or "")
            text = inner.get("text") or inner.get("content") or ""
            if isinstance(text, list):
                text = " ".join(str(x.get("text") or x) if isinstance(x, dict) else str(x) for x in text)
        if typ in {"user_message", "event_msg"} and (role in {"user", ""} and rec.get("payload", {}).get("type") == "user_message" or typ == "user_message"):
            events.append({"event_type": "user_prompt", "timestamp": ts, "event_id": _eid(), "session_id": session_id, "data": {"prompt": str(text or payload)}})
            continue
        # Also flatten message objects
        msg = rec.get("message") or rec.get("item")
        if isinstance(msg, dict):
            role = msg.get("role") or role
            content = msg.get("content")
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                bits = []
                for b in content:
                    if isinstance(b, dict) and b.get("text"):
                        bits.append(b["text"])
                    elif isinstance(b, str):
                        bits.append(b)
                text = "\n".join(bits)
        if role == "user" and text:
            events.append({"event_type": "user_prompt", "timestamp": ts, "event_id": _eid(), "session_id": session_id, "data": {"prompt": text}})
        elif role in {"assistant", "system"} and text:
            events.append({"event_type": "assistant_response", "timestamp": ts, "event_id": _eid(), "session_id": session_id, "data": {"text": text, "model": rec.get("model")}})
        # Command execution
        cmd = None
        exit_code = None
        for obj in (rec, payload if isinstance(payload, dict) else {}, msg if isinstance(msg, dict) else {}):
            if obj.get("command") and not cmd:
                cmd = obj.get("command")
            if obj.get("exit_code") is not None:
                exit_code = obj.get("exit_code")
            if obj.get("type") in {"CommandExecution", "command_execution", "exec"}:
                cmd = obj.get("command") or obj.get("args") or cmd
                exit_code = obj.get("exit_code") if obj.get("exit_code") is not None else exit_code
        if cmd:
            if isinstance(cmd, list):
                cmd = " ".join(str(x) for x in cmd)
            cid = _eid()
            events.append({"event_type": "tool_call", "timestamp": ts, "event_id": cid, "session_id": session_id, "data": {"tool_name": "shell", "arguments": {"command": cmd}}})
            rid = _eid()
            events.append({"event_type": "tool_result", "timestamp": ts, "event_id": rid, "parent_id": cid, "session_id": session_id, "data": {"tool_name": "shell", "exit_code": exit_code, "output": rec.get("output") or (payload.get("output") if isinstance(payload, dict) else "") or ""}})
    events.append({"event_type": "session_end", "timestamp": _unix(None) if not events else events[-1]["timestamp"], "event_id": _eid(), "session_id": session_id, "data": {}})
    meta = {"session_id": session_id, "provider": "codex", "source": str(src), "import": "nenya-local-from-codex", "note": "Not official agent-strace import (Claude JSONL only). Local projection of a Codex rollout."}
    return write_store(store, session_id, meta, events)


def import_cursor_transcript(src: Path, store: Path) -> Path:
    """Project a Cursor agent-transcript JSONL into agent-strace events. Not official import."""
    session_id = src.stem or _eid()
    events: list[dict[str, Any]] = []
    first = True
    for line in src.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        ts = _unix(rec.get("timestamp") or rec.get("createdAt") or rec.get("ts"))
        if first:
            events.append({"event_type": "session_start", "timestamp": ts, "event_id": _eid(), "session_id": session_id, "data": {"provider": "cursor", "source": str(src), "import": "nenya-local-from-cursor"}})
            first = False
        role = rec.get("role") or (rec.get("message") or {}).get("role")
        typ = rec.get("type") or rec.get("kind")
        msg = rec.get("message") or rec
        content = msg.get("content") if isinstance(msg, dict) else None
        text = content if isinstance(content, str) else ""
        if isinstance(content, list):
            bits = []
            for b in content:
                if isinstance(b, dict) and b.get("text"):
                    bits.append(b["text"])
                elif isinstance(b, str):
                    bits.append(b)
            text = "\n".join(bits)
        if role == "user" or typ in {"user", "user_message"}:
            if text:
                events.append({"event_type": "user_prompt", "timestamp": ts, "event_id": _eid(), "session_id": session_id, "data": {"prompt": text}})
        elif role == "assistant" or typ in {"assistant", "assistant_message"}:
            if text:
                events.append({"event_type": "assistant_response", "timestamp": ts, "event_id": _eid(), "session_id": session_id, "data": {"text": text}})
            # tool uses in content blocks
            blocks = content if isinstance(content, list) else []
            for b in blocks:
                if not isinstance(b, dict):
                    continue
                if b.get("type") in {"tool_use", "tool_call"} or b.get("name") and b.get("input") is not None:
                    cid = str(b.get("id") or _eid())
                    events.append({"event_type": "tool_call", "timestamp": ts, "event_id": cid, "session_id": session_id, "data": {"tool_name": b.get("name") or b.get("tool"), "arguments": b.get("input") or b.get("arguments") or {}}})
                if b.get("type") == "tool_result":
                    events.append({"event_type": "tool_result", "timestamp": ts, "event_id": _eid(), "parent_id": b.get("tool_use_id") or b.get("id"), "session_id": session_id, "data": {"output": b.get("content") or b.get("result") or ""}})
    events.append({"event_type": "session_end", "timestamp": events[-1]["timestamp"] if events else time.time(), "event_id": _eid(), "session_id": session_id, "data": {}})
    meta = {"session_id": session_id, "provider": "cursor", "source": str(src), "import": "nenya-local-from-cursor", "note": "Not official agent-strace import (Claude JSONL only). Local projection of a Cursor transcript."}
    return write_store(store, session_id, meta, events)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", nargs="?", help="agent-strace session directory (or events.ndjson)")
    p.add_argument("-o", "--output", required=True, help="Nenya JSONL output path")
    p.add_argument("--from-codex", help="Project a Codex rollout JSONL into a local agent-strace session, then convert")
    p.add_argument("--from-cursor", help="Project a Cursor transcript JSONL into a local agent-strace session, then convert")
    p.add_argument("--store", default="", help="Directory for the local agent-strace session (default: <output-dir>/../.agent-traces or ./.agent-traces)")
    args = p.parse_args(argv)
    out = Path(args.output).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    store = Path(args.store).expanduser() if args.store else (out.parent.parent / ".agent-traces")
    src_dir: Path
    if args.from_codex:
        src_dir = import_codex_rollout(Path(args.from_codex).expanduser(), store)
        print(f"local agent-strace session (from Codex rollout) -> {src_dir}")
    elif args.from_cursor:
        src_dir = import_cursor_transcript(Path(args.from_cursor).expanduser(), store)
        print(f"local agent-strace session (from Cursor transcript) -> {src_dir}")
    elif args.source:
        src_dir = Path(args.source).expanduser()
        if not src_dir.exists():
            print(f"not found: {src_dir}", file=sys.stderr)
            return 1
    else:
        print("provide a session directory, --from-codex, or --from-cursor", file=sys.stderr)
        return 2
    info = convert_session(src_dir, out)
    print(f"OK agent-strace -> {out} ({info['events']} events, session {info['session_id']}, gaps={len(info['gaps'])})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
