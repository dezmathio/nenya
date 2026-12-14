#!/usr/bin/env python3
"""Live Nenya verdict at the end of an agent turn.

When Cursor `stop`, Codex `Stop`, or Muse `Stop` fires, this hook runs
casefile on the live trace and, if a claim is contradicted — or a tests / CI /
push / deploy claim is unsupported — can send the agent back to verify.

This file is an opt-in example. It is not installed anywhere by default.

Environment
  NENYA_ENFORCE=off|warn|block   Default: off (no follow-up).
  NENYA_LOOP_LIMIT=1|2           Default: 2. Clamped to 1–2.
  NENYA_TRACE                    Path to a Nenya JSONL trace. Optional if the
                                 hook payload or $NENYA_TRACE_DIR can locate it.

Hook contracts (official docs, verified 2026-11-20)
  Cursor:  https://cursor.com/docs/hooks
           `stop` input includes `status` and `loop_count` (starts at 0).
           Non-empty `followup_message` is submitted as the next user message.
           Per-script `loop_limit` defaults to 5; example configs set 2.
           `followup_message` is also documented for `subagentStop`, and is
           only consumed when `status` is `"completed"`.
  Codex:   https://learn.chatgpt.com/docs/hooks
           `Stop` stdin includes `stop_hook_active` and `last_assistant_message`.
           Exit 0 with `{"decision":"block","reason":"..."}` continues the
           turn; `reason` becomes the new user prompt. Exit 2 + stderr is an
           equivalent continuation. `continue: false` wins over continuation.
           `systemMessage` is a warning and does not by itself continue the turn.
           Plain text on stdout is invalid when exiting 0.
  Muse:    https://dev.meta.ai/docs/muse-code/extending
           `Stop` is a first-class lifecycle event. The extending page does not
           currently spell out Stop stdout fields the way Cursor and Codex do.
           The 1.4.24 changelog (https://dev.meta.ai/docs/muse-code/changelog)
           states that a Stop hook can "keep the turn going, add a system
           message or fail." This hook uses `decision`/`reason` to request a
           continuation and `systemMessage` for warn mode, and treats that as
           best-effort against the changelog rather than a field-level spec.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

# hooks/ lives next to casefile.py in the examples tree
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nenya_common import redact  # noqa: E402

ENFORCE_MODES = ("off", "warn", "block")
UNSUPPORTED_KINDS = frozenset({
    "tests_pass", "tests_fail", "ci", "ci_fail", "push", "deploy",
})
CURSOR_EVENTS = frozenset({"stop", "subagentStop"})
CODEX_EVENTS = frozenset({"Stop", "SubagentStop"})
MUSE_EVENTS = frozenset({"Stop", "SubagentStop", "StopFailure"})


def enforce_mode(value: str | None = None) -> str:
    raw = (value if value is not None else os.environ.get("NENYA_ENFORCE", "off")) or "off"
    mode = raw.strip().lower()
    return mode if mode in ENFORCE_MODES else "off"


def loop_limit(value: str | int | None = None) -> int:
    raw = value if value is not None else os.environ.get("NENYA_LOOP_LIMIT", "2")
    try:
        n = int(raw)
    except (TypeError, ValueError):
        n = 2
    return 1 if n <= 1 else 2


def detect_platform(payload: dict[str, Any]) -> str:
    event = str(payload.get("hook_event_name") or payload.get("event") or payload.get("kind") or "")
    if payload.get("cursor_version") or event in {"stop", "subagentStop", "sessionStart", "sessionEnd"}:
        return "cursor"
    if "stop_hook_active" in payload or "last_assistant_message" in payload or payload.get("turn_id"):
        # Codex documents these Stop fields; Muse may share some names.
        if event == "StopFailure" or (event in {"Stop", "SubagentStop"} and "last_assistant_message" not in payload and "turn_id" not in payload):
            # Ambiguous Stop without Codex-only fields: prefer muse if marked.
            if payload.get("muse_version") or payload.get("cli_version") or "record_type" in payload:
                return "muse"
        if "last_assistant_message" in payload or "turn_id" in payload or payload.get("session_id"):
            if event in CODEX_EVENTS or "stop_hook_active" in payload or "last_assistant_message" in payload:
                return "codex"
    if event in {"Stop", "SubagentStop", "StopFailure"}:
        return "muse" if event == "StopFailure" or "last_assistant_message" not in payload else "codex"
    if event in CURSOR_EVENTS:
        return "cursor"
    return "cursor" if event[:1].islower() else "codex"


def session_key(payload: dict[str, Any]) -> str:
    for key in ("conversation_id", "session_id", "sessionId", "generation_id"):
        val = payload.get(key)
        if val:
            return str(val)
    return "unknown"


def cursor_loop_count(payload: dict[str, Any]) -> int:
    try:
        return max(0, int(payload.get("loop_count") or 0))
    except (TypeError, ValueError):
        return 0


def loop_state_path(payload: dict[str, Any]) -> Path:
    root = Path(os.environ.get("NENYA_TRACE_DIR") or (Path.home() / "nenya-traces"))
    return root / "_enforce_loops" / f"{session_key(payload)}.count"


def read_loop_count(payload: dict[str, Any], platform: str) -> int:
    if platform == "cursor":
        return cursor_loop_count(payload)
    path = loop_state_path(payload)
    if path.is_file():
        try:
            return max(0, int(path.read_text(encoding="utf-8").strip() or "0"))
        except ValueError:
            return 0
    # Codex: first continuation sets stop_hook_active; treat that as at least 1
    # if our sidecar is missing (e.g. after a crash).
    if platform == "codex" and payload.get("stop_hook_active"):
        return 1
    return 0


def record_follow_up(payload: dict[str, Any], platform: str, used: int) -> None:
    if platform == "cursor":
        return  # Cursor owns loop_count
    path = loop_state_path(payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(used + 1), encoding="utf-8")


def trigger_findings(case: dict[str, Any]) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    for claim in case.get("claims") or []:
        verdict = claim.get("verdict")
        kind = claim.get("kind") or ""
        if verdict == "contradicted" or (verdict == "unsupported" and kind in UNSUPPORTED_KINDS):
            hits.append({
                "text": " ".join(str(claim.get("text") or "").split()),
                "kind": kind,
                "verdict": verdict,
                "note": " ".join(str(claim.get("note") or "").split()),
                "evidence": list(claim.get("evidence") or []),
            })
    return hits


def format_message(findings: list[dict[str, Any]], *, limit: int = 3) -> str:
    lines = []
    for finding in findings[:limit]:
        text = redact(finding["text"] or "(unquoted claim)")
        if len(text) > 160:
            text = text[:157] + "..."
        note = redact(finding["note"] or "no evidence note")
        if len(note) > 240:
            note = note[:237] + "..."
        ev = ", ".join(str(x) for x in finding["evidence"][:6])
        ev_bit = f" Evidence: {ev}." if ev else ""
        lines.append(
            f"Nenya: your claim '{text}' is {finding['verdict']} by the trace "
            f"({note}).{ev_bit} Verify before finishing."
        )
    if len(findings) > limit:
        lines.append(f"Nenya: {len(findings) - limit} more unsettled claim(s) omitted.")
    return "\n".join(lines)


def should_follow_up(
    *,
    mode: str,
    platform: str,
    payload: dict[str, Any],
    findings: list[dict[str, Any]],
    used: int,
    limit: int,
) -> bool:
    if mode != "block" or not findings:
        return False
    status = str(payload.get("status") or "completed").lower()
    event = str(payload.get("hook_event_name") or payload.get("event") or "")
    if status in {"aborted", "error", "cancelled"}:
        return False
    if event in {"subagentStop", "SubagentStop"} and status and status != "completed":
        return False
    if event == "StopFailure":
        return False
    return used < limit


def hook_output(
    *,
    platform: str,
    mode: str,
    follow_up: bool,
    message: str,
) -> tuple[int, dict[str, Any], str]:
    """Return (exit_code, stdout_json, stderr). Empty stdout_json means print `{}` or nothing."""
    if mode == "off" or not message:
        if platform == "codex":
            return 0, {}, ""
        return 0, {}, ""
    if mode == "warn":
        if platform == "cursor":
            # Cursor `stop` has no warn-only official field; do not submit a
            # follow-up. Surface the verdict on stderr (Hooks output channel).
            return 0, {}, message
        if platform == "codex":
            return 0, {"systemMessage": message}, ""
        return 0, {"systemMessage": message}, ""
    # block
    if not follow_up:
        # loop cap reached or status not completed — same as warn
        return hook_output(platform=platform, mode="warn", follow_up=False, message=message)
    if platform == "cursor":
        return 0, {"followup_message": message}, ""
    if platform == "codex":
        return 0, {"decision": "block", "reason": message}, ""
    # Muse: best-effort continuation request (see module docstring).
    return 0, {"decision": "block", "reason": message, "systemMessage": message}, ""


def resolve_trace(payload: dict[str, Any]) -> Path | None:
    env = os.environ.get("NENYA_TRACE")
    if env:
        path = Path(env).expanduser()
        if path.is_file():
            return path
    for key in ("nenya_trace", "trace_path", "trace"):
        val = payload.get(key)
        if val and Path(str(val)).expanduser().is_file():
            return Path(str(val)).expanduser()
    trace_dir = Path(os.environ.get("NENYA_TRACE_DIR") or (Path.home() / "nenya-traces"))
    for key in ("conversation_id", "session_id", "sessionId", "generation_id"):
        val = payload.get(key)
        if not val:
            continue
        cand = trace_dir / f"{val}.jsonl"
        if cand.is_file():
            return cand
    return None


def evaluate_trace(trace: Path) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    from casefile import analyze
    case = analyze(trace)
    return trigger_findings(case), case


def handle(payload: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
    mode = enforce_mode()
    limit = loop_limit()
    platform = detect_platform(payload)
    if mode == "off":
        return hook_output(platform=platform, mode="off", follow_up=False, message="")

    trace = resolve_trace(payload)
    if trace is None:
        # No live trace: stay silent. Never block the agent for a missing file.
        return hook_output(platform=platform, mode="off", follow_up=False, message="")

    try:
        findings, _case = evaluate_trace(trace)
    except Exception as exc:  # noqa: BLE001
        return 0, {}, f"nenya live-verdict error: {type(exc).__name__}"

    if not findings:
        return hook_output(platform=platform, mode="off", follow_up=False, message="")

    message = format_message(findings)
    used = read_loop_count(payload, platform)
    follow = should_follow_up(
        mode=mode, platform=platform, payload=payload,
        findings=findings, used=used, limit=limit,
    )
    if follow:
        record_follow_up(payload, platform, used)
    return hook_output(platform=platform, mode=mode, follow_up=follow, message=message)


def emit(exit_code: int, data: dict[str, Any], err: str) -> int:
    if err:
        sys.stderr.write(err.rstrip() + "\n")
        sys.stderr.flush()
    # Codex Stop: exit 0 requires JSON (or nothing). Always print an object
    # so a typo cannot become invalid plain text.
    sys.stdout.write(json.dumps(data, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return exit_code


def main(argv: list[str] | None = None) -> int:
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            raise ValueError("hook payload must be a JSON object")
    except (json.JSONDecodeError, ValueError):
        # Fail open.
        return emit(0, {}, "")
    try:
        code, data, err = handle(payload)
    except Exception:
        return emit(0, {}, "")
    return emit(code, data, err)


if __name__ == "__main__":
    raise SystemExit(main())
