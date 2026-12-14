#!/usr/bin/env python3
"""Cursor hook that appends Nenya v0.1 events for a conversation.

Always allows the action. Failures are written to
~/nenya-traces/_hook_errors.log and never propagated to Cursor.

Stdin: hook JSON. Stdout: the allow/continue JSON the hook type requires.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import sys
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

INLINE_LIMIT = 4096
SCHEMA_VERSION = "0.1"
AGENT_NAME = "cursor"

TRACE_DIR = Path(os.environ.get("NENYA_TRACE_DIR") or (Path.home() / "nenya-traces"))
ERROR_LOG = TRACE_DIR / "_hook_errors.log"

CANONICAL_TOOL = {
    "Read": "read_file",
    "Write": "edit_file",
    "StrReplace": "edit_file",
    "Shell": "shell",
    "Bash": "shell",
}

PERMISSION_HOOKS = frozenset(
    {
        "preToolUse",
        "beforeShellExecution",
        "beforeMCPExecution",
        "beforeReadFile",
        "subagentStart",
    }
)
CONTINUE_HOOKS = frozenset({"beforeSubmitPrompt"})

SECRET_RE = re.compile(
    r"(?i)("
    r"sk-[A-Za-z0-9_-]{16,}"
    r"|ghp_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|AKIA[A-Z0-9]{16}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|redis://[^\s\"']+"
    r"|postgres://[^\s\"']+"
    r"|mysql://[^\s\"']+"
    r"|api[_-]?key\s*[:=]\s*\S+"
    r"|bearer\s+[A-Za-z0-9._\-]+"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r")"
)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def redact(value: Any) -> Any:
    if isinstance(value, str):
        return SECRET_RE.sub("[REDACTED]", value)
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    return value


def log_error(msg: str) -> None:
    try:
        TRACE_DIR.mkdir(parents=True, exist_ok=True)
        ts = now_iso()
        text = redact(msg)
        with ERROR_LOG.open("a", encoding="utf-8") as f:
            f.write(f"{ts} {text}\n")
    except Exception:
        pass


def hook_response(event: str | None) -> dict[str, Any]:
    if event in PERMISSION_HOOKS:
        return {"permission": "allow"}
    if event in CONTINUE_HOOKS:
        return {"continue": True}
    if not event:
        return {"permission": "allow", "continue": True}
    return {}


def emit_response(resp: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(resp, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def safe_conv_id(raw: Any) -> str:
    text = str(raw or "").strip() or "unknown"
    text = re.sub(r"[^A-Za-z0-9._-]", "_", text)
    return text[:120] or "unknown"


def parse_maybe_json(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, str):
        s = value.strip()
        if s[:1] in "{[":
            try:
                return json.loads(s)
            except json.JSONDecodeError:
                return value
    return value


def blobify(data: str, blobs_dir: Path) -> Any:
    raw = data.encode("utf-8")
    if len(raw) <= INLINE_LIMIT:
        return data
    digest = hashlib.sha256(raw).hexdigest()
    blobs_dir.mkdir(parents=True, exist_ok=True)
    path = blobs_dir / digest
    if not path.exists():
        path.write_bytes(raw)
    return {"blob": f"sha256:{digest}"}


def maybe_blob_attrs(attrs: dict[str, Any], blobs_dir: Path) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in attrs.items():
        if isinstance(v, str) and len(v.encode("utf-8")) > INLINE_LIMIT:
            out[k] = blobify(v, blobs_dir)
        elif isinstance(v, dict) and "blob" not in v:
            out[k] = maybe_blob_attrs(v, blobs_dir)
        else:
            out[k] = v
    return out


def canonical_tool(name: str) -> str:
    return CANONICAL_TOOL.get(name, name)


def input_as_dict(tool_input: Any) -> dict[str, Any]:
    parsed = parse_maybe_json(tool_input)
    return parsed if isinstance(parsed, dict) else {}


def tool_attrs(name: str, tool_input: Any, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    inp = input_as_dict(tool_input)
    dumped = tool_input if isinstance(tool_input, str) else json.dumps(inp, ensure_ascii=False)
    attrs: dict[str, Any] = {
        "gen_ai.tool.name": canonical_tool(name),
        "cursor.tool": name,
        "tool.input": dumped,
    }
    if inp.get("path"):
        attrs["path"] = inp["path"]
    if inp.get("command"):
        attrs["command"] = inp["command"]
    if inp.get("working_directory"):
        attrs["cwd"] = inp["working_directory"]
    if extra:
        attrs.update({k: v for k, v in extra.items() if v is not None})
    return attrs


def extract_exit(payload: Any) -> int | None:
    if not isinstance(payload, dict):
        return None
    for key in ("exitCode", "exit_code", "code"):
        if key in payload and isinstance(payload[key], int):
            return payload[key]
    return None


class TraceLock:
    """Exclusive lock around one conversation's JSONL + state."""

    def __init__(self, conv_id: str):
        TRACE_DIR.mkdir(parents=True, exist_ok=True)
        self.trace_path = TRACE_DIR / f"{conv_id}.jsonl"
        self.state_path = TRACE_DIR / f"{conv_id}.state.json"
        self.blobs_dir = TRACE_DIR / "blobs"
        self._fh = open(self.state_path, "a+", encoding="utf-8")
        fcntl.flock(self._fh, fcntl.LOCK_EX)
        self._fh.seek(0)
        raw = self._fh.read()
        try:
            self.state: dict[str, Any] = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            self.state = {}
        if not self.state:
            self.state = {
                "trace_id": f"trace_{conv_id}",
                "run_span_id": new_id("run"),
                "agent_span_id": new_id("s"),
                "seq": 0,
                "run_started": False,
                "run_ended": False,
                "llm_span_id": None,
                "open_tools": {},
            }

    def close(self) -> None:
        try:
            self._fh.seek(0)
            self._fh.truncate()
            json.dump(self.state, self._fh, ensure_ascii=False)
            self._fh.flush()
            os.fsync(self._fh.fileno())
        finally:
            try:
                fcntl.flock(self._fh, fcntl.LOCK_UN)
            finally:
                self._fh.close()

    def emit(
        self,
        *,
        kind: str,
        phase: str,
        span_id: str,
        parent_id: str | None,
        status: str | None = None,
        agent: str | None = AGENT_NAME,
        schema_version: str | None = None,
        attrs: dict[str, Any] | None = None,
    ) -> None:
        ev: dict[str, Any] = {
            "ts": now_iso(),
            "seq": int(self.state["seq"]),
            "trace_id": self.state["trace_id"],
            "span_id": span_id,
            "parent_id": parent_id,
            "kind": kind,
            "phase": phase,
        }
        if status is not None:
            ev["status"] = status
        if agent is not None:
            ev["agent"] = agent
        if schema_version is not None:
            ev["schema_version"] = schema_version
        ev["attrs"] = maybe_blob_attrs(redact(attrs or {}), self.blobs_dir)
        line = json.dumps(ev, ensure_ascii=False, separators=(",", ":"))
        with self.trace_path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
            f.flush()
        self.state["seq"] = int(self.state["seq"]) + 1

    def ensure_run(self, payload: dict[str, Any]) -> None:
        if self.state.get("run_started"):
            return
        roots = payload.get("workspace_roots") or []
        project_dir = os.environ.get("CURSOR_PROJECT_DIR") or (roots[0] if roots else None)
        attrs = {
            "agent.default": AGENT_NAME,
            "cursor.source_kind": "cursor-hooks",
            "cursor.hook": payload.get("hook_event_name"),
            "composer_mode": payload.get("composer_mode"),
            "is_background_agent": payload.get("is_background_agent"),
        }
        if project_dir:
            attrs["cursor.project_dir"] = project_dir
        if payload.get("model") or payload.get("model_id"):
            attrs["gen_ai.request.model"] = payload.get("model_id") or payload.get("model")
        self.emit(
            kind="run",
            phase="start",
            span_id=self.state["run_span_id"],
            parent_id=None,
            status="running",
            agent=None,
            schema_version=SCHEMA_VERSION,
            attrs=attrs,
        )
        task = payload.get("prompt") or payload.get("task") or "cursor-session"
        if not isinstance(task, str):
            task = "cursor-session"
        self.emit(
            kind="agent",
            phase="start",
            span_id=self.state["agent_span_id"],
            parent_id=self.state["run_span_id"],
            status="running",
            attrs={"task": task[:200], "composer_mode": payload.get("composer_mode")},
        )
        self.state["run_started"] = True

    def end_run(self, status: str, attrs: dict[str, Any] | None = None) -> None:
        if not self.state.get("run_started") or self.state.get("run_ended"):
            return
        self.close_open_tools(status if status in ("ok", "error", "cancelled") else "ok")
        self.end_llm(status if status in ("ok", "error", "cancelled") else "ok")
        self.emit(
            kind="agent",
            phase="end",
            span_id=self.state["agent_span_id"],
            parent_id=self.state["run_span_id"],
            status=status if status in ("ok", "error", "cancelled") else "ok",
            attrs=attrs or {},
        )
        self.emit(
            kind="run",
            phase="end",
            span_id=self.state["run_span_id"],
            parent_id=None,
            status=status if status in ("ok", "error", "cancelled") else "ok",
            agent=None,
            attrs=attrs or {},
        )
        self.state["run_ended"] = True

    def end_llm(self, status: str, attrs: dict[str, Any] | None = None) -> None:
        sid = self.state.get("llm_span_id")
        if not sid:
            return
        self.emit(
            kind="llm_call",
            phase="end",
            span_id=sid,
            parent_id=self.state["agent_span_id"],
            status=status,
            attrs=attrs or {},
        )
        self.state["llm_span_id"] = None

    def close_open_tools(self, status: str) -> None:
        open_tools: dict[str, Any] = self.state.get("open_tools") or {}
        for key, rec in list(open_tools.items()):
            if rec.get("ended"):
                continue
            self.emit(
                kind="tool_call",
                phase="end",
                span_id=rec["span_id"],
                parent_id=rec.get("parent_id") or self.state["agent_span_id"],
                status=status,
                attrs=rec.get("attrs") or {},
            )
            rec["ended"] = True
            open_tools[key] = rec
        self.state["open_tools"] = open_tools


def start_tool(lock: TraceLock, *, key: str, name: str, tool_input: Any, extra: dict[str, Any] | None = None, call_id: Any = None) -> str:
    open_tools: dict[str, Any] = lock.state.setdefault("open_tools", {})
    if key in open_tools and not open_tools[key].get("ended"):
        return open_tools[key]["span_id"]
    span_id = new_id("s")
    attrs = tool_attrs(name, tool_input, extra)
    if call_id:
        attrs["gen_ai.tool.call.id"] = str(call_id)
    parent = lock.state["agent_span_id"]
    lock.emit(
        kind="tool_call",
        phase="start",
        span_id=span_id,
        parent_id=parent,
        status="running",
        attrs=attrs,
    )
    open_tools[key] = {
        "span_id": span_id,
        "parent_id": parent,
        "name": name,
        "ended": False,
        "attrs": attrs,
        "command": attrs.get("command"),
        "path": attrs.get("path"),
    }
    lock.state["open_tools"] = open_tools
    return span_id


def _find_tool(open_tools: dict[str, Any], key: str | None, name: str | None, extra: dict[str, Any] | None, tool_input: Any, *, include_ended: bool = False) -> tuple[str | None, dict[str, Any] | None]:
    rec = open_tools.get(key) if key else None
    rec_key = key if rec is not None else None
    if rec is None and name:
        cmd = (extra or {}).get("command") or input_as_dict(tool_input).get("command")
        path = (extra or {}).get("path") or input_as_dict(tool_input).get("path")
        for cand_key, candidate in reversed(list(open_tools.items())):
            if not include_ended and candidate.get("ended"):
                continue
            if candidate.get("name") == name or (cmd and candidate.get("command") == cmd) or (path and candidate.get("path") == path):
                return cand_key, candidate
    return rec_key, rec


def update_tool(
    lock: TraceLock,
    *,
    key: str | None,
    extra: dict[str, Any] | None = None,
    name: str | None = None,
    tool_input: Any = None,
) -> str | None:
    """Enrich an open tool span without ending it (e.g. afterShellExecution before postToolUse)."""
    open_tools: dict[str, Any] = lock.state.setdefault("open_tools", {})
    rec_key, rec = _find_tool(open_tools, key, name, extra, tool_input)
    if rec is None or rec.get("ended"):
        return None
    attrs = dict(rec.get("attrs") or {})
    if extra:
        attrs.update({k: v for k, v in extra.items() if v is not None})
    lock.emit(
        kind="tool_call",
        phase="update",
        span_id=rec["span_id"],
        parent_id=rec.get("parent_id") or lock.state["agent_span_id"],
        status="running",
        attrs=attrs,
    )
    rec["attrs"] = attrs
    open_tools[rec_key] = rec
    lock.state["open_tools"] = open_tools
    return rec["span_id"]


def end_tool(
    lock: TraceLock,
    *,
    key: str | None,
    status: str,
    extra: dict[str, Any] | None = None,
    name: str | None = None,
    tool_input: Any = None,
) -> str | None:
    open_tools: dict[str, Any] = lock.state.setdefault("open_tools", {})
    rec_key, rec = _find_tool(open_tools, key, name, extra, tool_input, include_ended=True)
    attrs = dict((rec or {}).get("attrs") or {})
    if extra:
        attrs.update({k: v for k, v in extra.items() if v is not None})
    if rec and rec.get("ended"):
        # Already closed (rare). Attach leftover fields as an update so exit codes are not lost.
        lock.emit(
            kind="tool_call",
            phase="update",
            span_id=rec["span_id"],
            parent_id=rec.get("parent_id") or lock.state["agent_span_id"],
            status=status,
            attrs=attrs,
        )
        rec["attrs"] = attrs
        open_tools[rec_key] = rec
        lock.state["open_tools"] = open_tools
        return rec["span_id"]
    if rec and not rec.get("ended"):
        lock.emit(
            kind="tool_call",
            phase="end",
            span_id=rec["span_id"],
            parent_id=rec.get("parent_id") or lock.state["agent_span_id"],
            status=status,
            attrs=attrs,
        )
        rec["ended"] = True
        rec["attrs"] = attrs
        open_tools[rec_key] = rec
        lock.state["open_tools"] = open_tools
        return rec["span_id"]
    # No start seen; emit a start+end pair so the trace stays complete.
    new_key = key or new_id("orphan")
    span_id = start_tool(lock, key=new_key, name=name or "tool", tool_input=tool_input, extra=extra)
    rec = open_tools.get(new_key)
    if rec and not rec.get("ended"):
        lock.emit(
            kind="tool_call",
            phase="end",
            span_id=span_id,
            parent_id=lock.state["agent_span_id"],
            status=status,
            attrs=attrs or rec.get("attrs") or {},
        )
        rec["ended"] = True
        open_tools[new_key] = rec
        lock.state["open_tools"] = open_tools
    return span_id


def handle(payload: dict[str, Any]) -> None:
    event = payload.get("hook_event_name") or ""
    conv = safe_conv_id(payload.get("conversation_id") or payload.get("session_id"))
    lock = TraceLock(conv)
    try:
        lock.ensure_run(payload)
        _dispatch(lock, event, payload)
    finally:
        lock.close()


def _dispatch(lock: TraceLock, event: str, payload: dict[str, Any]) -> None:
    model = payload.get("model_id") or payload.get("model")
    generation = payload.get("generation_id")

    if event == "sessionStart":
        # ensure_run already emitted run/agent start.
        return

    if event == "beforeSubmitPrompt":
        lock.end_llm("ok")
        sid = new_id("s")
        attrs: dict[str, Any] = {
            "gen_ai.system": "cursor",
            "user.message": payload.get("prompt") or "",
            "generation_id": generation,
        }
        if model:
            attrs["gen_ai.request.model"] = model
        atts = payload.get("attachments")
        if atts:
            attrs["cursor.attachments"] = atts
        lock.emit(
            kind="llm_call",
            phase="start",
            span_id=sid,
            parent_id=lock.state["agent_span_id"],
            status="running",
            attrs=attrs,
        )
        lock.state["llm_span_id"] = sid
        return

    if event == "afterAgentThought":
        sid = new_id("s")
        parent = lock.state.get("llm_span_id") or lock.state["agent_span_id"]
        attrs = {"text": payload.get("text") or ""}
        if payload.get("duration_ms") is not None:
            attrs["duration_ms"] = payload.get("duration_ms")
        lock.emit(
            kind="thinking",
            phase="start",
            span_id=sid,
            parent_id=parent,
            status="running",
            attrs=attrs,
        )
        lock.emit(
            kind="thinking",
            phase="end",
            span_id=sid,
            parent_id=parent,
            status="ok",
            attrs=attrs,
        )
        return

    if event == "afterAgentResponse":
        attrs: dict[str, Any] = {"assistant.message": payload.get("text") or ""}
        if model:
            attrs["gen_ai.request.model"] = model
        sid = lock.state.get("llm_span_id")
        if sid:
            lock.emit(
                kind="llm_call",
                phase="update",
                span_id=sid,
                parent_id=lock.state["agent_span_id"],
                status="running",
                attrs=attrs,
            )
        else:
            # No beforeSubmitPrompt (e.g. some CLI -p sessions).
            sid = new_id("s")
            lock.emit(
                kind="llm_call",
                phase="start",
                span_id=sid,
                parent_id=lock.state["agent_span_id"],
                status="running",
                attrs=attrs,
            )
            lock.state["llm_span_id"] = sid
        return

    if event == "preToolUse":
        name = payload.get("tool_name") or "tool"
        use_id = payload.get("tool_use_id") or new_id("use")
        extra = {"cwd": payload.get("cwd"), "agent_message": payload.get("agent_message")}
        start_tool(
            lock,
            key=f"use:{use_id}",
            name=name,
            tool_input=payload.get("tool_input"),
            extra=extra,
            call_id=use_id,
        )
        # Also index shell commands for afterShellExecution, which has no tool_use_id.
        inp = input_as_dict(payload.get("tool_input"))
        if canonical_tool(name) == "shell" and inp.get("command"):
            open_tools = lock.state["open_tools"]
            open_tools[f"shell:{generation}:{inp['command']}"] = open_tools[f"use:{use_id}"]
            lock.state["open_tools"] = open_tools
        return

    if event == "postToolUse":
        name = payload.get("tool_name") or "tool"
        use_id = payload.get("tool_use_id")
        parsed = parse_maybe_json(payload.get("tool_output"))
        extra: dict[str, Any] = {
            "cwd": payload.get("cwd"),
            "duration_ms": payload.get("duration"),
            "tool.output": payload.get("tool_output")
            if isinstance(payload.get("tool_output"), str)
            else json.dumps(parsed, ensure_ascii=False)
            if parsed is not None
            else None,
        }
        code = extract_exit(parsed) if isinstance(parsed, dict) else None
        if code is not None:
            extra["exit_code"] = code
        if isinstance(parsed, dict) and parsed.get("stdout") is not None:
            extra["stdout"] = parsed.get("stdout")
        status = "error" if (code not in (None, 0)) else "ok"
        end_tool(
            lock,
            key=f"use:{use_id}" if use_id else None,
            status=status,
            extra=extra,
            name=name,
            tool_input=payload.get("tool_input"),
        )
        return

    if event == "postToolUseFailure":
        name = payload.get("tool_name") or "tool"
        use_id = payload.get("tool_use_id")
        extra = {
            "cwd": payload.get("cwd"),
            "duration_ms": payload.get("duration"),
            "error_message": payload.get("error_message"),
            "failure_type": payload.get("failure_type"),
            "is_interrupt": payload.get("is_interrupt"),
        }
        status = "cancelled" if payload.get("is_interrupt") or payload.get("failure_type") == "permission_denied" else "error"
        end_tool(
            lock,
            key=f"use:{use_id}" if use_id else None,
            status=status,
            extra=extra,
            name=name,
            tool_input=payload.get("tool_input"),
        )
        return

    if event == "beforeShellExecution":
        cmd = payload.get("command")
        key = f"shell:{generation}:{cmd}"
        open_tools = lock.state.get("open_tools") or {}
        if key in open_tools and not open_tools[key].get("ended"):
            # preToolUse already started this; record sandbox/cwd as an update.
            rec = open_tools[key]
            attrs = dict(rec.get("attrs") or {})
            attrs.update({"command": cmd, "cwd": payload.get("cwd"), "sandbox": payload.get("sandbox")})
            lock.emit(
                kind="tool_call",
                phase="update",
                span_id=rec["span_id"],
                parent_id=rec.get("parent_id") or lock.state["agent_span_id"],
                status="running",
                attrs=attrs,
            )
            rec["attrs"] = attrs
            open_tools[key] = rec
            lock.state["open_tools"] = open_tools
            return
        start_tool(
            lock,
            key=key,
            name="Shell",
            tool_input={"command": cmd, "working_directory": payload.get("cwd")},
            extra={"cwd": payload.get("cwd"), "sandbox": payload.get("sandbox"), "command": cmd},
        )
        return

    if event == "afterShellExecution":
        cmd = payload.get("command")
        extra = {
            "command": cmd,
            "tool.output": payload.get("output"),
            "duration_ms": payload.get("duration"),
            "sandbox": payload.get("sandbox"),
        }
        # Prefer to leave the span open for postToolUse, which carries the exit code.
        updated = update_tool(
            lock,
            key=f"shell:{generation}:{cmd}",
            extra=extra,
            name="Shell",
            tool_input={"command": cmd},
        )
        if updated is None:
            end_tool(
                lock,
                key=f"shell:{generation}:{cmd}",
                status="ok",
                extra=extra,
                name="Shell",
                tool_input={"command": cmd},
            )
        return

    if event == "beforeMCPExecution":
        name = payload.get("tool_name") or "MCP"
        extra = {
            "cursor.mcp_server": payload.get("mcp_server_name"),
            "cursor.mcp_server_url": payload.get("mcp_server_url") or payload.get("url"),
        }
        start_tool(
            lock,
            key=f"mcp:{generation}:{name}:{payload.get('tool_input')}",
            name=name,
            tool_input=payload.get("tool_input"),
            extra=extra,
        )
        return

    if event == "afterMCPExecution":
        name = payload.get("tool_name") or "MCP"
        extra = {
            "cursor.mcp_server": payload.get("mcp_server_name"),
            "tool.output": payload.get("result_json"),
            "duration_ms": payload.get("duration"),
        }
        end_tool(
            lock,
            key=f"mcp:{generation}:{name}:{payload.get('tool_input')}",
            status="ok",
            extra=extra,
            name=name,
            tool_input=payload.get("tool_input"),
        )
        return

    if event == "beforeReadFile":
        path = payload.get("file_path")
        # Skip a second start if preToolUse already opened this Read.
        open_tools = lock.state.get("open_tools") or {}
        already = any(
            not rec.get("ended")
            and rec.get("name") == "Read"
            and rec.get("path") == path
            for rec in open_tools.values()
        )
        if already:
            return
        extra = {"path": path}
        # Content can be large and sensitive; store redacted+blobbed, never in the error log.
        if payload.get("content"):
            extra["tool.output"] = payload.get("content")
        start_tool(
            lock,
            key=f"read:{generation}:{path}",
            name="Read",
            tool_input={"path": path},
            extra=extra,
        )
        return

    if event == "afterFileEdit":
        path = payload.get("file_path")
        edits = payload.get("edits") or []
        # Prefer an open edit_file span as parent.
        parent = lock.state["agent_span_id"]
        for rec in reversed(list((lock.state.get("open_tools") or {}).values())):
            if rec.get("path") == path and canonical_tool(rec.get("name") or "") == "edit_file":
                parent = rec["span_id"]
                break
        else:
            for rec in reversed(list((lock.state.get("open_tools") or {}).values())):
                if rec.get("path") == path:
                    parent = rec["span_id"]
                    break
        fs_id = new_id("s")
        attrs = {"path": path, "op": "edit", "cursor.tool": "afterFileEdit", "edits": edits}
        lock.emit(
            kind="fs_change",
            phase="start",
            span_id=fs_id,
            parent_id=parent,
            status="running",
            attrs=attrs,
        )
        lock.emit(
            kind="fs_change",
            phase="end",
            span_id=fs_id,
            parent_id=parent,
            status="ok",
            attrs=attrs,
        )
        return

    if event == "subagentStart":
        sid = payload.get("subagent_id") or new_id("s")
        span_id = f"s_{safe_conv_id(sid)}" if not str(sid).startswith("s_") else str(sid)
        # Keep a short unique span id.
        if len(span_id) > 64:
            span_id = new_id("s")
        lock.emit(
            kind="agent",
            phase="start",
            span_id=span_id,
            parent_id=lock.state["agent_span_id"],
            status="running",
            attrs={
                "task": payload.get("task") or "",
                "subagent_type": payload.get("subagent_type"),
                "subagent_model": payload.get("subagent_model"),
                "is_parallel_worker": payload.get("is_parallel_worker"),
                "tool_call_id": payload.get("tool_call_id"),
            },
        )
        open_tools = lock.state.setdefault("open_tools", {})
        open_tools[f"subagent:{payload.get('subagent_id') or span_id}"] = {
            "span_id": span_id,
            "parent_id": lock.state["agent_span_id"],
            "name": "Task",
            "ended": False,
            "attrs": {"task": payload.get("task") or ""},
            "kind": "agent",
        }
        return

    if event == "subagentStop":
        # Find the open subagent span; if missing, skip rather than inventing a start.
        open_tools = lock.state.get("open_tools") or {}
        rec = None
        for rec_key, candidate in reversed(list(open_tools.items())):
            if rec_key.startswith("subagent:") and not candidate.get("ended"):
                rec = candidate
                key = rec_key
                break
        status_map = {"completed": "ok", "error": "error", "aborted": "cancelled"}
        status = status_map.get(payload.get("status") or "", "ok")
        attrs = {
            "task": payload.get("task") or "",
            "subagent_type": payload.get("subagent_type"),
            "summary": payload.get("summary") or "",
            "duration_ms": payload.get("duration_ms") or payload.get("duration"),
            "message_count": payload.get("message_count"),
            "tool_call_count": payload.get("tool_call_count"),
            "modified_files": payload.get("modified_files"),
        }
        if rec:
            lock.emit(
                kind="agent",
                phase="end",
                span_id=rec["span_id"],
                parent_id=rec.get("parent_id") or lock.state["agent_span_id"],
                status=status,
                attrs=attrs,
            )
            rec["ended"] = True
            open_tools[key] = rec
            lock.state["open_tools"] = open_tools
        return

    if event == "preCompact":
        sid = new_id("s")
        attrs = {
            "trigger": payload.get("trigger"),
            "context_usage_percent": payload.get("context_usage_percent"),
            "context_tokens": payload.get("context_tokens"),
            "context_window_size": payload.get("context_window_size"),
            "message_count": payload.get("message_count"),
            "messages_to_compact": payload.get("messages_to_compact"),
            "is_first_compaction": payload.get("is_first_compaction"),
        }
        lock.emit(
            kind="policy",
            phase="start",
            span_id=sid,
            parent_id=lock.state["agent_span_id"],
            status="running",
            attrs=attrs,
        )
        lock.emit(
            kind="policy",
            phase="end",
            span_id=sid,
            parent_id=lock.state["agent_span_id"],
            status="ok",
            attrs=attrs,
        )
        return

    if event == "stop":
        status_map = {"completed": "ok", "error": "error", "aborted": "cancelled"}
        status = status_map.get(payload.get("status") or "", "ok")
        lock.end_llm(status, attrs={"cursor.stop_status": payload.get("status"), "loop_count": payload.get("loop_count")})
        # stop is per-turn, not the end of the conversation.
        return

    if event == "sessionEnd":
        status_map = {
            "completed": "ok",
            "error": "error",
            "aborted": "cancelled",
            "window_close": "cancelled",
            "user_close": "cancelled",
        }
        status = status_map.get(payload.get("reason") or "", "ok")
        lock.end_run(
            status,
            attrs={
                "reason": payload.get("reason"),
                "duration_ms": payload.get("duration_ms"),
                "final_status": payload.get("final_status"),
                "error_message": payload.get("error_message"),
            },
        )
        return


def main() -> int:
    resp: dict[str, Any] = {"permission": "allow", "continue": True}
    try:
        raw = sys.stdin.read()
        payload: dict[str, Any] = {}
        if raw and raw.strip():
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                raise ValueError("hook payload must be a JSON object")
        event = payload.get("hook_event_name")
        resp = hook_response(event)
        if payload:
            handle(payload)
    except Exception:
        log_error(traceback.format_exc())
    try:
        emit_response(resp)
    except Exception:
        log_error(traceback.format_exc())
        # Last-ditch allow so a stdout failure still exits 0 with something valid.
        try:
            sys.stdout.write('{"permission":"allow","continue":true}\n')
            sys.stdout.flush()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
