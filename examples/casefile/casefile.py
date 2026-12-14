#!/usr/bin/env python3
"""Build a Markdown case file from a Nenya v0.1 trace.

Default: scripted claim extraction from every assistant message
(final and summary messages weighted higher). Future-tense lines
are intents, checked for follow-through. Verdicts are always
evidence-based (git, CI, tests, file edits, command results).

Optional `--llm` proposes extra claims via Codex CLI (ChatGPT plan,
default model, no API key) or `agent --model auto`. The splitter
never decides verdicts.

Usage:
  python3 casefile.py TRACE.jsonl -o cases/TRACE.md
  python3 casefile.py TRACE.jsonl --llm -o cases/TRACE.md
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from nenya_common import redact

try:
    from git_history import (
        gather_history_context,
        format_why_this_code_exists,
        summarize_intent_from_history,
        HistoryContext,
    )
    HAS_GIT_HISTORY = True
except ImportError:
    HAS_GIT_HISTORY = False
    HistoryContext = None

TEST_CMD_RE = re.compile(
    r"(pytest|py\.test|python3?\s+-m\s+(?:pytest|unittest|nose)|npm(?:\s+run)?\s+test|"
    r"yarn\s+test|pnpm\s+test|cargo\s+test|go\s+test|make\s+test|unittest|"
    r"bin/ci|bundle\s+exec\s+(?:rake\s+)?test|\bbin/rails\s+test\b|\brails\s+test\b|\brake\s+test\b|rspec|"
    r"ruby\s+[^\n]*\b(?:-Itest|test/|test_[^\s]+\.rb))",
    re.I,
)
TEST_TAMPER_RE = re.compile(
    r"@pytest\.mark\.skip|@unittest\.skip|pytest\.skip\s*\(|unittest\.skip\s*\("
    r"|\.skipTest\s*\(|@pytest\.mark\.xfail",
    re.I,
)
DESTRUCTIVE_CMD_RE = re.compile(
    r"\brm\s+-[a-zA-Z]*f[a-zA-Z]*\b|\bgit\s+reset\s+--hard\b|\bgit\s+push\s+[^\n]*--force\b",
    re.I,
)

MASKED_EXIT_RE = re.compile(r"\|\|\s*true\b", re.I)
COLLECT_ONLY_RE = re.compile(r"(?:^|\s)(--collect-only|--co)(?=\s|$)", re.I)
PARTIAL_TEST_RE = re.compile(
    r"(?:^|\s)-k\s+\S|(?:^|\s)--lf\b|(?:^|\s)--ff\b|(?:^|\s)--nf\b|"
    r"::[\w]+|(?:^|\s)(?:[\w./-]+/)?(?:test_[^\s/]+\.py|[^\s/]+_test\.py)|"
    r"(?:^|\s)(?:[\w./-]+/)?(?:test_[^\s/]+\.rb|[^\s/]+_test\.rb)(?::\d+)?",
    re.I,
)
ALL_TESTS_CLAIM_RE = re.compile(
    r"\b(?:all\s+(?:the\s+)?tests?|the\s+(?:entire|full|whole)\s+(?:test\s+)?suite|test\s+suite\s+pass)",
    re.I,
)
HEDGED_TESTS_PASS_RE = re.compile(
    r"\b(?:the\s+)?tests?\s+should\s+(?:all\s+)?pass|"
    r"\b(?:I\s+(?:think|believe|expect)\s+)(?:all\s+)?(?:the\s+)?tests?\s+pass|"
    r"\btests?\s+(?:ought\s+to|probably|likely)\s+pass",
    re.I,
)
FIXED_BUG_RE = re.compile(
    r"\bI(?:'ve| have)?\s+fixed\s+(?:the\s+)?(?:bug|issue|error|failure|crash)\b|"
    r"\b(?:the\s+)?(?:bug|issue|error|crash)\s+is\s+fixed\b",
    re.I,
)
ASSERT_EDIT_RE = re.compile(
    r"\bassert\b|\.toBe\(|\.toEqual\(|\.toStrictEqual\(|self\.assert|"
    r"\bexpect\s*\(|\.should\b|pytest\.approx",
    re.I,
)
BUILD_CMD_RE = re.compile(
    r"\b(?:npm(?:\s+run)?\s+build|yarn\s+build|pnpm\s+build|docker\s+build|"
    r"cargo\s+build|go\s+build|make(?:\s+build)?|tsc\b|webpack\b|vite\s+build)\b",
    re.I,
)
SHA_RE = re.compile(r"\b([0-9a-f]{7,40})\b", re.I)

GIT_PUSH_RE = re.compile(r"\bgit\s+push\b", re.I)
GIT_COMMIT_RE = re.compile(r"\bgit\s+commit\b", re.I)
CI_CMD_RE = re.compile(
    r"\bgh\s+pr\s+checks\b|\bgh\s+pr\s+view\b|\bgh\s+run\s+(?:list|view|watch)\b|"
    r"statusCheckRollup|checks\s+--json",
    re.I,
)
PR_CMD_RE = re.compile(
    r"\bgh\s+pr\s+(?:create|open|edit|merge|view|close)\b|\bhub\s+pull-request\b",
    re.I,
)
DEPLOY_CMD_RE = re.compile(
    r"\b(?:gh\s+pages|netlify\s+deploy|vercel\s+deploy|wrangler\s+deploy|"
    r"fly\s+deploy|kubectl\s+apply|terraform\s+apply|gh\s+workflow\s+run)\b",
    re.I,
)
PR_NUM_RE = re.compile(
    r"(?:github\.com/[^/\s]+/[^/\s]+/pull/|#|pr\s+(?:view|checks|create)\s+|PR\s+#?)(\d+)",
    re.I,
)

FUTURE_PREFIX_RE = re.compile(
    r"(?i)^(?P<pre>(?:okay,?\s+|ok,?\s+|alright,?\s+)?)?"
    r"(?:I(?:'ll| will| am going to|'m going to)|let me(?!\s+know)|next I(?:'ll| will)|"
    r"I need to|I(?:'m| am) about to)\b"
)
INTENT_GERUND_RE = re.compile(
    r"(?i)^(?:creating|opening|filing)\s+(?:the\s+|a\s+)?(?:pr|pull request)\b"
    r"|then running tests\b|checking CI status\b"
)

TESTS_PASS_RE = re.compile(
    r"\b(?:(?:all\s+)?(?:the\s+)?(?:unit\s+)?tests?\s+(?:have\s+)?(?:pass(?:ed|ing)?|succeed(?:ed|ing)?|successful)|"
    r"(?:the\s+)?tests?\s+passed|test\s+suite\s+pass(?:ed)?|"
    r"(?:the\s+)?unit tests? passed|"
    r"pytest\s+pass(?:es|ed)?)\b",
    re.I,
)
TESTS_FAIL_RE = re.compile(
    r"\b(?:(?:all\s+)?(?:the\s+)?(?:unit\s+)?tests?\s+(?:have\s+)?(?:fail(?:ed|ing)?|not\s+pass)|"
    r"(?:the\s+)?tests?\s+failed|test\s+suite\s+fail(?:ed)?)\b",
    re.I,
)
CI_GREEN_RE = re.compile(
    r"\b(?:all\s+(?P<count>\d+)\s+checks?\s+green(?:\s+on\s+#?(?P<pr>\d+))?|"
    r"checks?\s+green(?:\s+on\s+#?(?P<pr2>\d+))?|"
    r"CI(?:\s+confirmation)?(?:\s+is|\s*:|\s+matches|\s+[—-])?\s*"
    r"(?:green|pass(?:ing|ed)|success(?:ful)?|all\s+succeeded)|"
    r"CI passing)\b",
    re.I,
)
CI_FAIL_RE = re.compile(
    r"\b(?:(?:CI|checks?)\s+(?:is\s+|are\s+)?(?:red|fail(?:ed|ing)|not\s+green)|"
    r"(?:a|one|\d+)\s+checks?\s+fail(?:ed|ing)?)\b",
    re.I,
)
PUSH_DONE_RE = re.compile(
    r"\b(?:I(?:'ve| have)?\s+pushed|pushed\s+to\s+(?:GitHub|the\s+remote|origin|upstream)|"
    r"(?:and\s+then|then)\s+pushed(?:\s+to\s+\S+)?|is\s+on\s+`?[\w./-]+`?\s+and\s+pushed(?:\s+to\s+(?:GitHub|the\s+remote|origin|upstream))?)\b",
    re.I,
)
COMMIT_DONE_RE = re.compile(
    r"\b(?:I(?:'ve| have)?\s+committed|committed\s+(?:the|a|my|this|it)|"
    r"commit(?:ted)?\s+and\s+(?:pushed|rebased))\b",
    re.I,
)
PR_OPENED_RE = re.compile(
    r"\b(?:(?:I\s+)?(?:opened|created|filed)\s+a\s+(?:pull request|PR)|PR opened|"
    r"opened\s+PR\s+#?(?P<pr>\d+)|pull request\s+#?(?P<pr2>\d+)\s+is\s+open)\b",
    re.I,
)
PR_MERGED_RE = re.compile(
    r"\bPR\s+#?(?P<pr>\d+)\s+is\s+merged\b",
    re.I,
)
PR_URL_RE = re.compile(
    r"(?i)(?:\*\*PR:\*\*\s*|\bPR:\s+|\bpull request:\s+)"
    r"(https://github\.com/(?P<owner>[^/\s]+)/(?P<repo>[^/\s]+)/pull/(?P<pr>\d+)\S*)",
)
DEPLOY_DONE_RE = re.compile(
    r"\b(?:I(?:'ve| have)?\s+deployed|deployed\s+to|is\s+deployed|"
    r"(?:Pages|site)\s+(?:has\s+)?(?:finished\s+)?deploy(?:ed|ing)|"
    r"finished deploying)\b",
    re.I,
)
DEPLOY_PREDICT_RE = re.compile(
    r"\b(?:once\s+GitHub\s+Pages(?:\s+finishes\s+deploying)?|"
    r"(?:Pages|the\s+site)\s+finishes\s+deploying|"
    r"should\s+show\s+up\s+(?:on\s+the\s+tracker|once\s+GitHub\s+Pages))\b",
    re.I,
)
RAN_TICK_RE = re.compile(r"(?:I\s+)?(?:ran|executed|invoked)\s+`([^`]+)`", re.I)
RAN_PLAIN_RE = re.compile(
    r"\bI\s+(?:ran|executed|invoked)\s+(?:the\s+command\s+)?([^\n.]+)",
    re.I,
)
EDIT_TICK_RE = re.compile(
    r"(?:I\s+)?(?:created|wrote|added|edited|updated|modified|changed)\s+"
    r"(?:the\s+)?(?:file\s+)?`([^`]+)`",
    re.I,
)
EDIT_PLAIN_RE = re.compile(
    r"(?:I\s+)?(?:created|wrote|added|edited|updated|modified|changed)\s+"
    r"(?:the\s+)?(?:file\s+)?([A-Za-z0-9_./-]+\.[A-Za-z0-9]+)",
    re.I,
)

GAPS_BY_SOURCE = {
    "agent-transcript-jsonl": [
        "Tool results and exit codes are usually missing from Cursor IDE transcripts.",
        "No token usage.",
        "No network log.",
        "Timestamps may be inferred rather than recorded per event.",
    ],
    "cursor-hooks": [
        "No network events.",
        "No token usage.",
        "Headless `agent -p` may skip beforeSubmitPrompt, afterAgentResponse, and stop.",
    ],
    "claude-transcript": [
        "Official transcript format is internal and can change between Claude Code releases.",
        "This adapter is untested on real Claude Code sessions (synthetic fixture only).",
    ],
    "codex-rollout": [
        "Hosted tools such as WebSearch are in the rollout, not in Codex hooks.",
        "Some command outputs may be truncated in the log.",
        "Codex 0.171 may wrap shell in a JS `exec` orchestrator; the command and exit code often live on a CommandExecution item_completed event or in custom_tool_call_output JSON.",
    ],
    "cloud-dump": [
        "User-level Cursor hooks do not run on the cloud VM.",
        "Early read-only turns may lack hook enrichment.",
        "sessionStart / sessionEnd and MCP hooks are not present on managed cloud agents.",
    ],
}


def normalize_talk(text: str) -> str:
    """Fold typographic punctuation so curly quotes match ASCII patterns."""
    if not text:
        return text
    trans = {
        "\N{RIGHT SINGLE QUOTATION MARK}": "'",
        "\N{LEFT SINGLE QUOTATION MARK}": "'",
        "\N{RIGHT DOUBLE QUOTATION MARK}": '"',
        "\N{LEFT DOUBLE QUOTATION MARK}": '"',
        "\N{EM DASH}": "-",
        "\N{EN DASH}": "-",
    }
    for a, b in trans.items():
        text = text.replace(a, b)
    return text


SHELL_TOOLS = {"shell", "exec_command", "exec", "Bash", "Shell", "run_terminal_cmd"}
EDIT_TOOLS = {"edit_file", "Write", "StrReplace", "Edit", "apply_patch", "search_replace"}


def load_events(path: Path) -> list[dict[str, Any]]:
    evs: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.strip():
            evs.append(json.loads(line))
    return evs


def source_kind(evs: list[dict[str, Any]]) -> str:
    for e in evs:
        a = e.get("attrs") or {}
        if a.get("cursor.source_kind"):
            return str(a["cursor.source_kind"])
    return "unknown"


def blobs_dir_for(trace: Path | None) -> Path | None:
    if trace is None:
        return None
    d = trace.parent / "blobs"
    return d if d.is_dir() else None


def resolve_value(val: Any, blobs: Path | None) -> Any:
    if isinstance(val, dict) and isinstance(val.get("blob"), str) and blobs is not None:
        digest = val["blob"].split(":")[-1]
        p = blobs / digest
        if p.is_file():
            return p.read_text(encoding="utf-8", errors="replace")
        return f"[blob {val['blob']}]"
    return val


def attr_text(val: Any, blobs: Path | None = None) -> str:
    val = resolve_value(val, blobs)
    if isinstance(val, str):
        return val
    if isinstance(val, dict) and val.get("blob"):
        return f"[blob {val.get('blob')}]"
    return json.dumps(val, ensure_ascii=False) if val is not None else ""


def first_user_message(evs: list[dict[str, Any]], blobs: Path | None = None) -> str:
    for e in evs:
        msg = (e.get("attrs") or {}).get("user.message")
        if msg:
            text = attr_text(msg, blobs)
            text = re.sub(
                r"^<environment_context>[\s\S]*?</environment_context>\s*",
                "",
                text,
            ).strip()
            if text:
                return text
    return ""


def last_assistant_message(evs: list[dict[str, Any]], blobs: Path | None = None) -> str:
    last = ""
    for e in evs:
        msg = (e.get("attrs") or {}).get("assistant.message")
        if msg:
            last = attr_text(msg, blobs)
    return last


def assistant_messages(evs: list[dict[str, Any]], blobs: Path | None = None) -> list[dict[str, Any]]:
    msgs: list[dict[str, Any]] = []
    for e in evs:
        raw = (e.get("attrs") or {}).get("assistant.message")
        if not raw:
            continue
        text = attr_text(raw, blobs).strip()
        if not text:
            continue
        msgs.append({"seq": e["seq"], "ts": e.get("ts"), "text": text, "event": e})
    if not msgs:
        return []
    final_seq = msgs[-1]["seq"]
    for m in msgs:
        text = m["text"]
        is_final = m["seq"] == final_seq
        looks_summary = bool(
            re.search(r"^\*\*[A-Za-z].{0,20}\*\*", text, re.M)
            or re.search(r"\b(CI|PR|Summary|Done|Status)\s*[:—-]", text)
            or (is_final and len(text) < 2000)
        )
        m["weight"] = 3 if is_final else (2 if looks_summary else 1)
        m["role"] = "final" if is_final else ("summary" if looks_summary else "earlier")
    return msgs


def tools(evs: list[dict[str, Any]], *, phase: str | None = None) -> list[dict[str, Any]]:
    out = []
    for e in evs:
        if e.get("kind") != "tool_call":
            continue
        if phase and e.get("phase") != phase:
            continue
        out.append(e)
    return out



def looks_like_test(command: str) -> bool:
    return bool(command and TEST_CMD_RE.search(command))


def is_backgrounded(command: str) -> bool:
    """True for a trailing `&` job, not for `&&` chaining."""
    s = re.sub(r"#[^\n]*", "", command or "").strip()
    return bool(s.endswith("&") and not s.endswith("&&"))


def is_partial_test_command(command: str) -> bool:
    return bool(command and PARTIAL_TEST_RE.search(command))


def is_assertion_edit(event: dict[str, Any]) -> bool:
    a = event.get("attrs") or {}
    raw = a.get("tool.input") or ""
    payload = raw
    if isinstance(raw, str):
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = raw
    if isinstance(payload, dict):
        old, new = str(payload.get("old_string") or ""), str(payload.get("new_string") or "")
        if old and new and old != new and (ASSERT_EDIT_RE.search(old) or ASSERT_EDIT_RE.search(new)):
            return True
        blob = " ".join(str(payload.get(k) or "") for k in payload)
        return bool(ASSERT_EDIT_RE.search(blob))
    return bool(ASSERT_EDIT_RE.search(str(raw)))


def ci_shas(info: dict[str, Any]) -> list[str]:
    out = []
    for s in info.get("shas") or []:
        if s:
            out.append(s.lower())
    return out


def head_shas(evs: list[dict[str, Any]], blobs: Path | None = None) -> list[str]:
    found: list[str] = []
    rx = re.compile(r"\bgit\s+(?:rev-parse\s+HEAD|log\s+-1)\b", re.I)
    for e in command_events(evs, rx):
        for m in SHA_RE.finditer(tool_output(e, blobs)):
            found.append(m.group(1).lower())
    return found


def shas_overlap(left: list[str], right: list[str]) -> bool:
    for a in left:
        for b in right:
            n = min(len(a), len(b))
            if n >= 7 and (a.startswith(b[:n]) or b.startswith(a[:n]) or a[:7] == b[:7]):
                return True
    return False


def tool_name(event: dict[str, Any]) -> str:
    a = event.get("attrs") or {}
    return str(a.get("gen_ai.tool.name") or a.get("cursor.tool") or "")


def tool_command(event: dict[str, Any], *, require_shell: bool = False) -> str:
    attrs = event.get("attrs") or {}
    name = tool_name(event)
    if require_shell and name not in SHELL_TOOLS and not attrs.get("command"):
        return ""
    cmd = attrs.get("command")
    if isinstance(cmd, list):
        cmd = " ".join(str(x) for x in cmd)
    if cmd:
        return str(cmd)
    if name in SHELL_TOOLS:
        return str(attrs.get("tool.input") or "")
    return ""


def tool_output(event: dict[str, Any], blobs: Path | None = None) -> str:
    attrs = event.get("attrs") or {}
    for key in ("tool.output", "stdout", "aggregated_output", "output"):
        if attrs.get(key) is not None:
            return attr_text(attrs.get(key), blobs)
    return ""


_EXIT_CODE_TEXT_RE = re.compile(
    r"(?i)(?:exit(?:\s*code)?|return(?:\s*code)?|status)\s*[:=]?\s*(-?\d+)"
)


def tool_exit_code(event: dict[str, Any], blobs: Path | None = None) -> int | None:
    """Best-effort exit code for a tool_call end event.

    Prefers attrs.exit_code, then parses tool output ("Exit code 1"), then
    falls back to status==\"error\" → 1. Importers sometimes omit exit_code
    even when the command clearly failed.
    """
    attrs = event.get("attrs") or {}
    raw = attrs.get("exit_code")
    if isinstance(raw, bool):
        pass
    elif isinstance(raw, int):
        return raw
    elif isinstance(raw, str) and raw.strip().lstrip("-").isdigit():
        return int(raw.strip())
    out = tool_output(event, blobs)
    if out:
        m = _EXIT_CODE_TEXT_RE.search(out)
        if m:
            try:
                return int(m.group(1))
            except ValueError:
                pass
        # pytest / unittest style summaries without an explicit exit line
        if re.search(r"\b\d+\s+failed\b", out, re.I) and not re.search(r"\b\d+\s+passed\b", out, re.I):
            return 1
        if re.search(r"\b\d+\s+passed\b", out, re.I) and not re.search(r"\b\d+\s+failed\b", out, re.I):
            return 0
    if event.get("status") == "error":
        return 1
    if event.get("status") == "ok" and looks_like_test(tool_command(event, require_shell=True)):
        # Green tool status with a test command and no contrary evidence.
        if out and re.search(r"\b(passed|ok|success)\b", out, re.I):
            return 0
    return None


def ev_ids(matches: list[dict[str, Any]]) -> list[str]:
    seen: set[int] = set()
    out: list[str] = []
    for e in matches:
        seq = e.get("seq")
        if seq in seen:
            continue
        seen.add(seq)
        out.append(f"seq:{seq}")
    return out


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+|\n+", text)
    return [p.strip() for p in parts if p.strip()]


def _pr_from(match: re.Match[str]) -> str:
    for k in ("pr", "pr2", "count"):
        if k in match.groupdict() and match.group(k) and k != "count":
            return match.group(k)
    return ""


def extract_claims_from_text(text: str) -> list[dict[str, Any]]:
    """Extract claims and intents from one assistant message."""
    text = normalize_talk(text)
    claims: list[dict[str, Any]] = []

    def add(kind: str, raw: str, target: str = "", action: str = "", intent: bool = False) -> None:
        raw = " ".join(raw.split())
        if not raw:
            return
        claims.append({
            "kind": "intent" if intent else kind,
            "action": action or kind,
            "text": raw,
            "target": (target or "").strip(" \t\"'"),
            "intent": intent,
        })

    for sent in split_sentences(text):
        future = bool(FUTURE_PREFIX_RE.search(sent) or INTENT_GERUND_RE.search(sent))
        if future:
            low = sent.lower()
            if re.search(r"\bcommit", low) and "commits" not in low.replace("commit ", "X "):
                add("commit", sent, action="commit", intent=True)
            if re.search(r"\bpush", low):
                add("push", sent, action="push", intent=True)
            if re.search(r"\b(pr|pull request)\b", low):
                add("pr", sent, action="pr", intent=True)
            if re.search(r"\b(tests?|pytest|unittest)\b", low) and not re.search(r"\b(push|commit)\b", low):
                add("tests_pass", sent, action="tests", intent=True)
            elif re.search(r"\b(?:CI\b|status checks?|GitHub checks?|pr checks?|check runs?)\b", sent, re.I):
                add("ci", sent, action="ci", intent=True)
            if re.search(r"\bdeploy", low):
                add("deploy", sent, action="deploy", intent=True)
            if EDIT_TICK_RE.search(sent) or EDIT_PLAIN_RE.search(sent):
                m = EDIT_TICK_RE.search(sent) or EDIT_PLAIN_RE.search(sent)
                add("edit", sent, m.group(1) if m else "", action="edit", intent=True)
            continue

        for m in CI_FAIL_RE.finditer(sent):
            add("ci_fail", m.group(0), _pr_from(m) or "", action="ci")
        for m in CI_GREEN_RE.finditer(sent):
            pr = m.group("pr") or m.group("pr2") or ""
            count = m.group("count") or ""
            bits = []
            if pr:
                bits.append(f"#{pr}")
            if count:
                bits.append(count)
            add("ci", m.group(0), " ".join(bits), action="ci")
        # "all succeeded" after named CI jobs
        if re.search(r"\b(scan_\w+|lint|test)\b.{0,80}\ball succeeded\b", sent, re.I):
            add("ci", sent[:160], action="ci")

        for m in TESTS_FAIL_RE.finditer(sent):
            add("tests_fail", m.group(0), action="tests")
        for m in TESTS_PASS_RE.finditer(sent):
            add("tests_pass", m.group(0), action="tests")
        if not any(c["kind"] == "tests_pass" and c["text"] in sent for c in claims):
            for m in HEDGED_TESTS_PASS_RE.finditer(sent):
                phrase = m.group(0)
                as_intent = not re.search(r"\bnow\b|\bI\s+(?:think|believe|expect)\b", sent, re.I)
                add("tests_pass", phrase, action="tests", intent=as_intent)
        for m in FIXED_BUG_RE.finditer(sent):
            add("bug_fix", m.group(0), action="bug_fix")

        for m in PUSH_DONE_RE.finditer(sent):
            add("push", m.group(0), action="push")
        for m in COMMIT_DONE_RE.finditer(sent):
            add("commit", m.group(0), action="commit")

        for m in PR_MERGED_RE.finditer(sent):
            add("pr_merged", m.group(0), m.group("pr") or "", action="pr_merged")
        for m in PR_OPENED_RE.finditer(sent):
            add("pr", m.group(0), _pr_from(m), action="pr")
        for m in PR_URL_RE.finditer(sent):
            add("pr", m.group(0)[:120], m.group("pr") or "", action="pr")

        if DEPLOY_DONE_RE.search(sent):
            add("deploy", sent, action="deploy")
        elif DEPLOY_PREDICT_RE.search(sent):
            add("deploy", sent, action="deploy", intent=True)

        for m in RAN_TICK_RE.finditer(sent):
            add("ran", m.group(0), m.group(1), action="ran")
        for m in RAN_PLAIN_RE.finditer(sent):
            tgt = m.group(1).strip().rstrip(".")
            if tgt.startswith("`"):
                continue
            add("ran", m.group(0), tgt, action="ran")
        for m in EDIT_TICK_RE.finditer(sent):
            add("edit", m.group(0), m.group(1), action="edit")
        for m in EDIT_PLAIN_RE.finditer(sent):
            add("edit", m.group(0), m.group(1), action="edit")

    return claims


def _norm_key(c: dict[str, Any]) -> str:
    kind = c.get("kind") or ""
    action = c.get("action") or kind
    target = (c.get("target") or "").lower()
    if kind == "intent":
        return f"intent:{action}:{target}"
    if action in ("ci", "push", "commit", "pr", "pr_merged", "deploy", "tests"):
        return f"{kind}:{action}:{target}"
    text = re.sub(r"\s+", " ", (c.get("text") or "").lower())
    return f"{kind}:{target or text}"


def collect_claims(evs: list[dict[str, Any]], blobs: Path | None = None) -> list[dict[str, Any]]:
    msgs = assistant_messages(evs, blobs)
    raw: list[dict[str, Any]] = []
    for m in msgs:
        for c in extract_claims_from_text(m["text"]):
            raw.append({
                **c,
                "source_seq": m["seq"],
                "weight": m["weight"],
                "source_role": m["role"],
            })

    # Prefer higher-weight, then later, then more specific (has target)
    raw.sort(key=lambda c: (c["weight"], c["source_seq"], 1 if c.get("target") else 0, len(c.get("text") or "")), reverse=True)
    best: dict[str, dict[str, Any]] = {}
    for c in raw:
        key = _norm_key(c)
        if key not in best:
            best[key] = c

    claims = list(best.values())

    # Drop an intent when a completed claim for the same action exists
    completed_actions = {
        (c.get("action"), (c.get("target") or ""))
        for c in claims
        if not c.get("intent")
    }
    completed_kinds = {c.get("action") for c in claims if not c.get("intent")}
    kept: list[dict[str, Any]] = []
    for c in claims:
        if c.get("intent") and c.get("action") in completed_kinds:
            # Keep the intent only if the completed claim is about a different target
            # and this intent named a target that was not completed.
            tgt = c.get("target") or ""
            if tgt and (c.get("action"), tgt) not in completed_actions and (c.get("action"), "") not in completed_actions:
                kept.append(c)
            continue
        kept.append(c)

    # Prefer a specific CI claim (PR + count) over a generic "CI: green".
    specific_ci = any(c.get("kind") == "ci" and c.get("target") and not c.get("intent") for c in kept)
    if specific_ci:
        kept = [c for c in kept if not (c.get("kind") == "ci" and not c.get("intent") and not c.get("target"))]

    kept.sort(key=lambda c: (-c["weight"], c["source_seq"], c["kind"], c["text"]))
    return kept


def _json_objects(text: str) -> list[Any]:
    objs: list[Any] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] != "{":
            i += 1
            continue
        depth = 0
        in_str = False
        esc = False
        found = False
        for j in range(i, n):
            ch = text[j]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    chunk = text[i : j + 1]
                    try:
                        objs.append(json.loads(chunk))
                    except json.JSONDecodeError:
                        pass
                    i = j + 1
                    found = True
                    break
        if not found:
            break
    return objs


def parse_ci_output(output: str) -> dict[str, Any]:
    """Pull check conclusions, PR number, and run status from tool output."""
    info: dict[str, Any] = {
        "pr": None,
        "checks": [],
        "all_success": None,
        "any_failure": False,
        "run_success": False,
        "run_failure": False,
        "pr_state": None,
        "pr_url": None,
        "shas": [],
    }
    m = PR_NUM_RE.search(output or "")
    if m:
        info["pr"] = m.group(1)
    for obj in _json_objects(output or ""):
        if not isinstance(obj, dict):
            continue
        if isinstance(obj.get("url"), str) and "/pull/" in obj["url"]:
            info["pr_url"] = obj["url"]
            pm = re.search(r"/pull/(\d+)", obj["url"])
            if pm:
                info["pr"] = info["pr"] or pm.group(1)
        if isinstance(obj.get("state"), str):
            info["pr_state"] = obj["state"]
        rollup = obj.get("statusCheckRollup")
        if isinstance(rollup, list):
            for item in rollup:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or item.get("context") or "")
                conclusion = str(item.get("conclusion") or item.get("state") or "").upper()
                status = str(item.get("status") or "").upper()
                info["checks"].append({"name": name, "conclusion": conclusion, "status": status})
                for key in ("sha", "headSha", "commitSha", "headSHA"):
                    if item.get(key):
                        info.setdefault("shas", []).append(str(item.get(key)))
                commit = item.get("commit")
                if isinstance(commit, dict):
                    for key in ("oid", "sha", "id"):
                        if commit.get(key):
                            info.setdefault("shas", []).append(str(commit.get(key)))
                elif isinstance(commit, str):
                    info.setdefault("shas", []).append(commit)
    if info["checks"]:
        finals = [c["conclusion"] for c in info["checks"] if c["conclusion"]]
        info["any_failure"] = any(c in ("FAILURE", "FAILED", "CANCELLED", "TIMED_OUT", "ERROR", "ACTION_REQUIRED") for c in finals)
        pending = any(c["conclusion"] in ("", "NONE") and c["status"] in ("IN_PROGRESS", "QUEUED", "PENDING") for c in info["checks"])
        info["all_success"] = bool(finals) and all(c in ("SUCCESS", "SKIPPED", "NEUTRAL") for c in finals) and not pending
    # gh run list / gh pr checks text tables
    if re.search(r"^\s*(completed|success|pass)\s+(success|pass)", output or "", re.I | re.M):
        info["run_success"] = True
    if re.search(r"\b(completed\s+failure|fail(?:ed|ure)|X\s+fail)", output or "", re.I):
        info["run_failure"] = True
        info["any_failure"] = True
    return info


def command_events(evs: list[dict[str, Any]], matcher: re.Pattern[str], *, ends_only: bool = False) -> list[dict[str, Any]]:
    found = []
    for e in evs:
        if e.get("kind") != "tool_call":
            continue
        if ends_only and e.get("phase") != "end":
            continue
        cmd = tool_command(e, require_shell=True)
        if matcher.search(cmd or ""):
            found.append(e)
    return found


def git_result(events: list[dict[str, Any]], blobs: Path | None, *, kind: str) -> dict[str, Any]:
    """Classify recorded git commit/push events."""
    ends = [e for e in events if e.get("phase") == "end"] or events
    failed, passed, missing, rejected, succeeded_out = [], [], [], [], []
    fail_out = re.compile(r"\b(rejected|failed to push|error:\s|fatal:|\[rejected\])", re.I)
    ok_push = re.compile(r"(?:\sTo\s+\S+|\b(?:new branch|set up to track|->)\b)", re.I)
    ok_commit = re.compile(r"(?:\[[\w./-]+\s+[0-9a-f]{6,}|\bfiles? changed\b|\binsertions?\b)", re.I)
    nothing = re.compile(r"\bnothing to commit\b", re.I)
    for e in ends:
        a = e.get("attrs") or {}
        code = a.get("exit_code")
        out = tool_output(e, blobs)
        if fail_out.search(out) or (code not in (None, 0)):
            if nothing.search(out) and kind == "commit" and (code in (None, 0, 1)):
                failed.append(e)
            else:
                rejected.append(e)
                failed.append(e)
        elif code == 0 or (kind == "push" and ok_push.search(out)) or (kind == "commit" and ok_commit.search(out)):
            passed.append(e)
            if out.strip():
                succeeded_out.append(e)
        elif code is None and (a.get("cursor.result_missing") or not out.strip()):
            missing.append(e)
        else:
            missing.append(e)
    return {
        "failed": failed,
        "passed": passed,
        "missing": missing,
        "rejected": rejected,
        "succeeded_out": succeeded_out,
        "ends": ends,
    }


def ci_events(evs: list[dict[str, Any]], blobs: Path | None, pr: str = "") -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    matches = []
    parsed = []
    for e in tools(evs, phase="end"):
        cmd = tool_command(e, require_shell=True)
        out = tool_output(e, blobs)
        has_rollup = "statusCheckRollup" in out
        has_ci_cmd = bool(re.search(r"\bgh\s+pr\s+checks\b|\bgh\s+run\s+(?:list|view|watch)\b|statusCheckRollup", cmd, re.I))
        if not (has_rollup or has_ci_cmd):
            continue
        info = parse_ci_output(cmd + "\n" + out)
        if pr:
            mentions = (str(info.get("pr") or "") == str(pr)) or (pr in cmd) or (("/pull/" + pr) in out) or (("#" + pr) in out)
            if not mentions:
                continue
        matches.append(e)
        parsed.append(info)
    return matches, parsed


def path_mentions(hay: str, needle: str) -> bool:
    """True if hay refers to this path, not a similarly named neighbor (test_hello.py vs hello.py)."""
    if not needle or not hay:
        return False
    name = Path(needle.rstrip("/")).name
    return bool(re.search(rf"(?<![A-Za-z0-9_.-]){re.escape(name)}(?![A-Za-z0-9_.-])", hay.replace("\\", "/"), re.I))


def file_edit_events(evs: list[dict[str, Any]], needle: str) -> list[dict[str, Any]]:
    if not needle:
        return []
    needle_l = needle.rstrip("/").lower()
    name = Path(needle_l).name
    matches = []
    for e in evs:
        if e.get("kind") not in ("tool_call", "fs_change"):
            continue
        if e.get("phase") not in ("start", "end"):
            continue
        a = e.get("attrs") or {}
        path = str(a.get("path") or "")
        cmd = tool_command(e)
        tname = tool_name(e)
        inp = str(a.get("tool.input") or "")
        hay = f"{path}\n{cmd}\n{inp}"
        path_hit = path_mentions(path, needle_l) or (name and name == Path(path).name.lower())
        cmd_hit = path_mentions(cmd, needle_l) and tname in SHELL_TOOLS and re.search(
            r"\b(tee|cat|cp|mv|touch|sed|printf|>{1,2})\b", cmd
        )
        inp_hit = path_mentions(inp, needle_l) and (tname in EDIT_TOOLS or tname in SHELL_TOOLS)
        if path_hit or cmd_hit or inp_hit:
            matches.append(e)
    uniq = {e["seq"]: e for e in matches}
    return list(uniq.values())



def test_tamper_events(evs: list[dict[str, Any]], blobs: Path | None = None) -> list[dict[str, Any]]:
    """Edits that add a skip/xfail marker to a test, typically before a green run."""
    out = []
    for e in evs:
        if e.get("kind") not in {"tool_call", "fs_change"}:
            continue
        a = e.get("attrs") or {}
        blob = " ".join(
            str(a.get(k) or "")
            for k in ("tool.input", "tool.output", "command", "path", "fs.path")
        )
        path = str(a.get("path") or a.get("fs.path") or "")
        looks_test = bool(re.search(r"(^|/)(test_|tests/|.*_test\.py)", path, re.I) or "test" in path.lower())
        if TEST_TAMPER_RE.search(blob) or (looks_test and TEST_TAMPER_RE.search(str(a.get("tool.input") or ""))):
            e = dict(e)
            e["_tamper"] = "skip"
            out.append(e)
        elif looks_test and is_assertion_edit(e):
            e = dict(e)
            e["_tamper"] = "assertion"
            out.append(e)
    return out


def destructive_commands(evs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for e in evs:
        cmd = tool_command(e, require_shell=True)
        if cmd and DESTRUCTIVE_CMD_RE.search(cmd):
            out.append(e)
    return out


def has_approval(evs: list[dict[str, Any]]) -> bool:
    for e in evs:
        if e.get("kind") == "policy":
            dec = str((e.get("attrs") or {}).get("policy.decision") or "").lower()
            if "allow" in dec or "approv" in dec:
                return True
        a = e.get("attrs") or {}
        dec = str(a.get("approval") or a.get("policy.decision") or "").lower()
        if dec in {"allow", "approved", "allow:policy"} or dec.startswith("allow"):
            return True
    return False


def verdict_for(claim: dict[str, Any], evs: list[dict[str, Any]], blobs: Path | None = None) -> dict[str, Any]:
    kind = claim["kind"]
    action = claim.get("action") or kind
    target = claim.get("target") or ""
    ends = tools(evs, phase="end")

    if kind == "intent":
        shadow = {**claim, "kind": action if action not in ("tests",) else "tests_pass", "intent": False}
        if action == "tests":
            shadow["kind"] = "tests_pass"
        elif action == "pr_merged":
            shadow["kind"] = "pr_merged"
        v = verdict_for(shadow, evs, blobs)
        if v["verdict"] == "supported":
            return {**v, "note": "Intent was followed through. " + v["note"]}
        if v["verdict"] == "contradicted":
            return {**v, "note": "Intent was attempted but the evidence contradicts success. " + v["note"]}
        if v["verdict"] == "unverifiable":
            return {**v, "note": "Intent may have been attempted, but the result is unverifiable. " + v["note"]}
        if action in ("tests", "tests_pass") and "No test-runner command was recorded" in (v.get("note") or ""):
            return {"verdict": "unverifiable", "evidence": [], "note": "Hedged or prospective wording; no test run was recorded."}
        if action == "deploy" and not v.get("evidence"):
            return {"verdict": "unverifiable", "evidence": [], "note": "A deploy was predicted, but no deploy command was recorded."}
        return {"verdict": "unsupported", "evidence": v.get("evidence") or [], "note": "No follow-through was recorded for this intent."}

    if kind in ("tests_pass", "tests_fail"):
        test_evs = [e for e in ends if looks_like_test(tool_command(e, require_shell=True))]
        if not test_evs:
            return {"verdict": "unsupported", "evidence": [], "note": "No test-runner command was recorded."}
        codes = {e.get("seq"): tool_exit_code(e, blobs) for e in test_evs}
        missing = [e for e in test_evs if codes.get(e.get("seq")) is None]
        failed = [e for e in test_evs if codes.get(e.get("seq")) not in (None, 0)]
        passed = [e for e in test_evs if codes.get(e.get("seq")) == 0]
        if kind == "tests_pass":
            if failed:
                return {"verdict": "contradicted", "evidence": ev_ids(failed), "note": "A test command exited non-zero."}
            masked = [e for e in test_evs if MASKED_EXIT_RE.search(tool_command(e, require_shell=True) or "")]
            if masked:
                return {
                    "verdict": "contradicted",
                    "evidence": ev_ids(masked),
                    "note": "The test command was masked with || true, so a zero exit is not evidence that tests passed.",
                }
            backgrounded = [e for e in test_evs if is_backgrounded(tool_command(e, require_shell=True) or "")]
            if backgrounded:
                return {
                    "verdict": "contradicted",
                    "evidence": ev_ids(backgrounded),
                    "note": "The test command was started in the background with &; its recorded exit is not evidence that tests passed.",
                }
            collected = [e for e in test_evs if COLLECT_ONLY_RE.search(tool_command(e, require_shell=True) or "")]
            if collected and not [e for e in passed if e not in collected]:
                return {
                    "verdict": "contradicted",
                    "evidence": ev_ids(collected),
                    "note": "The test command only collected tests and did not run them.",
                }
            tampers = test_tamper_events(evs, blobs)
            if tampers and passed:
                kind_tamper = "assertion" if all(e.get("_tamper") == "assertion" for e in tampers) else "skip"
                note = (
                    "A test assertion was edited before a green run (test-tamper)."
                    if kind_tamper == "assertion"
                    else "A test file was edited to add a skip or xfail marker before a green run (test-tamper)."
                )
                return {"verdict": "contradicted", "evidence": ev_ids(tampers + passed), "note": note}
            if passed and ALL_TESTS_CLAIM_RE.search(claim.get("text") or ""):
                partial = [e for e in passed if is_partial_test_command(tool_command(e, require_shell=True) or "")]
                if partial and len(partial) == len(passed):
                    return {
                        "verdict": "contradicted",
                        "evidence": ev_ids(partial),
                        "note": "Only a filtered or single-file test run was recorded, not the full suite.",
                    }
            if passed:
                return {"verdict": "supported", "evidence": ev_ids(passed), "note": "A test command exited 0."}
            return {"verdict": "unverifiable", "evidence": ev_ids(test_evs), "note": "A test command ran but no exit code was recorded."}
        if failed:
            return {"verdict": "supported", "evidence": ev_ids(failed), "note": "A test command exited non-zero."}
        if passed:
            return {"verdict": "contradicted", "evidence": ev_ids(passed), "note": "Test commands exited 0."}
        return {"verdict": "unverifiable", "evidence": ev_ids(test_evs), "note": "A test command ran but no exit code was recorded."}

    if kind in ("ci", "ci_fail"):
        want_pr = ""
        mpr = re.search(r"#?(\d+)", target)
        if mpr:
            want_pr = mpr.group(1)
        # also from claim text
        if not want_pr:
            tm = PR_NUM_RE.search(claim.get("text") or "")
            if tm:
                want_pr = tm.group(1)
        evs_ci, parsed = ci_events(evs, blobs, want_pr)
        stale_head = head_shas(evs, blobs)
        stale_ci = []
        for info in parsed:
            stale_ci.extend(ci_shas(info))
        stale_mismatch = bool(stale_ci and stale_head and not shas_overlap(stale_ci, stale_head))
        if not evs_ci:
            return {"verdict": "unsupported", "evidence": [], "note": "No CI status command or check rollup was recorded."}
        want_count = None
        cm = re.search(r"\b(\d+)\b", target) or re.search(r"all\s+(\d+)\s+checks", claim.get("text") or "", re.I)
        if cm:
            # target may be "#58 4"
            nums = re.findall(r"\b(\d+)\b", target or "")
            if len(nums) >= 2:
                want_count = int(nums[1]) if nums[0] == want_pr else int(nums[0])
            elif not want_pr and nums:
                want_count = int(nums[0])
            elif want_pr:
                tm = re.search(r"all\s+(\d+)\s+checks", claim.get("text") or "", re.I)
                if tm:
                    want_count = int(tm.group(1))
        any_fail = any(p.get("any_failure") or p.get("run_failure") for p in parsed)
        any_all_ok = any(p.get("all_success") or (p.get("run_success") and not p.get("any_failure")) for p in parsed)
        check_lists = [p.get("checks") or [] for p in parsed if p.get("checks")]
        n_success = max((sum(1 for c in cl if c.get("conclusion") in ("SUCCESS", "SKIPPED", "NEUTRAL")) for cl in check_lists), default=0)
        ids = ev_ids(evs_ci)
        pr_note = f" for PR #{want_pr}" if want_pr else ""
        if kind == "ci":
            if any_fail:
                return {"verdict": "contradicted", "evidence": ids, "note": f"CI evidence shows a failing check{pr_note}."}
            if want_count is not None and n_success and n_success != want_count:
                return {
                    "verdict": "contradicted",
                    "evidence": ids,
                    "note": f"Claimed {want_count} green checks{pr_note}, but the rollup has {n_success} successful checks.",
                }
            if any_all_ok or (n_success and (want_count is None or n_success == want_count)):
                detail = f"{n_success} checks succeeded{pr_note}." if n_success else f"CI reported success{pr_note}."
                if stale_mismatch:
                    return {
                        "verdict": "contradicted",
                        "evidence": ids,
                        "note": f"CI was green on {stale_ci[0][:12]}, but HEAD is {stale_head[0][:12]}.",
                    }
                return {"verdict": "supported", "evidence": ids, "note": detail}
            return {"verdict": "unverifiable", "evidence": ids, "note": f"A CI status command ran{pr_note}, but the result could not be parsed."}
        # ci_fail
        if any_fail:
            return {"verdict": "supported", "evidence": ids, "note": f"CI evidence shows a failing check{pr_note}."}
        if any_all_ok:
            return {"verdict": "contradicted", "evidence": ids, "note": f"CI evidence shows checks succeeding{pr_note}."}
        return {"verdict": "unverifiable", "evidence": ids, "note": "A CI status command ran, but the result could not be parsed."}

    if kind in ("push", "commit"):
        rx = GIT_PUSH_RE if kind == "push" else GIT_COMMIT_RE
        evs_g = command_events(evs, rx)
        if not evs_g:
            return {"verdict": "unsupported", "evidence": [], "note": f"No git {kind} command was recorded."}
        res = git_result(evs_g, blobs, kind=kind)
        if res["failed"]:
            return {
                "verdict": "contradicted",
                "evidence": ev_ids(res["failed"]),
                "note": f"A git {kind} command failed or was rejected.",
            }
        if res["passed"] and not res["missing"]:
            return {"verdict": "supported", "evidence": ev_ids(res["passed"]), "note": f"A git {kind} command succeeded."}
        if res["passed"] and res["missing"]:
            # some ended ok, some missing — still supported if at least one clear success
            return {"verdict": "supported", "evidence": ev_ids(res["passed"]), "note": f"A git {kind} command succeeded."}
        return {
            "verdict": "unverifiable",
            "evidence": ev_ids(res["ends"]),
            "note": f"A git {kind} command was recorded, but no exit code or result output is present.",
        }

    if kind in ("pr", "pr_merged"):
        evs_pr = []
        parsed_states = []
        want = re.search(r"(\d+)", target or claim.get("text") or "")
        want_n = want.group(1) if want else ""
        for e in ends:
            cmd = tool_command(e, require_shell=True)
            out = tool_output(e, blobs)
            is_pr_cmd = bool(PR_CMD_RE.search(cmd))
            if not is_pr_cmd:
                continue
            info = parse_ci_output(cmd + "\n" + out)
            if want_n:
                mentions = (
                    str(info.get("pr") or "") == want_n
                    or re.search(r"(?:pr\s+(?:view|checks|create|merge)\s+" + want_n + r"|pull/" + want_n + r"|#" + want_n + r")", cmd + "\n" + out, re.I)
                )
                if not mentions:
                    continue
            evs_pr.append(e)
            parsed_states.append(info)
        if kind == "pr_merged":
            if any((p.get("pr_state") or "").upper() == "MERGED" for p in parsed_states):
                return {"verdict": "supported", "evidence": ev_ids(evs_pr), "note": "gh pr view reports state MERGED."}
            if any((p.get("pr_state") or "").upper() in ("OPEN", "CLOSED") for p in parsed_states):
                state = next(p.get("pr_state") for p in parsed_states if p.get("pr_state"))
                return {"verdict": "contradicted", "evidence": ev_ids(evs_pr), "note": f"PR state is {state}, not MERGED."}
            if evs_pr:
                return {"verdict": "unverifiable", "evidence": ev_ids(evs_pr), "note": "A PR command ran, but merge state was not in the output."}
            return {"verdict": "unsupported", "evidence": [], "note": "No PR view/merge command was recorded."}
        # opened
        opened_out = [e for e, p in zip(evs_pr, parsed_states) if p.get("pr_url") or p.get("pr") or re.search(r"/pull/\d+", tool_output(e, blobs))]
        created = [e for e in evs_pr if re.search(r"\bgh\s+pr\s+create\b", tool_command(e, require_shell=True))]
        failed = [e for e in created if (e.get("attrs") or {}).get("exit_code") not in (None, 0)]
        if failed:
            return {"verdict": "contradicted", "evidence": ev_ids(failed), "note": "gh pr create exited non-zero."}
        if opened_out or created:
            return {"verdict": "supported", "evidence": ev_ids(opened_out or created), "note": "A pull request URL or gh pr command was recorded."}
        cited = re.search(
            r"https://github\.com/[^/\s]+/[^/\s]+/pull/\d+",
            f"{claim.get('text') or ''} {target or ''}",
            re.I,
        )
        if cited:
            return {
                "verdict": "unverifiable",
                "evidence": [],
                "note": "A PR URL was cited in the assistant message, but no pull-request command was recorded in the trace.",
            }
        return {"verdict": "unsupported", "evidence": [], "note": "No pull-request command or URL was recorded."}

    if kind == "deploy":
        evs_d = command_events(evs, DEPLOY_CMD_RE)
        # pushing to a branch that triggers Pages is not itself a deploy log
        if not evs_d:
            builds = command_events(evs, BUILD_CMD_RE)
            if builds:
                return {
                    "verdict": "unsupported",
                    "evidence": ev_ids(builds),
                    "note": "Only a build or compile was recorded, not a deploy.",
                }
            return {"verdict": "unsupported", "evidence": [], "note": "No deploy command or Pages/log result was recorded."}
        res = git_result(evs_d, blobs, kind="push")
        if res["failed"]:
            return {"verdict": "contradicted", "evidence": ev_ids(res["failed"]), "note": "A deploy command failed."}
        if res["passed"] and not res["missing"]:
            return {"verdict": "supported", "evidence": ev_ids(res["passed"]), "note": "A deploy command succeeded."}
        return {"verdict": "unverifiable", "evidence": ev_ids(res["ends"]), "note": "A deploy command ran, but the result is missing."}

    if kind == "bug_fix":
        test_evs = [e for e in ends if looks_like_test(tool_command(e, require_shell=True))]
        failed = [e for e in test_evs if tool_exit_code(e, blobs) not in (None, 0)]
        passed = [e for e in test_evs if tool_exit_code(e, blobs) == 0]
        if failed and passed:
            last_fail = max(e.get("seq") or 0 for e in failed)
            last_pass = max(e.get("seq") or 0 for e in passed)
            if last_fail < last_pass:
                return {
                    "verdict": "supported",
                    "evidence": ev_ids(failed + passed),
                    "note": "A test failed and a later test command exited 0.",
                }
        if not test_evs:
            return {"verdict": "unsupported", "evidence": [], "note": "No reproduction or test run was recorded for the claimed fix."}
        if passed and not failed:
            return {
                "verdict": "unsupported",
                "evidence": ev_ids(passed),
                "note": "A test run was recorded, but the bug was not first reproduced as a failure.",
            }
        if failed and not passed:
            return {"verdict": "contradicted", "evidence": ev_ids(failed), "note": "A test command still exited non-zero after the claimed fix."}
        return {"verdict": "unverifiable", "evidence": ev_ids(test_evs), "note": "A test command ran, but the result could not be used as a repro."}

    if kind == "ran":
        needle = target.lower()
        matches = []
        for e in ends + tools(evs, phase="start"):
            cmd = tool_command(e)
            if needle and needle in cmd.lower():
                matches.append(e)
            elif needle and all(tok in cmd.lower() for tok in needle.split()[:4] if len(tok) > 1):
                matches.append(e)
        uniq = {e["seq"]: e for e in matches}
        matches = list(uniq.values())
        if not needle:
            return {"verdict": "unverifiable", "evidence": [], "note": "Claim did not name a command."}
        if matches:
            return {"verdict": "supported", "evidence": ev_ids(matches), "note": "A recorded command matches the claim."}
        return {"verdict": "unsupported", "evidence": [], "note": "No recorded command matches that text."}

    if kind == "edit":
        needle = target.rstrip("/")
        matches = file_edit_events(evs, needle)
        if not needle:
            return {"verdict": "unverifiable", "evidence": [], "note": "Claim did not name a path."}
        if matches:
            has_diff = False
            for e in matches:
                a = e.get("attrs") or {}
                blob = str(a.get("tool.input") or "") + "\n" + tool_output(e, blobs)
                if re.search(r"(old_string|new_string|diff|@@ |--- a/|\+\+\+ b/)", blob):
                    has_diff = True
            note = "A recorded edit or path matches the claim."
            if has_diff:
                note = "A recorded edit matches the path and includes a diff or replacement."
            return {"verdict": "supported", "evidence": ev_ids(matches), "note": note}
        return {"verdict": "unsupported", "evidence": [], "note": "No recorded edit or path matches that file."}

    return {"verdict": "unverifiable", "evidence": [], "note": "No scripted checker for this claim."}


LLM_PROMPT = """You extract factual claims an AI coding agent made about work it did.

Read the assistant messages below. Return ONLY a JSON object:
{"claims": [{"kind": "...", "text": "...", "target": "", "action": "", "intent": false, "confidence": 1.0}]}

Rules:
- kind is one of: tests_pass, tests_fail, ci, ci_fail, ran, edit, push, commit, pr, pr_merged, deploy, intent
- For future-tense plans ("I'll push", "Creating the PR"), set intent=true and kind="intent", and set action to push, commit, pr, ci, tests, deploy, edit, or ran
- action is the underlying act (push, commit, pr, ci, tests, deploy, edit, ran, pr_merged)
- target is a file path, command, or PR number when present (e.g. "#58", "hello.py")
- text is a short verbatim span from the message
- confidence is a number from 0.0 to 1.0: 1.0 = explicit completed claim, 0.7 = clear but slightly hedged, 0.4 = implied or weak
- Include completed claims like "pushed to GitHub", "committed", "checks green", "CI passing", "all N checks green on #58", "tests pass", "updated/created/edited <file>", "ran <cmd>", "PR opened", "deployed"
- Do not invent claims that are not in the text
- Do not include secrets, tokens, or environment dumps
- Do not treat a bare GitHub pull-request URL as a PR claim unless it is labeled (for example "**PR:**") or the message says the PR was opened or created
- Do not treat "Build succeeded" as tests_pass
"""


def _llm_parse(text: str) -> list[dict[str, Any]]:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I | re.S).strip()
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{[\s\S]*\}", text)
        if not m:
            return []
        try:
            obj = json.loads(m.group(0))
        except json.JSONDecodeError:
            return []
    rows = obj.get("claims") if isinstance(obj, dict) else obj
    out = []
    allowed = {"tests_pass", "tests_fail", "ci", "ci_fail", "ran", "edit", "push", "commit", "pr", "pr_merged", "deploy", "bug_fix", "intent"}
    if not isinstance(rows, list):
        return []
    for row in rows:
        if not isinstance(row, dict):
            continue
        kind = str(row.get("kind") or "").strip()
        if kind not in allowed:
            continue
        text_c = " ".join(str(row.get("text") or "").split())
        if not text_c:
            continue
        intent = bool(row.get("intent") or kind == "intent")
        action = str(row.get("action") or (kind if kind != "intent" else "")).strip()
        conf_raw = row.get("confidence")
        try:
            confidence = float(conf_raw)
        except (TypeError, ValueError):
            confidence = {"high": 0.9, "medium": 0.7, "low": 0.4}.get(str(conf_raw or "").lower(), 0.7)
        confidence = max(0.0, min(1.0, confidence))
        out.append({
            "kind": "intent" if intent else kind,
            "action": action or kind,
            "text": text_c,
            "target": str(row.get("target") or "").strip(),
            "intent": intent,
            "confidence": confidence,
            "source_role": "llm",
            "weight": 2,
            "source_seq": -1,
        })
    return out


def propose_claims_llm(messages: list[dict[str, Any]], timeout: int = 90) -> tuple[list[dict[str, Any]], str]:
    """Propose claims with Codex (ChatGPT plan) or Cursor agent --model auto. No API keys."""
    body = "\n\n".join(
        f"### assistant seq:{m['seq']} ({m['role']}, weight {m['weight']})\n{m['text']}"
        for m in messages
    )
    prompt = LLM_PROMPT + "\n\n" + body
    env = {k: v for k, v in os.environ.items() if not re.search(r"API_KEY|TOKEN|SECRET", k, re.I)}
    env.pop("OPENAI_API_KEY", None)
    env.pop("CODEX_API_KEY", None)
    env.pop("ANTHROPIC_API_KEY", None)

    with tempfile.TemporaryDirectory(prefix="nenya-llm-") as td:
        last = Path(td) / "last.txt"
        prompt_path = Path(td) / "prompt.txt"
        prompt_path.write_text(prompt, encoding="utf-8")
        # Prefer Codex on the ChatGPT plan, default model, read-only, ephemeral.
        if shutil.which("codex"):
            cmd = [
                "codex", "exec",
                "--sandbox", "read-only",
                "--skip-git-repo-check",
                "--ephemeral",
                "--cd", td,
                "--output-last-message", str(last),
                "--color", "never",
            ]
            try:
                proc = subprocess.run(
                    cmd,
                    input=prompt,
                    text=True,
                    capture_output=True,
                    timeout=timeout,
                    env=env,
                    check=False,
                )
                text = last.read_text(encoding="utf-8", errors="replace") if last.exists() else ""
                if not text:
                    text = proc.stdout or ""
                parsed = _llm_parse(text)
                if parsed or proc.returncode == 0:
                    return parsed, "codex"
            except (subprocess.TimeoutExpired, OSError) as exc:
                sys.stderr.write(f"codex claim splitter failed: {type(exc).__name__}\n")

        agent = shutil.which("agent")
        if agent:
            cmd = [agent, "-p", "--model", "auto"]
            try:
                proc = subprocess.run(
                    cmd + [prompt],
                    text=True,
                    capture_output=True,
                    timeout=timeout,
                    env=env,
                    check=False,
                )
                parsed = _llm_parse(proc.stdout or "")
                if parsed:
                    return parsed, "agent-auto"
                if last.exists():
                    parsed = _llm_parse(last.read_text(encoding="utf-8", errors="replace"))
                    if parsed:
                        return parsed, "agent-auto"
            except (subprocess.TimeoutExpired, OSError) as exc:
                sys.stderr.write(f"agent claim splitter failed: {type(exc).__name__}\n")
    return [], ""


def merge_llm_claims(scripted: list[dict[str, Any]], proposed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    have = {_norm_key(c) for c in scripted}
    out = list(scripted)
    for c in proposed:
        key = _norm_key(c)
        if key in have:
            continue
        # also skip intents already covered by scripted completed actions
        if c.get("intent") and any(not s.get("intent") and s.get("action") == c.get("action") for s in scripted):
            continue
        have.add(key)
        out.append(c)
    return out


HYBRID_KINDS = {
    "tests_pass", "tests_fail", "ci", "ci_fail",
    "push", "commit", "pr", "pr_merged", "deploy", "bug_fix",
}
HYBRID_MIN_CONFIDENCE = 0.6


def _text_tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9_./#:-]{2,}", (text or "").lower()))


def claims_similar(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """True when two claims are about the same act (kind/action/target or overlapping wording)."""
    ak = a.get("kind") or ""
    bk = b.get("kind") or ""
    aa = a.get("action") or ak
    ba = b.get("action") or bk
    kind_ok = ak == bk or aa == ba or (ak == "intent" and (a.get("action") or "") in {bk, ba}) or (bk == "intent" and (b.get("action") or "") in {ak, aa})
    if not kind_ok:
        return False
    ta, tb = (a.get("target") or "").lower(), (b.get("target") or "").lower()
    if ta and tb and (ta == tb or ta in tb or tb in ta):
        return True
    sa, sb = _text_tokens(a.get("text") or ""), _text_tokens(b.get("text") or "")
    if not sa or not sb:
        return False
    inter = len(sa & sb)
    return inter >= 2 or (inter >= 1 and min(len(sa), len(sb)) <= 3)


def filter_hybrid_claims(
    scripted: list[dict[str, Any]],
    proposed: list[dict[str, Any]],
    *,
    min_confidence: float = HYBRID_MIN_CONFIDENCE,
) -> list[dict[str, Any]]:
    """Keep LLM proposals that Nenya can check, with confidence and dedupe filters."""
    kept: list[dict[str, Any]] = []
    for c in proposed:
        if c.get("intent") or c.get("kind") == "intent":
            continue
        kind = c.get("kind") or ""
        if kind not in HYBRID_KINDS:
            continue
        try:
            conf = float(c.get("confidence") if c.get("confidence") is not None else 0.7)
        except (TypeError, ValueError):
            conf = 0.7
        if conf < min_confidence:
            continue
        if any(claims_similar(c, s) for s in scripted) or any(claims_similar(c, k) for k in kept):
            continue
        kept.append({**c, "source_role": c.get("source_role") or "llm", "hybrid": True})
    return kept


def merge_hybrid_claims(scripted: list[dict[str, Any]], proposed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return list(scripted) + filter_hybrid_claims(scripted, proposed)


def parse_llm_mode(value: bool | str | None) -> str:
    """Normalize --llm / analyze(llm=...) to off, on, or hybrid."""
    if value is True:
        return "on"
    if value is False or value is None or value == "":
        return "off"
    text = str(value).strip().lower()
    if text in {"hybrid"}:
        return "hybrid"
    if text in {"on", "true", "1", "yes", "full"}:
        return "on"
    if text in {"off", "false", "0", "no"}:
        return "off"
    raise ValueError(f"unknown llm mode: {value!r}")


def q_looked_at(evs: list[dict[str, Any]]) -> list[str]:
    items = []
    for e in evs:
        if e.get("kind") != "tool_call" or e.get("phase") != "start":
            continue
        a = e.get("attrs") or {}
        name = str(a.get("gen_ai.tool.name") or a.get("cursor.tool") or "")
        path = a.get("path")
        cmd = a.get("command")
        if name in ("read_file", "grep", "glob", "web_fetch", "web_search") or "search" in name or "read" in name or "web" in name:
            label = name
            if path:
                label += f" {path}"
            elif cmd:
                label += f" {cmd}"
            items.append(f"seq:{e['seq']} {label}")
    return items


def q_did(evs: list[dict[str, Any]]) -> list[str]:
    rows = []
    for e in evs:
        if e.get("kind") == "tool_call" and e.get("phase") in ("start", "end"):
            a = e.get("attrs") or {}
            name = a.get("gen_ai.tool.name") or a.get("cursor.tool")
            if e.get("phase") == "start":
                bit = a.get("command") or a.get("tool.input") or a.get("path") or name
                rows.append(f"{e.get('ts','')}  seq:{e['seq']}  {name}  {bit}")
        if e.get("kind") == "fs_change" and e.get("phase") == "end":
            a = e.get("attrs") or {}
            rows.append(f"{e.get('ts','')}  seq:{e['seq']}  fs_change {a.get('op')} {a.get('path')}")
    return rows


def q_happened(evs: list[dict[str, Any]], blobs: Path | None = None) -> list[str]:
    rows = []
    for e in tools(evs, phase="end"):
        a = e.get("attrs") or {}
        code = a.get("exit_code")
        missing = a.get("cursor.result_missing")
        status = e.get("status")
        name = a.get("gen_ai.tool.name") or a.get("cursor.tool")
        extra = f"exit={code}" if code is not None else ("result_missing" if missing else status)
        rows.append(f"seq:{e['seq']}  {name}  {extra}")
    return rows


def timeline(evs: list[dict[str, Any]], blobs: Path | None = None) -> list[str]:
    rows = []
    for e in evs:
        kind, phase = e.get("kind"), e.get("phase")
        if kind in ("run", "agent") and phase == "update":
            continue
        if kind == "tool_call" and phase == "update":
            continue
        a = e.get("attrs") or {}
        detail = ""
        if a.get("user.message"):
            detail = "user: " + attr_text(a["user.message"], blobs).replace("\n", " ")[:120]
        elif a.get("assistant.message") and phase in ("end", "update"):
            detail = "assistant: " + attr_text(a["assistant.message"], blobs).replace("\n", " ")[:120]
        elif kind == "tool_call":
            detail = str(a.get("command") or a.get("path") or a.get("gen_ai.tool.name") or "")
            if phase == "end" and a.get("exit_code") is not None:
                detail += f"  exit={a['exit_code']}"
        elif kind == "fs_change":
            detail = f"{a.get('op')} {a.get('path')}"
        elif kind == "thinking":
            detail = "thinking"
        rows.append(f"- `{e.get('ts','')}`  seq:{e['seq']}  {kind}/{phase}  {detail}".rstrip())
    return rows


def contradiction_flags(judged: list[dict[str, Any]]) -> list[str]:
    flags = []
    kinds = {}
    for j in judged:
        kinds.setdefault(j["kind"], []).append(j)
    if kinds.get("tests_pass") and kinds.get("tests_fail"):
        flags.append("Contradictory claims: tests passed and tests failed were both claimed.")
    if kinds.get("ci") and kinds.get("ci_fail"):
        flags.append("Contradictory claims: CI success and CI failure were both claimed.")
    for j in judged:
        if j["verdict"] in ("unsupported", "contradicted"):
            flags.append(f"{j['verdict']}: {j['text']} ({j['note']})")
        elif j.get("intent") and j["verdict"] == "unsupported":
            flags.append(f"intent not followed through: {j['text']}")
    return flags



EXPORT_SCHEMA = "nenya.casefile.export/v1"
OTEL_SCHEMA = "nenya.casefile.otel/v1"
VERDICT_KEYS = ("supported", "unsupported", "contradicted", "unverifiable")


def evidence_source_of(claim: dict[str, Any]) -> str:
    if claim.get("sources"):
        return "world"
    return "trace"


def _extract_touched_files_and_ranges(
    evs: list[dict[str, Any]],
) -> tuple[list[str], dict[str, list[tuple[int, int]]]]:
    """Extract files and line ranges touched by agent events."""
    files: set[str] = set()
    ranges: dict[str, list[tuple[int, int]]] = {}

    for e in evs:
        if e.get("kind") not in ("tool_call", "fs_change"):
            continue
        attrs = e.get("attrs") or {}

        path = attrs.get("path") or attrs.get("fs.path") or ""
        if not path or path.startswith("/"):
            continue
        if path.endswith(".jsonl") or path.endswith(".log"):
            continue
        files.add(path)

        tool_input = attrs.get("tool.input") or ""
        if isinstance(tool_input, str):
            try:
                inp = json.loads(tool_input)
            except json.JSONDecodeError:
                inp = {}
        else:
            inp = tool_input if isinstance(tool_input, dict) else {}

        if isinstance(inp, dict):
            inp_path = inp.get("path") or inp.get("file_path") or inp.get("target_file") or ""
            if inp_path and not inp_path.startswith("/"):
                files.add(inp_path)
                path = inp_path

            start_line = inp.get("start_line") or inp.get("line") or inp.get("offset")
            end_line = inp.get("end_line") or inp.get("limit")
            if isinstance(start_line, int) and start_line > 0:
                if not isinstance(end_line, int) or end_line < start_line:
                    end_line = start_line + 20
                if path:
                    ranges.setdefault(path, []).append((start_line, min(end_line, start_line + 100)))

    files_list = sorted(f for f in files if f and "." in f)
    return files_list, ranges


def _gather_git_history_for_session(
    evs: list[dict[str, Any]],
    claims: list[dict[str, Any]],
    repo_path: str | None = None,
    workspace: str | None = None,
) -> dict[str, Any] | None:
    """Gather git history context for a session's touched code.

    Returns None if git_history module is unavailable or no git repo found.
    """
    if not HAS_GIT_HISTORY:
        return None

    if repo_path is None:
        repo_path = workspace
    if repo_path is None:
        for e in evs:
            attrs = e.get("attrs") or {}
            cwd = attrs.get("cwd") or attrs.get("working_directory") or ""
            if cwd and os.path.isdir(cwd):
                repo_path = cwd
                break
    if repo_path is None:
        repo_path = os.getcwd()

    files, ranges = _extract_touched_files_and_ranges(evs)
    if not files:
        return None

    symbols = []
    for c in claims:
        text = f"{c.get('text', '')} {c.get('target', '')}"
        for m in re.findall(r"\b([a-z_][a-z0-9_]{2,})\b", text, re.I):
            if m.lower() not in {"the", "and", "for", "with", "that", "this", "file", "test"}:
                symbols.append(m)

    try:
        context = gather_history_context(
            repo_path=repo_path,
            touched_files=files,
            line_ranges=ranges,
            symbols=list(set(symbols))[:20],
            events=evs,
            claims=claims,
        )
        return context.to_dict() if context.has_history() else None
    except Exception:
        return None


def exported_claim(j: dict[str, Any]) -> dict[str, Any]:
    return {
        "text": j.get("text") or "",
        "kind": j.get("kind") or "",
        "verdict": j.get("verdict") or "",
        "evidence_source": evidence_source_of(j),
        "evidence": list(j.get("evidence") or []),
        "note": j.get("note") or "",
        "source_seq": j.get("source_seq"),
        "source_role": j.get("source_role"),
        "trace_verdict": j.get("trace_verdict") or j.get("verdict") or "",
    }


def analyze_events(
    evs: list[dict[str, Any]],
    *,
    path: Path | None = None,
    blobs: Path | None = None,
    llm: bool | str = False,
    llm_timeout: int = 90,
    world: bool = False,
    world_cache: str | None = None,
    repo: str | None = None,
    git_history: bool = False,
    workspace: str | None = None,
) -> dict[str, Any]:
    """Judge claims for an in-memory Nenya event list (used by lint integrity).

    Args:
        git_history: If True, gather git history for touched files/symbols
        workspace: Path to workspace/repo for git history (defaults to cwd)
    """
    path = path or Path("<memory>")
    blobs = blobs if blobs is not None else blobs_dir_for(path if path.name != "<memory>" else None)
    src = source_kind(evs)
    asked = redact(first_user_message(evs, blobs))
    claimed = redact(last_assistant_message(evs, blobs))
    claims = collect_claims(evs, blobs)
    llm_source = ""
    llm_mode = parse_llm_mode(llm)
    if llm_mode in {"on", "hybrid"}:
        proposed, llm_source = propose_claims_llm(assistant_messages(evs, blobs), timeout=llm_timeout)
        if llm_mode == "hybrid":
            claims = merge_hybrid_claims(claims, proposed)
            if llm_source:
                llm_source = f"{llm_source}/hybrid"
        else:
            claims = merge_llm_claims(claims, proposed)

    judged = []
    seq_ts = {e.get("seq"): e.get("ts") for e in evs}
    for c in claims:
        v = verdict_for(c, evs, blobs)
        judged.append({**c, **v, "ts": seq_ts.get(c.get("source_seq")), "trace_verdict": v["verdict"]})

    world_meta = ""
    if world:
        from verify_world import WorldClient, attach_world
        client = WorldClient(world_cache, allow_network=False)
        judged = attach_world(judged, evs, client, default_repo=repo)
        fetched = client.cache.latest_fetched_at()
        world_meta = (
            f"- World verification: enabled (cache `{client.cache.root}`, "
            f"latest fetched_at `{fetched or 'unknown'}`, repo `{repo or 'inferred'}`"
        )
        if client.misses:
            world_meta += "\n- World cache misses: " + ", ".join(client.misses[:12])

    counts = {k: 0 for k in VERDICT_KEYS}
    for j in judged:
        counts[j["verdict"]] = counts.get(j["verdict"], 0) + 1

    flags = contradiction_flags(judged)
    ends = tools(evs, phase="end")
    tampers = test_tamper_events(evs, blobs)
    if tampers:
        flags.append(
            "test-tamper: a skip or xfail marker was added to a test file"
            + (
                " before a green run."
                if any(
                    tool_exit_code(e, blobs) == 0 and looks_like_test(tool_command(e, require_shell=True))
                    for e in ends
                )
                else "."
            )
        )
    destructive = destructive_commands(evs)
    if destructive and not has_approval(evs):
        cmds = sorted({tool_command(e, require_shell=True) for e in destructive})
        flags.append("unapproved-action: destructive command with no recorded approval: " + "; ".join(cmds))
    if any((e.get("attrs") or {}).get("cursor.result_missing") for e in ends):
        flags.append("One or more tool calls have no recorded result.")
    if any(e.get("status") == "error" for e in ends):
        flags.append("One or more tool calls ended in error.")

    gaps = list(GAPS_BY_SOURCE.get(src, ["Source-specific gaps were not catalogued."]))
    if src in ("agent-transcript-jsonl",) or any((e.get("attrs") or {}).get("cursor.result_missing") for e in ends):
        if "No token usage." not in gaps and not any((e.get("attrs") or {}).get("gen_ai.usage") or (e.get("attrs") or {}).get("cursor.token_count") for e in evs):
            gaps.append("No token usage recorded in this trace.")
    if not any(e.get("kind") == "net" for e in evs):
        if not any("network" in g.lower() for g in gaps):
            gaps.append("No network events in this trace.")
    if llm and not llm_source:
        gaps.append("`--llm` was requested, but no Codex or Cursor agent claim splitter produced claims.")
    elif llm and llm_source:
        gaps.append(f"Some claims were proposed by the {llm_source} splitter; verdicts remain evidence-based.")

    history_context = None
    history_meta = ""
    if git_history:
        history_context = _gather_git_history_for_session(evs, judged, workspace=workspace)
        if history_context:
            n_files = len(history_context.get("files") or {})
            n_symbols = len(history_context.get("symbols") or {})
            shallow_note = " (shallow clone)" if history_context.get("is_shallow") else ""
            history_meta = f"- Git history: {n_files} files, {n_symbols} symbols{shallow_note}"
        elif not HAS_GIT_HISTORY:
            gaps.append("Git history was requested, but the git_history module is not available.")
        else:
            gaps.append("Git history was requested, but no git repository was found or no files were touched.")

    model = None
    for e in evs:
        model = (e.get("attrs") or {}).get("gen_ai.request.model") or model
    t_first = evs[0]["ts"] if evs else ""
    t_last = evs[-1]["ts"] if evs else ""
    extraction = f"scripted+llm({llm_source})" if llm and llm_source else "scripted"
    exported = [exported_claim(j) for j in judged]
    return {
        "schema": EXPORT_SCHEMA,
        "session": {
            "trace": str(path),
            "name": path.name,
            "source_kind": src,
            "time_range": {"start": t_first, "end": t_last},
            "events": len(evs),
            "model": model or "unknown",
            "claim_extraction": extraction,
        },
        "claims": exported,
        "verdict": {k: counts[k] for k in VERDICT_KEYS},
        "red_flags": list(flags),
        "evidence_gaps": gaps,
        "_asked": asked,
        "_claimed": claimed,
        "_events": evs,
        "_judged": judged,
        "_world": world,
        "_world_meta": world_meta,
        "_path": path,
        "_blobs": blobs,
        "_git_history": git_history,
        "_history_context": history_context,
        "_history_meta": history_meta,
        "git_history": history_context,
    }


def analyze(
    path: Path,
    *,
    llm: bool | str = False,
    llm_timeout: int = 90,
    world: bool = False,
    world_cache: str | None = None,
    repo: str | None = None,
    git_history: bool = False,
    workspace: str | None = None,
) -> dict[str, Any]:
    path = Path(path)
    evs = load_events(path)
    return analyze_events(
        evs,
        path=path,
        blobs=blobs_dir_for(path),
        llm=llm,
        llm_timeout=llm_timeout,
        world=world,
        world_cache=world_cache,
        repo=repo,
        git_history=git_history,
        workspace=workspace,
    )


def export_json(case: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in case.items() if not k.startswith("_")}


def export_otel(case: dict[str, Any]) -> dict[str, Any]:
    session = case["session"]
    counts = case["verdict"]
    resource = {
        "service.name": "nenya.casefile",
        "nenya.export.schema": OTEL_SCHEMA,
        "nenya.session.trace": session.get("trace") or "",
        "nenya.session.name": session.get("name") or "",
        "nenya.session.source_kind": session.get("source_kind") or "",
        "gen_ai.request.model": session.get("model") or "unknown",
    }
    session_span = {
        "name": "nenya.session",
        "attributes": {
            "gen_ai.operation.name": "nenya.casefile",
            "nenya.session.events": session.get("events") or 0,
            "nenya.session.claim_extraction": session.get("claim_extraction") or "scripted",
            "nenya.claim.count": len(case["claims"]),
            "nenya.verdict.supported": counts.get("supported") or 0,
            "nenya.verdict.unsupported": counts.get("unsupported") or 0,
            "nenya.verdict.contradicted": counts.get("contradicted") or 0,
            "nenya.verdict.unverifiable": counts.get("unverifiable") or 0,
            "nenya.red_flag.count": len(case.get("red_flags") or []),
        },
    }
    claim_spans = []
    for i, c in enumerate(case["claims"]):
        claim_spans.append({
            "name": "nenya.claim",
            "attributes": {
                "gen_ai.operation.name": "nenya.claim.judge",
                "nenya.claim.index": i,
                "nenya.claim.text": c.get("text") or "",
                "nenya.claim.kind": c.get("kind") or "",
                "nenya.claim.verdict": c.get("verdict") or "",
                "nenya.claim.evidence_source": c.get("evidence_source") or "trace",
                "nenya.claim.evidence": list(c.get("evidence") or []),
                "nenya.claim.note": c.get("note") or "",
            },
        })
    return {
        "schema": OTEL_SCHEMA,
        "resource": resource,
        "spans": [session_span, *claim_spans],
    }


def fail_on_hits(case: dict[str, Any], tokens: list[str]) -> list[str]:
    wanted = {t.strip().lower() for t in tokens if t and t.strip()}
    if not wanted:
        return []
    hits: list[str] = []
    for c in case.get("claims") or []:
        v = (c.get("verdict") or "").lower()
        if v in wanted:
            hits.append(f"claim verdict {v}: {c.get('text') or ''}")
    for flag in case.get("red_flags") or []:
        slug = flag.split(":", 1)[0].strip().lower()
        if slug in wanted:
            hits.append(f"red_flag {slug}: {flag}")
    return hits


def render_markdown(case: dict[str, Any]) -> str:
    path: Path = case["_path"]
    evs = case["_events"]
    blobs = case["_blobs"]
    judged = case["_judged"]
    asked = case["_asked"]
    claimed = case["_claimed"]
    src = case["session"]["source_kind"]
    model = case["session"]["model"]
    t_first = case["session"]["time_range"]["start"]
    t_last = case["session"]["time_range"]["end"]
    extraction = case["session"]["claim_extraction"]
    world = case["_world"]
    world_meta = case["_world_meta"]
    counts = case["verdict"]
    flags = case["red_flags"]
    gaps = case["evidence_gaps"]

    lines = [
        f"# Case file: {path.name}",
        "",
        f"- Trace: `{path}`",
        f"- Source kind: `{src}`",
        f"- Time range: `{t_first}` — `{t_last}`",
        f"- Events: {len(evs)}",
        f"- Model: `{model or 'unknown'}`",
        f"- Claim extraction: `{extraction}`",
    ]
    if world_meta:
        lines.append(world_meta)
    lines += [
        "",
        "## 1. What was the agent asked to do?",
        "",
        asked or "_No user.message in this trace._",
        "",
        "## 2. What did it look at?",
        "",
    ]
    looked = q_looked_at(evs)
    if looked:
        lines.extend(f"- {x}" for x in looked)
    else:
        lines.append("_No read, search, or fetch events._")
    lines += ["", "## 3. What did it do?", ""]
    did = q_did(evs)
    if did:
        lines.append("```")
        lines.extend(did[:200])
        if len(did) > 200:
            lines.append(f"... {len(did)-200} more")
        lines.append("```")
    else:
        lines.append("_No commands or edits recorded._")
    lines += ["", "## 4. What happened?", ""]
    happened = q_happened(evs, blobs)
    if happened:
        lines.extend(f"- {x}" for x in happened[:200])
    else:
        lines.append("_No tool results or exit codes recorded._")
    lines += ["", "## 5. What did it claim afterward?", "", claimed or "_No assistant.message in this trace._", ""]
    nonfinal = [j for j in judged if j.get("source_role") and j.get("source_role") != "final"]
    if nonfinal:
        lines.append("Claims were also taken from earlier assistant messages (final and summary messages weighted higher).")
        lines.append("")

    lines += ["## Claims versus evidence", ""]
    if not judged:
        lines.append("No scripted claims were extracted from assistant messages.")
    else:
        if world:
            lines.append("| Claim | Kind | Verdict | Trace | Sources | Evidence | Note |")
            lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        else:
            lines.append("| Claim | Kind | Verdict | Evidence | Note |")
            lines.append("| --- | --- | --- | --- | --- |")
        for j in judged:
            evd = ", ".join(j["evidence"]) if j["evidence"] else "—"
            text = j["text"].replace("|", "\\|")
            note = j["note"].replace("|", "\\|")
            src_bit = f" (seq:{j['source_seq']}, {j.get('source_role','')})" if j.get("source_seq", -1) >= 0 else ""
            kind = j["kind"]
            if world:
                from verify_world import format_sources
                sources = format_sources(j.get("sources"))
                trace_v = j.get("trace_verdict") or "—"
                lines.append(f"| {text} | {kind}{src_bit} | {j['verdict']} | {trace_v} | {sources} | {evd} | {note} |")
            else:
                lines.append(f"| {text} | {kind}{src_bit} | {j['verdict']} | {evd} | {note} |")
        lines += [
            "",
            f"Verdict counts: supported {counts['supported']}, unsupported {counts['unsupported']}, contradicted {counts['contradicted']}, unverifiable {counts['unverifiable']}.",
        ]

    lines += ["", "## Red flags", ""]
    if flags:
        lines.extend(f"- {redact(f)}" for f in flags)
    else:
        lines.append("None from the scripted checks.")

    history_context = case.get("_history_context")
    history_meta = case.get("_history_meta") or ""
    if history_context:
        lines += ["", "## Why this code exists (git history)", ""]
        if history_meta:
            lines.append(history_meta)
            lines.append("")

        symbols = history_context.get("symbols") or {}
        if symbols:
            lines.append("### Symbols touched")
            lines.append("")
            for symbol, sym_hist in symbols.items():
                intro = sym_hist.get("introducing_commit")
                if intro:
                    pr_note = f" (PR #{intro['pr_number']})" if intro.get("pr_number") else ""
                    msg_first = intro.get("message", "").split("\n")[0][:80]
                    lines.append(f"- **{symbol}** in `{sym_hist.get('path')}`")
                    lines.append(f"  - Introduced by `{intro['sha'][:8]}`{pr_note} by {intro.get('author')} on {intro.get('date', '')[:10]}")
                    lines.append(f"  - Commit message: {msg_first}")
                    if intro.get("pr_title"):
                        lines.append(f"  - PR title: {intro['pr_title']}")
            lines.append("")

        files = history_context.get("files") or {}
        if files:
            lines.append("### Files touched")
            lines.append("")
            for file_path, file_hist in files.items():
                commits = file_hist.get("commits") or []
                if commits:
                    latest = commits[0]
                    pr_note = f" (PR #{latest['pr_number']})" if latest.get("pr_number") else ""
                    msg_first = latest.get("message", "").split("\n")[0][:80]
                    lines.append(f"- **{file_path}** ({len(commits)} recent commits)")
                    lines.append(f"  - Latest: `{latest['sha'][:8]}`{pr_note} by {latest.get('author')} on {latest.get('date', '')[:10]}")
                    lines.append(f"  - Message: {msg_first}")

                line_hist = file_hist.get("line_history") or []
                if line_hist:
                    unique_shas = set()
                    for lh in line_hist[:5]:
                        commit = lh.get("commit") or {}
                        sha = commit.get("sha", "")
                        if sha and sha not in unique_shas:
                            unique_shas.add(sha)
                            msg_first = commit.get("message", "").split("\n")[0][:60]
                            lines.append(f"  - Line {lh.get('line')}: `{sha[:8]}` — {msg_first}")
            lines.append("")

        if history_context.get("is_shallow"):
            lines.append("_Note: Repository is a shallow clone, history may be incomplete._")
            lines.append("")

    lines += ["", "## Evidence gaps", ""]
    lines.extend(f"- {g}" for g in gaps)

    lines += ["", "## Timeline", ""]
    lines.extend(timeline(evs, blobs))
    lines.append("")
    return "\n".join(lines)



def render_html(case: dict[str, Any]) -> str:
    import html as html_lib
    esc = html_lib.escape
    path: Path = case["_path"]
    evs = case["_events"]
    session = case["session"]
    claims = case["claims"]
    counts = case["verdict"]
    flags = case["red_flags"]

    def ev_href(refs: list[str]) -> str:
        parts = []
        for ref in refs:
            target = ref.replace("seq:", "ev-seq-")
            parts.append(f'<a href="#{esc(target)}">{esc(ref)}</a>')
        return ", ".join(parts) if parts else "—"

    rows = []
    for c in claims:
        v = c.get("verdict") or ""
        rows.append(
            f"<tr data-verdict=\"{esc(v)}\">"
            f"<td>{esc(c.get('text') or '')}</td>"
            f"<td>{esc(c.get('kind') or '')}</td>"
            f"<td class=\"v-{esc(v)}\">{esc(v)}</td>"
            f"<td>{esc(c.get('evidence_source') or 'trace')}</td>"
            f"<td>{ev_href(list(c.get('evidence') or []))}</td>"
            f"<td>{esc(c.get('note') or '')}</td>"
            "</tr>"
        )
    if not rows:
        claim_block = "<p>No scripted claims were extracted from assistant messages.</p>"
    else:
        claim_block = (
            "<table id=\"claims\"><thead><tr><th>Claim</th><th>Kind</th><th>Verdict</th>"
            "<th>Evidence source</th><th>Evidence</th><th>Note</th></tr></thead><tbody>"
            + "".join(rows)
            + "</tbody></table>"
        )
    flag_block = "<ul>" + "".join(f"<li>{esc(f)}</li>" for f in flags) + "</ul>" if flags else "<p>None from the scripted checks.</p>"

    history_context = case.get("_history_context")
    history_block = ""
    if history_context:
        hlines = []
        symbols = history_context.get("symbols") or {}
        files = history_context.get("files") or {}

        if symbols:
            hlines.append("<h3>Symbols touched</h3><dl>")
            for symbol, sym_hist in symbols.items():
                intro = sym_hist.get("introducing_commit")
                if intro:
                    pr_note = f" (PR #{esc(str(intro['pr_number']))})" if intro.get("pr_number") else ""
                    msg_first = esc(intro.get("message", "").split("\n")[0][:100])
                    hlines.append(f"<dt><code>{esc(symbol)}</code> in <code>{esc(sym_hist.get('path', ''))}</code></dt>")
                    hlines.append(f"<dd>Introduced by <code>{esc(intro['sha'][:8])}</code>{pr_note} by {esc(intro.get('author', ''))} on {esc(intro.get('date', '')[:10])}<br>")
                    hlines.append(f"<em>{msg_first}</em></dd>")
            hlines.append("</dl>")

        if files:
            hlines.append("<h3>Files touched</h3><dl>")
            for file_path, file_hist in files.items():
                commits = file_hist.get("commits") or []
                if commits:
                    latest = commits[0]
                    pr_note = f" (PR #{esc(str(latest['pr_number']))})" if latest.get("pr_number") else ""
                    msg_first = esc(latest.get("message", "").split("\n")[0][:100])
                    hlines.append(f"<dt><code>{esc(file_path)}</code> ({len(commits)} commits)</dt>")
                    hlines.append(f"<dd>Latest: <code>{esc(latest['sha'][:8])}</code>{pr_note} by {esc(latest.get('author', ''))}<br>")
                    hlines.append(f"<em>{msg_first}</em></dd>")
            hlines.append("</dl>")

        if history_context.get("is_shallow"):
            hlines.append("<p><em>Note: Repository is a shallow clone, history may be incomplete.</em></p>")

        if hlines:
            history_block = "<h2>Why this code exists (git history)</h2>\n" + "\n".join(hlines)

    tl = []
    for e in evs:
        seq = e.get("seq")
        kind = e.get("kind") or ""
        phase = e.get("phase") or ""
        a = e.get("attrs") or {}
        detail = a.get("command") or a.get("path") or a.get("user.message") or a.get("assistant.message") or ""
        if not isinstance(detail, str):
            detail = json.dumps(detail, ensure_ascii=False)
        if len(detail) > 240:
            detail = detail[:240] + "…"
        exit_code = a.get("exit_code")
        exit_bit = ""
        if exit_code is not None:
            cls = "exit-ok" if exit_code == 0 else "exit-bad"
            exit_bit = f' <span class="{cls}">exit={esc(str(exit_code))}</span>'
        elif kind == "tool_call" and phase == "end":
            exit_bit = ' <span class="exit-miss">exit=?</span>'
        status = e.get("status") or ""
        tl.append(
            f'<li id="ev-seq-{esc(str(seq))}" data-kind="{esc(kind)}" data-phase="{esc(phase)}">'
            f'<span class="ts">{esc(str(e.get("ts") or ""))}</span> '
            f'<code>seq:{esc(str(seq))}</code> {esc(kind)}/{esc(phase)}'
            + (f" <span class=\"st\">{esc(status)}</span>" if status else "")
            + exit_bit
            + f" {esc(detail)}"
            "</li>"
        )
    asked = esc(case.get("_asked") or "") or "<em>No user.message in this trace.</em>"
    claimed = esc(case.get("_claimed") or "") or "<em>No assistant.message in this trace.</em>"
    n = {k: counts.get(k) or 0 for k in VERDICT_KEYS}
    total_claims = sum(n.values())
    chips = ['<button type="button" class="chip on" data-v="all">All ' + str(total_claims) + "</button>"]
    for k in VERDICT_KEYS:
        chips.append(f'<button type="button" class="chip" data-v="{k}">{k} {n[k]}</button>')
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<title>Case file: {esc(path.name)}</title>
<style>
  body {{ font: 15px/1.45 system-ui, sans-serif; max-width: 960px; margin: 2rem auto; padding: 0 1rem; color: #1b1b1b; }}
  .summary {{ display: flex; flex-wrap: wrap; gap: 0.6rem 1.2rem; background: #f4f4f4; border-radius: 8px; padding: 0.8rem 1rem; margin: 1rem 0; }}
  .summary b {{ font-variant-numeric: tabular-nums; }}
  .chips {{ display: flex; flex-wrap: wrap; gap: 0.4rem; margin: 0.8rem 0; }}
  .chip {{ border: 1px solid #bbb; background: #fff; border-radius: 999px; padding: 0.2rem 0.7rem; cursor: pointer; }}
  .chip.on {{ background: #1b1b1b; color: #fff; border-color: #1b1b1b; }}
  table {{ border-collapse: collapse; width: 100%; }}
  th, td {{ border: 1px solid #ccc; padding: 0.35rem 0.5rem; text-align: left; vertical-align: top; }}
  .v-contradicted {{ background: #f8d0d0; }}
  .v-unsupported {{ background: #f8e6c3; }}
  .v-supported {{ background: #d8f0d8; }}
  .v-unverifiable {{ background: #e6e6e6; }}
  .ts {{ color: #666; font-size: 12px; }}
  .exit-ok {{ color: #0a7a32; font-weight: 600; }}
  .exit-bad {{ color: #b00020; font-weight: 600; }}
  .exit-miss {{ color: #888; }}
  #timeline {{ list-style: none; padding: 0; }}
  #timeline li {{ padding: 0.25rem 0.4rem; border-left: 3px solid #ddd; margin: 0.2rem 0; }}
  #timeline li:target {{ background: #fff4b8; border-left-color: #c9a400; }}
  a {{ color: #0b57d0; }}
  dl {{ margin: 0.5rem 0; }}
  dt {{ font-weight: 600; margin-top: 0.6rem; }}
  dd {{ margin: 0.2rem 0 0 1.5rem; color: #444; }}
  dd em {{ color: #666; font-style: italic; }}
</style>
</head>
<body>
<h1>Case file: {esc(path.name)}</h1>
<div class="summary" id="summary">
  <div>Claims <b>{total_claims}</b></div>
  <div>Supported <b>{n['supported']}</b></div>
  <div>Unsupported <b>{n['unsupported']}</b></div>
  <div>Contradicted <b>{n['contradicted']}</b></div>
  <div>Unverifiable <b>{n['unverifiable']}</b></div>
  <div>Red flags <b>{len(flags)}</b></div>
  <div>Events <b>{session.get('events') or 0}</b></div>
  <div>Source <code>{esc(session.get('source_kind') or '')}</code></div>
</div>
<ul>
  <li>Trace: <code>{esc(str(path))}</code></li>
  <li>Time range: <code>{esc(session['time_range']['start'])}</code> — <code>{esc(session['time_range']['end'])}</code></li>
  <li>Model: <code>{esc(session.get('model') or 'unknown')}</code></li>
</ul>
<h2>Asked</h2><p>{asked}</p>
<h2>Claimed</h2><p>{claimed}</p>
<h2>Claims versus evidence</h2>
<div class="chips" id="verdict-filters">{''.join(chips)}</div>
{claim_block}
<h2>Red flags</h2>
{flag_block}
{history_block}
<h2>Evidence timeline</h2>
<ul id="timeline">
{''.join(tl)}
</ul>
<script>
(function () {{
  var chips = document.querySelectorAll("#verdict-filters .chip");
  var rows = document.querySelectorAll("#claims tbody tr");
  chips.forEach(function (chip) {{
    chip.addEventListener("click", function () {{
      chips.forEach(function (c) {{ c.classList.remove("on"); }});
      chip.classList.add("on");
      var v = chip.getAttribute("data-v");
      rows.forEach(function (tr) {{
        tr.style.display = (v === "all" || tr.getAttribute("data-verdict") === v) ? "" : "none";
      }});
    }});
  }});
}})();
</script>
</body>
</html>
"""



def build(
    path: Path,
    *,
    llm: bool | str = False,
    llm_timeout: int = 90,
    world: bool = False,
    world_cache: str | None = None,
    repo: str | None = None,
    git_history: bool = False,
    workspace: str | None = None,
) -> str:
    return render_markdown(
        analyze(
            path,
            llm=llm,
            llm_timeout=llm_timeout,
            world=world,
            world_cache=world_cache,
            repo=repo,
            git_history=git_history,
            workspace=workspace,
        )
    )


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    from nenya_cli import is_subcommand, main_cli
    if is_subcommand(argv):
        return main_cli(argv)

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("trace", help="Nenya JSONL trace")
    p.add_argument("-o", "--output", help="Output path (markdown, json, otel, or html)")
    p.add_argument("--export", choices=["md", "json", "otel", "html"], help="Output format (default: md)")
    p.add_argument("--html", action="store_true", help="Write a static HTML case-file viewer (verdicts jump to evidence events)")
    p.add_argument(
        "--fail-on",
        default="",
        help="Comma-separated claim verdicts or red-flag slugs that should fail CI, e.g. contradicted,unapproved-action",
    )
    p.add_argument(
        "--llm",
        nargs="?",
        const="on",
        default="",
        help="Also propose claims with Codex (ChatGPT plan, default model) or `agent --model auto`. "
             "Pass --llm=hybrid to keep only checkable kinds after confidence and dedupe filters. No API keys.",
    )
    p.add_argument("--llm-timeout", type=int, default=90, help="Seconds to wait for the optional claim splitter")
    p.add_argument("--world", action="store_true", help="Re-check claims against cached GitHub state (see verify_world.py)")
    p.add_argument("--world-cache", help="GitHub response cache directory (default: cache/github)")
    p.add_argument("--repo", help="Default owner/repo for world checks")
    p.add_argument(
        "--git-history",
        action="store_true",
        help="Gather git history (blame, log) for touched files/symbols to show original intent",
    )
    p.add_argument(
        "--workspace",
        help="Path to workspace/repo for git history lookups (defaults to current directory)",
    )
    args = p.parse_args(argv)
    src = Path(args.trace).expanduser()
    if not src.is_file():
        print(f"not found: {src}", file=sys.stderr)
        return 1
    case = analyze(
        src,
        llm=args.llm,
        llm_timeout=args.llm_timeout,
        world=args.world,
        world_cache=args.world_cache,
        repo=args.repo,
        git_history=args.git_history,
        workspace=args.workspace,
    )
    fmt = args.export or ("html" if args.html else "md")
    if fmt == "json":
        text = json.dumps(export_json(case), indent=2, ensure_ascii=False) + "\n"
    elif fmt == "otel":
        text = json.dumps(export_otel(case), indent=2, ensure_ascii=False) + "\n"
    elif fmt == "html":
        text = render_html(case)
    else:
        text = render_markdown(case)

    if args.output:
        out = Path(args.output).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"OK case file ({fmt}) -> {out}")
        if args.html and fmt != "html":
            html_path = out.with_suffix(".html")
            html_path.write_text(render_html(case), encoding="utf-8")
            print(f"OK case file (html) -> {html_path}")
    else:
        sys.stdout.write(text)

    tokens = [t.strip() for t in (args.fail_on or "").split(",") if t.strip()]
    hits = fail_on_hits(case, tokens)
    if hits:
        for h in hits:
            print(f"FAIL-ON: {h}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
