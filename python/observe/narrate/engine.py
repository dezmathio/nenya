from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from observe.lint.engine import lint_trace, load_events, read_findings
from observe.narrate.scripted import scripted_notes
from observe.narrate.llm import llm_notes


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def notes_path(trace_path: Path) -> Path:
    return trace_path.with_suffix(trace_path.suffix + ".notes.jsonl")


def narrate_trace(
    events: list[dict],
    findings: list[dict],
    *,
    mode: str | None = None,
    valid_span_ids: set[str] | None = None,
) -> list[dict]:
    import os

    m = (mode or os.environ.get("OBSERVE_NARRATE", "scripted")).lower()
    span_ids = valid_span_ids or {e["span_id"] for e in events if e.get("span_id")}
    if m == "scripted":
        notes = scripted_notes(events, findings)
    elif m in ("openai", "anthropic", "llm"):
        notes = llm_notes(events, findings, provider=m if m != "llm" else None)
    else:
        raise ValueError(f"Unknown narrate mode: {m}")

    validated: list[dict] = []
    for i, note in enumerate(notes):
        cited = [s for s in note.get("span_ids", []) if s in span_ids]
        if not cited:
            continue
        validated.append(
            {
                "kind": "observer_note",
                "seq": i,
                "ts": note.get("ts") or _now(),
                "text": note["text"],
                "span_ids": cited,
                "severity": note.get("severity", "info"),
            }
        )
    return validated


def write_notes(trace_path: Path, notes: list[dict]) -> Path:
    out = notes_path(trace_path)
    out.write_text(
        "\n".join(json.dumps(n, ensure_ascii=False) for n in notes) + ("\n" if notes else ""),
        encoding="utf-8",
    )
    return out


def run_narrate(trace_path: Path, *, findings_path: Path | None = None, mode: str | None = None) -> list[dict]:
    events = load_events(trace_path)
    fp = findings_path or trace_path.with_suffix(trace_path.suffix + ".findings.jsonl")
    findings = read_findings(fp) if fp.is_file() else [f.to_event(i) for i, f in enumerate(lint_trace(events))]
    return narrate_trace(events, findings, mode=mode)
