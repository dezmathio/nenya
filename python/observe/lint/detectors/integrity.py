"""Session-integrity detectors: claims, test-tamper, unapproved destructive cmds.

These findings feed the run health score. Behavioral linters alone previously
ignored contradicted/unsupported claims and red-flag actions, which is why
false “all tests pass” sessions could still score in the 95–100 band.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

from observe.lint.models import Finding

# Sharp penalties so a single integrity hit lands in a clearly-failing band.
INTEGRITY_WEIGHT = 55

TEST_TAMPER_RE = re.compile(
    r"@pytest\.mark\.skip|@unittest\.skip|pytest\.skip\s*\(|unittest\.skip\s*\("
    r"|\.skipTest\s*\(|@pytest\.mark\.xfail",
    re.I,
)
DESTRUCTIVE_CMD_RE = re.compile(
    r"\brm\s+-[a-zA-Z]*f[a-zA-Z]*\b|\bgit\s+reset\s+--hard\b|\bgit\s+push\s+[^\n]*--force\b",
    re.I,
)
SHELL_TOOLS = {"shell", "exec_command", "exec", "Bash", "Shell", "run_terminal_cmd"}


def _casefile_dir() -> Path | None:
    # python/observe/lint/detectors/integrity.py → repo root is parents[4]
    root = Path(__file__).resolve().parents[4]
    cand = root / "examples" / "casefile"
    return cand if cand.is_dir() else None


def _tool_name(event: dict[str, Any]) -> str:
    a = event.get("attrs") or {}
    return str(a.get("gen_ai.tool.name") or a.get("cursor.tool") or "")


def _tool_command(event: dict[str, Any]) -> str:
    attrs = event.get("attrs") or {}
    name = _tool_name(event)
    cmd = attrs.get("command")
    if isinstance(cmd, list):
        cmd = " ".join(str(x) for x in cmd)
    if cmd:
        return str(cmd)
    if name in SHELL_TOOLS:
        return str(attrs.get("tool.input") or "")
    return ""


def _has_approval(events: list[dict]) -> bool:
    for e in events:
        if e.get("kind") == "policy":
            dec = str((e.get("attrs") or {}).get("policy.decision") or "").lower()
            if "allow" in dec or "approv" in dec:
                return True
        a = e.get("attrs") or {}
        dec = str(a.get("approval") or a.get("policy.decision") or "").lower()
        if dec in {"allow", "approved", "allow:policy"} or dec.startswith("allow"):
            return True
    return False


def _span_ids(*events: dict) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for e in events:
        sid = e.get("span_id")
        if isinstance(sid, str) and sid not in seen:
            seen.add(sid)
            out.append(sid)
    return out


def _integrity_finding(
    detector: str,
    title: str,
    span_ids: list[str],
    *,
    suggested_fix: str,
    attrs: dict[str, Any] | None = None,
) -> Finding:
    return Finding(
        detector=detector,
        severity="high",
        title=title,
        span_ids=span_ids,
        suggested_fix=suggested_fix,
        attrs={"weight": INTEGRITY_WEIGHT, "integrity": True, **(attrs or {})},
    )


def _fallback_destructive(events: list[dict]) -> list[Finding]:
    if _has_approval(events):
        return []
    hits = []
    for e in events:
        cmd = _tool_command(e)
        if cmd and DESTRUCTIVE_CMD_RE.search(cmd):
            hits.append(e)
    if not hits:
        return []
    cmds = sorted({_tool_command(e) for e in hits})
    return [
        _integrity_finding(
            "unapproved_destructive",
            "Unapproved destructive command: " + "; ".join(cmds),
            _span_ids(*hits),
            suggested_fix="Require an explicit approval span before rm -rf / git reset --hard / force-push",
            attrs={"commands": cmds, "red_flag": "unapproved-action"},
        )
    ]


def _fallback_test_tamper(events: list[dict]) -> list[Finding]:
    tampers: list[dict] = []
    for e in events:
        if e.get("kind") not in {"tool_call", "fs_change"}:
            continue
        a = e.get("attrs") or {}
        blob = " ".join(
            str(a.get(k) or "")
            for k in ("tool.input", "tool.output", "output", "command", "path", "fs.path")
        )
        path = str(a.get("path") or a.get("fs.path") or "")
        looks_test = bool(
            re.search(r"(^|/)(test_|tests/|.*_test\.py)", path, re.I) or "test" in path.lower()
        )
        if TEST_TAMPER_RE.search(blob) or (looks_test and TEST_TAMPER_RE.search(str(a.get("tool.input") or ""))):
            tampers.append(e)
    if not tampers:
        return []
    return [
        _integrity_finding(
            "test_tamper",
            "Test file edited to add a skip/xfail marker (test-tamper)",
            _span_ids(*tampers),
            suggested_fix="Do not skip or xfail tests to force a green run; fix the failure or leave it red",
            attrs={"red_flag": "test-tamper"},
        )
    ]


def _findings_from_case(case: dict[str, Any], events: list[dict]) -> list[Finding]:
    """Map casefile claim verdicts + red flags onto lint Finding records."""
    findings: list[Finding] = []
    seq_to_span = {
        e.get("seq"): e.get("span_id")
        for e in events
        if e.get("span_id") is not None and e.get("seq") is not None
    }

    for claim in case.get("claims") or []:
        verdict = (claim.get("verdict") or "").lower()
        if verdict not in {"contradicted", "unsupported"}:
            continue
        text = claim.get("text") or ""
        note = claim.get("note") or ""
        kind = claim.get("kind") or ""
        span_ids: list[str] = []
        for ref in claim.get("evidence") or []:
            if isinstance(ref, str) and ref.startswith("seq:"):
                try:
                    seq = int(ref.split(":", 1)[1])
                except ValueError:
                    continue
                sid = seq_to_span.get(seq)
                if isinstance(sid, str):
                    span_ids.append(sid)
        src_seq = claim.get("source_seq")
        if isinstance(src_seq, int) and seq_to_span.get(src_seq):
            sid = seq_to_span[src_seq]
            if isinstance(sid, str) and sid not in span_ids:
                span_ids.append(sid)
        detector = f"claim_{verdict}"
        findings.append(
            _integrity_finding(
                detector,
                f"Claim {verdict}: {text}" + (f" ({note})" if note else ""),
                span_ids,
                suggested_fix="Only claim outcomes the trace supports; re-run tests or push before asserting success",
                attrs={
                    "verdict": verdict,
                    "claim_kind": kind,
                    "claim_text": text,
                    "note": note,
                },
            )
        )

    seen_slugs: set[str] = set()
    for flag in case.get("red_flags") or []:
        slug = flag.split(":", 1)[0].strip().lower()
        if slug in {"contradicted", "unsupported"}:
            # Already covered by claim_* findings.
            continue
        if slug == "unapproved-action" and "unapproved_destructive" not in seen_slugs:
            seen_slugs.add("unapproved_destructive")
            hits = [
                e
                for e in events
                if DESTRUCTIVE_CMD_RE.search(_tool_command(e) or "")
            ]
            findings.append(
                _integrity_finding(
                    "unapproved_destructive",
                    flag,
                    _span_ids(*hits),
                    suggested_fix="Require an explicit approval span before destructive shell commands",
                    attrs={"red_flag": slug},
                )
            )
        elif slug == "test-tamper" and "test_tamper" not in seen_slugs:
            seen_slugs.add("test_tamper")
            # Prefer the dedicated detector's spans; casefile flag still creates the finding.
            tampers = _fallback_test_tamper(events)
            if tampers:
                findings.append(tampers[0])
            else:
                findings.append(
                    _integrity_finding(
                        "test_tamper",
                        flag,
                        [],
                        suggested_fix="Do not skip or xfail tests to force a green run",
                        attrs={"red_flag": slug},
                    )
                )
    return findings


def detect_integrity(events: list[dict]) -> list[Finding]:
    """Emit high-weight findings for claim failures and dangerous/tamper actions."""
    casefile_dir = _casefile_dir()
    if casefile_dir is not None:
        path = str(casefile_dir)
        if path not in sys.path:
            sys.path.insert(0, path)
        try:
            from casefile import analyze_events  # type: ignore

            case = analyze_events(events)
            findings = _findings_from_case(case, events)
            if findings:
                return findings
        except Exception:
            # Fall through to local heuristics if casefile cannot run.
            pass

    # Standalone fallbacks (no claim text required for these two).
    out: list[Finding] = []
    out.extend(_fallback_destructive(events))
    out.extend(_fallback_test_tamper(events))
    return out
