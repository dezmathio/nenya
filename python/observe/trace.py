from __future__ import annotations

import contextvars
import json
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from observe.blob import blob_ref
from observe.redact import collect_env_secrets, redact_value

_current_writer: contextvars.ContextVar["TraceWriter | None"] = contextvars.ContextVar(
    "observe_writer", default=None
)
_current_span: contextvars.ContextVar["Span | None"] = contextvars.ContextVar(
    "observe_span", default=None
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _new_id(prefix: str = "s") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class Span:
    def __init__(
        self,
        writer: "TraceWriter",
        span_id: str,
        kind: str,
        parent_id: str | None,
        agent: str | None,
        attrs: dict[str, Any] | None,
    ) -> None:
        self.writer = writer
        self.span_id = span_id
        self.kind = kind
        self.parent_id = parent_id
        self.agent = agent
        self._attrs = dict(attrs or {})
        self._token: contextvars.Token | None = None
        self._ended = False

    def set_attrs(self, **attrs: Any) -> None:
        self._attrs.update(attrs)
        self.writer.emit(
            kind=self.kind,
            phase="update",
            span_id=self.span_id,
            parent_id=self.parent_id,
            agent=self.agent,
            status="running",
            attrs=self._attrs,
        )

    def end(self, status: str = "ok", **attrs: Any) -> None:
        if self._ended:
            return
        self._ended = True
        if attrs:
            self._attrs.update(attrs)
        self.writer.emit(
            kind=self.kind,
            phase="end",
            span_id=self.span_id,
            parent_id=self.parent_id,
            agent=self.agent,
            status=status,
            attrs=self._attrs,
        )
        if self._token is not None:
            _current_span.reset(self._token)
            self._token = None

    def __enter__(self) -> "Span":
        self.writer.emit(
            kind=self.kind,
            phase="start",
            span_id=self.span_id,
            parent_id=self.parent_id,
            agent=self.agent,
            status="running",
            attrs=self._attrs,
        )
        self._token = _current_span.set(self)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._ended:
            if self._token is not None:
                _current_span.reset(self._token)
                self._token = None
            return
        if exc_type is not None:
            self.end(status="error", error_type=exc_type.__name__, error_message=str(exc))
        else:
            self.end(status="ok")


class TraceWriter:
    SCHEMA_VERSION = "0.1"

    def __init__(
        self,
        path: Path,
        trace_id: str | None = None,
        agent_name: str = "agent",
        redact: bool = True,
        simulated_time: bool | None = None,
    ) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.blobs_dir = self.path.parent / "blobs"
        self.trace_id = trace_id or _new_id("trace")
        self.agent_name = agent_name
        self.redact = redact
        import os

        self._simulated = (
            simulated_time
            if simulated_time is not None
            else os.environ.get("OBSERVE_SIMULATED_TIME", "1") == "1"
        )
        self._sim_origin = datetime.now(timezone.utc)
        self._sim_elapsed_ms = 0
        self._secrets = collect_env_secrets() if redact else frozenset()
        self._seq = 0
        self._lock = threading.Lock()
        self._file = open(self.path, "a", encoding="utf-8")
        self._run_span_id = _new_id("run")
        self._token: contextvars.Token | None = None

    def __enter__(self) -> "TraceWriter":
        self._token = _current_writer.set(self)
        self.emit(
            kind="run",
            phase="start",
            span_id=self._run_span_id,
            parent_id=None,
            agent=None,
            status="running",
            schema_version=self.SCHEMA_VERSION,
            attrs={"agent.default": self.agent_name},
        )
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        status = "error" if exc_type else "ok"
        self.emit(
            kind="run",
            phase="end",
            span_id=self._run_span_id,
            parent_id=None,
            agent=None,
            status=status,
            attrs={},
        )
        self._file.close()
        if self._token is not None:
            _current_writer.reset(self._token)

    @property
    def run_span_id(self) -> str:
        return self._run_span_id

    def advance_ms(self, ms: int) -> None:
        if ms > 0 and self._simulated:
            self._sim_elapsed_ms += ms

    def _timestamp_iso(self) -> str:
        if self._simulated:
            t = self._sim_origin + timedelta(milliseconds=self._sim_elapsed_ms)
            return t.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        return _now_iso()

    def parent_span_id(self) -> str | None:
        sp = _current_span.get()
        if sp:
            return sp.span_id
        return self._run_span_id

    def emit(
        self,
        *,
        kind: str,
        phase: str,
        span_id: str,
        parent_id: str | None,
        agent: str | None = None,
        status: str | None = None,
        attrs: dict[str, Any] | None = None,
        schema_version: str | None = None,
    ) -> None:
        event: dict[str, Any] = {
            "ts": self._timestamp_iso(),
            "seq": self._seq,
            "trace_id": self.trace_id,
            "span_id": span_id,
            "parent_id": parent_id,
            "kind": kind,
            "phase": phase,
        }
        if status is not None:
            event["status"] = status
        if agent is not None:
            event["agent"] = agent
        if schema_version is not None:
            event["schema_version"] = schema_version
        raw_attrs = dict(attrs or {})
        if self.redact:
            raw_attrs = redact_value(raw_attrs, self._secrets)
        event["attrs"] = self._maybe_blob_attrs(raw_attrs)
        with self._lock:
            line = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
            self._file.write(line + "\n")
            self._file.flush()
            self._seq += 1

    def _maybe_blob_attrs(self, attrs: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in attrs.items():
            if isinstance(v, str) and len(v.encode("utf-8")) > 4096:
                out[k] = blob_ref(v, self.blobs_dir)
            elif isinstance(v, dict) and "blob" not in v:
                out[k] = self._maybe_blob_attrs(v)
            else:
                out[k] = v
        return out

    @contextmanager
    def span(
        self,
        kind: str,
        *,
        span_id: str | None = None,
        parent_id: str | None = None,
        agent: str | None = None,
        **attrs: Any,
    ) -> Iterator[Span]:
        sid = span_id or _new_id("s")
        pid = parent_id if parent_id is not None else self.parent_span_id()
        sp = Span(self, sid, kind, pid, agent or self.agent_name, attrs)
        with sp:
            yield sp


def span(kind: str, **attrs: Any) -> Iterator[Span]:
    """Use inside an active TraceWriter context."""
    writer = _current_writer.get()
    if writer is None:
        raise RuntimeError("No active TraceWriter; use TraceWriter(...) as context manager first")
    with writer.span(kind, **attrs) as sp:
        yield sp
