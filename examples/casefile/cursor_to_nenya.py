#!/usr/bin/env python3
"""Convert a Cursor IDE agent-transcript JSONL file into Nenya observe-events v0.1.

Cursor agent transcripts (under ~/.cursor/projects/*/agent-transcripts/) are a
JSONL of {role, message: {content: [...]}} rows plus {type: turn_ended, status}
markers. They record tool *calls* (name + input) but typically no tool results,
tool IDs, token usage, or per-event timestamps.

Usage:
  python3 cursor_to_nenya.py IN.jsonl -o OUT.jsonl
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

INLINE_LIMIT = 4096
SECRET_RE = re.compile(
    r"(?i)(sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}}"
    r"|AKIA[A-Z0-9]{16}|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|redis://[^\s\"']+|postgres://[^\s\"']+|mysql://[^\s\"']+"
    r"|api[_-]?key\s*[:=]\s*\S+|bearer\s+[A-Za-z0-9._\-]+"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----)"
)
# Fix typo in regex above if I introduced a brace. I'll compile carefully below.

TS_RE = re.compile(
    r"<timestamp>\s*(.*?)\s*</timestamp>",
    re.IGNORECASE | re.DOTALL,
)
QUERY_RE = re.compile(
    r"<user_query>\s*(.*?)\s*</user_query>",
    re.IGNORECASE | re.DOTALL,
)

CANONICAL_TOOL = {
    "Read": "read_file",
    "Write": "edit_file",
    "StrReplace": "edit_file",
    "Shell": "shell",
}

EASTERN = timezone(timedelta(hours=-5))  # session dates are in winter 2026 (EST)


def _fix_secret_re() -> re.Pattern:
    return re.compile(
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


SECRET_RE = _fix_secret_re()


def redact(value: Any) -> Any:
    if isinstance(value, str):
        return SECRET_RE.sub("[REDACTED]", value)
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    return value


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def blobify(data: str, blobs_dir: Path) -> str | dict:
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


def parse_timestamp(text: str) -> datetime | None:
    m = TS_RE.search(text or "")
    if not m:
        return None
    raw = " ".join(m.group(1).split())
    # e.g. "Monday, Nov 16, 2026, 2:10 PM (UTC-5)"
    raw = re.sub(r"\s*\(UTC([+-]\d+)\)\s*$", "", raw).strip()
    raw = re.sub(r"^[A-Za-z]+,\s*", "", raw)  # drop weekday
    for fmt in ("%b %d, %Y, %I:%M %p", "%B %d, %Y, %I:%M %p"):
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=EASTERN)
        except ValueError:
            continue
    return None


def extract_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    bits: list[str] = []
    for item in content:
        if isinstance(item, str):
            bits.append(item)
        elif isinstance(item, dict) and item.get("type") == "text":
            bits.append(item.get("text") or "")
    return "\n".join(bits)


def user_query(text: str) -> str:
    m = QUERY_RE.search(text or "")
    if m:
        return m.group(1).strip()
    # Drop image-file bookkeeping preamble if present.
    cleaned = re.sub(
        r"\[Image\].*?(?:</image_files>|<user_query>)",
        "",
        text or "",
        flags=re.DOTALL | re.IGNORECASE,
    )
    return cleaned.strip() or (text or "").strip()


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Emitter:
    def __init__(self, out_path: Path):
        self.out_path = out_path
        self.blobs_dir = out_path.parent / "blobs"
        self.events: list[dict[str, Any]] = []
        self.seq = 0
        self.clock = datetime.now(timezone.utc)

    def set_clock(self, dt: datetime) -> None:
        self.clock = dt

    def tick(self, ms: int = 50) -> datetime:
        self.clock = self.clock + timedelta(milliseconds=ms)
        return self.clock

    def emit(
        self,
        *,
        kind: str,
        phase: str,
        span_id: str,
        parent_id: str | None,
        status: str | None = None,
        agent: str | None = "cursor",
        schema_version: str | None = None,
        attrs: dict[str, Any] | None = None,
        ts: datetime | None = None,
    ) -> None:
        ev: dict[str, Any] = {
            "ts": iso(ts or self.clock),
            "seq": self.seq,
            "trace_id": self.trace_id,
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
        raw = redact(attrs or {})
        ev["attrs"] = maybe_blob_attrs(raw, self.blobs_dir)
        self.events.append(ev)
        self.seq += 1

    def start_end(
        self,
        *,
        kind: str,
        span_id: str,
        parent_id: str | None,
        status: str = "ok",
        attrs: dict[str, Any] | None = None,
        end_attrs: dict[str, Any] | None = None,
        gap_ms: int = 40,
    ) -> None:
        attrs = attrs or {}
        self.emit(
            kind=kind,
            phase="start",
            span_id=span_id,
            parent_id=parent_id,
            status="running",
            attrs=attrs,
        )
        self.tick(gap_ms)
        self.emit(
            kind=kind,
            phase="end",
            span_id=span_id,
            parent_id=parent_id,
            status=status,
            attrs=end_attrs if end_attrs is not None else attrs,
        )

    def write(self) -> None:
        self.out_path.parent.mkdir(parents=True, exist_ok=True)
        with self.out_path.open("w", encoding="utf-8") as f:
            for ev in self.events:
                f.write(json.dumps(ev, ensure_ascii=False, separators=(",", ":")) + "\n")


def load_rows(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as f:
        for line_no, line in enumerate(f, start=1):
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            if not isinstance(obj, dict):
                raise SystemExit(f"{path}:{line_no}: expected JSON object")
            rows.append(obj)
    return rows


def tool_attrs(name: str, inp: dict[str, Any]) -> dict[str, Any]:
    canonical = CANONICAL_TOOL.get(name, name)
    attrs: dict[str, Any] = {
        "gen_ai.tool.name": canonical,
        "cursor.tool": name,
        "tool.input": json.dumps(inp, ensure_ascii=False),
        "cursor.result_missing": True,
    }
    if inp.get("path"):
        attrs["path"] = inp["path"]
    if inp.get("command"):
        attrs["command"] = inp["command"]
    if inp.get("description"):
        attrs["cursor.description"] = inp["description"]
    if inp.get("working_directory"):
        attrs["cwd"] = inp["working_directory"]
    call_id = inp.get("id") or inp.get("tool_call_id")
    if call_id:
        attrs["gen_ai.tool.call.id"] = str(call_id)
    return attrs


def convert(
    in_path: Path,
    out_path: Path,
    *,
    source_id: str | None = None,
    project: str | None = None,
    source_path: str | None = None,
    ended_at: str | None = None,
) -> dict[str, int]:
    rows = load_rows(in_path)
    em = Emitter(out_path)

    # Infer start time from first user timestamp, else file mtime.
    start: datetime | None = None
    last_parsed: datetime | None = None
    for row in rows:
        if row.get("role") == "user":
            parsed = parse_timestamp(extract_text((row.get("message") or {}).get("content")))
            if parsed:
                last_parsed = parsed
                if start is None:
                    start = parsed
    if start is None:
        start = datetime.fromtimestamp(in_path.stat().st_mtime, tz=timezone.utc)
    if ended_at:
        end = datetime.fromisoformat(ended_at)
        if end.tzinfo is None:
            end = end.replace(tzinfo=EASTERN)
    else:
        end = datetime.fromtimestamp(in_path.stat().st_mtime, tz=timezone.utc)
        # Copied files often get a fresh mtime; don't stretch the trace across days.
        if last_parsed and (end - last_parsed) > timedelta(hours=12):
            end = last_parsed + timedelta(minutes=1)
    if end < start:
        end = start + timedelta(minutes=2)

    em.trace_id = f"trace_{source_id or in_path.stem.replace('-', '')[:16]}"
    run_id = f"run_{uuid.uuid4().hex[:12]}"
    agent_id = new_id("s")
    em.set_clock(start)

    first_query = ""
    for row in rows:
        if row.get("role") == "user":
            first_query = user_query(extract_text((row.get("message") or {}).get("content")))
            break

    inferred = "cursor-session"
    source_for_infer = Path(source_path) if source_path else in_path
    parts = list(source_for_infer.as_posix().split("/"))
    if "projects" in parts:
        i = parts.index("projects")
        if i + 1 < len(parts):
            inferred = parts[i + 1]
    project = project or inferred

    em.emit(
        kind="run",
        phase="start",
        span_id=run_id,
        parent_id=None,
        status="running",
        agent=None,
        schema_version="0.1",
        attrs={
            "agent.default": "cursor",
            "task": first_query[:200] or project,
            "cursor.project": project,
            "cursor.source": source_path or str(in_path),
            "cursor.source_kind": "agent-transcript-jsonl",
        },
    )
    em.tick(20)
    em.emit(
        kind="agent",
        phase="start",
        span_id=agent_id,
        parent_id=run_id,
        status="running",
        attrs={"task": first_query[:200] or project, "cursor.project": project},
    )

    counts = {
        "rows": len(rows),
        "user_messages": 0,
        "assistant_messages": 0,
        "tool_calls": 0,
        "shell": 0,
        "fs_changes": 0,
        "llm_calls": 0,
        "thinking": 0,
        "secrets_redacted": 0,
        "turns": 0,
    }

    # Group into turns: user ... turn_ended
    turns: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for row in rows:
        current.append(row)
        if row.get("type") == "turn_ended":
            turns.append(current)
            current = []
    if current:
        turns.append(current)
    counts["turns"] = len(turns)

    turn_span = 0
    n_turns = max(len(turns), 1)
    window = max((end - start) / n_turns, timedelta(milliseconds=200))

    for t_i, turn in enumerate(turns):
        turn_start = start + window * t_i
        # Prefer a timestamp inside this turn's user message.
        for row in turn:
            if row.get("role") == "user":
                parsed = parse_timestamp(extract_text((row.get("message") or {}).get("content")))
                if parsed:
                    turn_start = parsed
                    break
        em.set_clock(turn_start)

        turn_status = "ok"
        for row in turn:
            if row.get("type") == "turn_ended":
                st = row.get("status")
                if st in ("error", "failed", "cancelled"):
                    turn_status = "error" if st == "failed" else st
                elif st == "success":
                    turn_status = "ok"

        llm_id = new_id("s")
        user_texts: list[str] = []
        assistant_texts: list[str] = []
        # Peek texts first so the llm_call can carry the prompt.
        for row in turn:
            if row.get("role") == "user":
                user_texts.append(user_query(extract_text((row.get("message") or {}).get("content"))))
            elif row.get("role") == "assistant":
                txt = extract_text((row.get("message") or {}).get("content")).strip()
                if txt:
                    assistant_texts.append(txt)

        llm_attrs: dict[str, Any] = {
            "step": t_i,
            "gen_ai.system": "cursor",
            "cursor.turn_index": t_i,
        }
        if user_texts:
            llm_attrs["user.message"] = "\n\n".join(user_texts)
        if assistant_texts:
            llm_attrs["assistant.message"] = "\n\n".join(assistant_texts)

        em.emit(
            kind="llm_call",
            phase="start",
            span_id=llm_id,
            parent_id=agent_id,
            status="running",
            attrs={"step": t_i, "gen_ai.system": "cursor"},
        )
        counts["llm_calls"] += 1
        em.tick(30)

        for row in turn:
            role = row.get("role")
            typ = row.get("type")
            if typ == "turn_ended":
                continue
            content = (row.get("message") or {}).get("content")
            if role == "user":
                counts["user_messages"] += 1
                continue
            if role != "assistant":
                continue
            counts["assistant_messages"] += 1
            items = content if isinstance(content, list) else []
            text = extract_text(content).strip()
            if text:
                think_id = new_id("s")
                em.start_end(
                    kind="thinking",
                    span_id=think_id,
                    parent_id=llm_id,
                    attrs={"text": text, "cursor.role": "assistant"},
                    gap_ms=20,
                )
                counts["thinking"] += 1
                em.tick(20)
            for item in items:
                if not isinstance(item, dict) or item.get("type") != "tool_use":
                    continue
                name = item.get("name") or "tool"
                inp = item.get("input") if isinstance(item.get("input"), dict) else {}
                inp = redact(inp)
                attrs = tool_attrs(name, inp)
                tool_span = new_id("s")
                em.start_end(
                    kind="tool_call",
                    span_id=tool_span,
                    parent_id=agent_id,
                    status=turn_status,
                    attrs=attrs,
                    gap_ms=30,
                )
                counts["tool_calls"] += 1
                if attrs.get("gen_ai.tool.name") == "shell":
                    counts["shell"] += 1
                if attrs.get("gen_ai.tool.name") == "edit_file" and attrs.get("path"):
                    fs_id = new_id("s")
                    op = "write" if name == "Write" else "edit"
                    em.start_end(
                        kind="fs_change",
                        span_id=fs_id,
                        parent_id=tool_span,
                        attrs={"path": attrs["path"], "op": op, "cursor.tool": name},
                        gap_ms=10,
                    )
                    counts["fs_changes"] += 1
                em.tick(20)

        em.emit(
            kind="llm_call",
            phase="end",
            span_id=llm_id,
            parent_id=agent_id,
            status=turn_status,
            attrs=llm_attrs,
        )
        em.tick(40)

    em.set_clock(max(em.clock, end))
    em.emit(
        kind="agent",
        phase="end",
        span_id=agent_id,
        parent_id=run_id,
        status="ok",
        attrs={"task": first_query[:200] or project},
    )
    em.tick(10)
    em.emit(
        kind="run",
        phase="end",
        span_id=run_id,
        parent_id=None,
        status="ok",
        agent=None,
        attrs={},
    )
    em.write()
    counts["events"] = len(em.events)
    return counts


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("input", help="Cursor agent-transcript JSONL")
    p.add_argument("-o", "--output", required=True, help="Nenya trace JSONL to write")
    p.add_argument("--source-id", default=None, help="Optional id used in trace_id")
    p.add_argument("--project", default=None, help="Cursor project name, e.g. my-project")
    p.add_argument("--source-path", default=None, help="Original path recorded in run attrs")
    p.add_argument("--ended-at", default=None, help="ISO-8601 end time if the input file's mtime is not the session time")
    args = p.parse_args(argv)
    in_path = Path(args.input)
    out_path = Path(args.output)
    if not in_path.is_file():
        print(f"not found: {in_path}", file=sys.stderr)
        return 1
    counts = convert(
        in_path,
        out_path,
        source_id=args.source_id,
        project=args.project,
        source_path=args.source_path,
        ended_at=args.ended_at,
    )
    print(f"wrote {out_path}")
    print("counts:", json.dumps(counts, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
