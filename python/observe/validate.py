from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
from jsonschema import Draft202012Validator

from observe.blob import resolve_blob

SCHEMA_PATH = Path(__file__).resolve().parents[2] / "schema" / "observe-events-v0.1.json"

KINDS = frozenset(
    {
        "run",
        "agent",
        "llm_call",
        "thinking",
        "tool_call",
        "fs_change",
        "net",
        "error",
        "observer_note",
        "finding",
        "policy",
    }
)
PHASES = frozenset({"start", "update", "end"})
STATUSES = frozenset({"ok", "error", "blocked", "running", "cancelled"})


def load_schema() -> dict[str, Any]:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def _load_events(path: Path) -> list[tuple[int, dict[str, Any]]]:
    events: list[tuple[int, dict[str, Any]]] = []
    with path.open(encoding="utf-8") as f:
        for line_no, line in enumerate(f, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as e:
                raise ValueError(f"line {line_no}: invalid JSON: {e}") from e
            if not isinstance(obj, dict):
                raise ValueError(f"line {line_no}: event must be a JSON object")
            events.append((line_no, obj))
    return events


def validate_file(path: Path) -> list[str]:
    """Return list of error messages; empty if valid."""
    errors: list[str] = []
    path = Path(path)
    if not path.is_file():
        return [f"file not found: {path}"]

    try:
        schema = load_schema()
        validator = Draft202012Validator(schema)
    except Exception as e:
        return [f"schema load failed: {e}"]

    try:
        raw_events = _load_events(path)
    except ValueError as e:
        return [str(e)]

    base = path.parent
    seen_seq: set[int] = set()
    run_start_seen = False

    for line_no, ev in raw_events:
        prefix = f"line {line_no}"

        for err in validator.iter_errors(ev):
            errors.append(f"{prefix}: {err.message}")

        kind = ev.get("kind")
        phase = ev.get("phase")
        if kind not in KINDS:
            errors.append(f"{prefix}: unknown kind {kind!r}")
        if phase not in PHASES:
            errors.append(f"{prefix}: unknown phase {phase!r}")
        st = ev.get("status")
        if st is not None and st not in STATUSES:
            errors.append(f"{prefix}: unknown status {st!r}")

        seq = ev.get("seq")
        if not isinstance(seq, int):
            errors.append(f"{prefix}: seq must be integer")
        elif seq in seen_seq:
            errors.append(f"{prefix}: duplicate seq {seq}")
        else:
            seen_seq.add(seq)

        if kind == "run" and phase == "start":
            if ev.get("schema_version") != "0.1":
                errors.append(f"{prefix}: run start must set schema_version 0.1")
            run_start_seen = True

        attrs = ev.get("attrs")
        if attrs is not None and not isinstance(attrs, dict):
            errors.append(f"{prefix}: attrs must be object")

        if isinstance(attrs, dict):
            for k, v in attrs.items():
                if isinstance(v, dict) and "blob" in v:
                    if resolve_blob(v, base) is None:
                        errors.append(f"{prefix}: missing blob for attrs.{k}")

    if raw_events and not run_start_seen:
        errors.append("trace missing run/start with schema_version")

    expected = set(range(len(seen_seq)))
    if seen_seq != expected:
        errors.append(f"seq must be contiguous 0..{len(seen_seq)-1}, got gaps or wrong order")

    return errors
