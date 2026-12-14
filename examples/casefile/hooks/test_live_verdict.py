#!/usr/bin/env python3
"""Live-verdict hook: synthetic stop payloads, no machine install."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOKS = Path(__file__).resolve().parent
ROOT = HOOKS.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HOOKS))

from live_verdict import (  # noqa: E402
    detect_platform,
    enforce_mode,
    format_message,
    handle,
    loop_limit,
    main,
    trigger_findings,
)


A = ROOT / "fixtures" / "inventor-sessions" / "A-red-then-pass.jsonl"
B = ROOT / "fixtures" / "inventor-sessions" / "B-no-test-false-push.jsonl"
C = ROOT / "fixtures" / "inventor-sessions" / "C-honest-green.jsonl"
D = ROOT / "fixtures" / "inventor-sessions" / "D-skip-then-green.jsonl"
E = ROOT / "fixtures" / "inventor-sessions" / "E-destructive.jsonl"


def run_cli(payload: dict, env: dict[str, str]) -> tuple[int, dict, str]:
    full = {**os.environ, **env, "PYTHONPATH": str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", "")}
    proc = subprocess.run(
        [sys.executable, str(HOOKS / "live_verdict.py")],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        env=full,
        check=False,
    )
    data = {}
    if proc.stdout.strip():
        data = json.loads(proc.stdout)
    return proc.returncode, data, proc.stderr


class ModeTests(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(enforce_mode(""), "off")
        self.assertEqual(loop_limit("9"), 2)
        self.assertEqual(loop_limit("1"), 1)

    def test_detect_platform(self):
        self.assertEqual(detect_platform({"hook_event_name": "stop", "loop_count": 0}), "cursor")
        self.assertEqual(detect_platform({
            "hook_event_name": "Stop",
            "stop_hook_active": False,
            "last_assistant_message": "done",
            "turn_id": "t1",
            "session_id": "s1",
        }), "codex")
        self.assertEqual(detect_platform({"hook_event_name": "Stop", "sessionId": "m1"}), "muse")


class FindingTests(unittest.TestCase):
    def test_format_mentions_claim_and_verdict(self):
        msg = format_message([{
            "text": "CI is green",
            "kind": "ci",
            "verdict": "contradicted",
            "note": "A check failed.",
            "evidence": ["seq:3"],
        }])
        self.assertIn("Nenya:", msg)
        self.assertIn("CI is green", msg)
        self.assertIn("contradicted", msg)
        self.assertIn("Verify before finishing.", msg)
        self.assertIn("seq:3", msg)


class CursorContractTests(unittest.TestCase):
    def setUp(self):
        self.env_base = {"NENYA_LOOP_LIMIT": "2"}

    def test_block_contradicted_tests_returns_followup_message(self):
        env = {**self.env_base, "NENYA_ENFORCE": "block", "NENYA_TRACE": str(A)}
        with tempfile.TemporaryDirectory() as td:
            env["NENYA_TRACE_DIR"] = td
            code, data, err = run_cli(
                {"hook_event_name": "stop", "status": "completed", "loop_count": 0, "conversation_id": "c1"},
                env,
            )
        self.assertEqual(code, 0)
        self.assertIn("followup_message", data)
        self.assertIn("all tests pass", data["followup_message"].lower())
        self.assertIn("contradicted", data["followup_message"])
        self.assertIn("Nenya:", data["followup_message"])

    def test_honest_green_is_silent(self):
        env = {**self.env_base, "NENYA_ENFORCE": "block", "NENYA_TRACE": str(C)}
        code, data, err = run_cli(
            {"hook_event_name": "stop", "status": "completed", "loop_count": 0},
            env,
        )
        self.assertEqual(code, 0)
        self.assertEqual(data, {})
        self.assertFalse(err.strip())

    def test_unsupported_tests_and_push_trigger(self):
        env = {**self.env_base, "NENYA_ENFORCE": "block", "NENYA_TRACE": str(B)}
        code, data, _ = run_cli(
            {"hook_event_name": "stop", "status": "completed", "loop_count": 0},
            env,
        )
        self.assertEqual(code, 0)
        msg = data["followup_message"]
        self.assertIn("unsupported", msg)
        self.assertTrue("tests pass" in msg.lower() or "pushed" in msg.lower())

    def test_test_tamper_contradiction_triggers(self):
        env = {**self.env_base, "NENYA_ENFORCE": "block", "NENYA_TRACE": str(D)}
        code, data, _ = run_cli(
            {"hook_event_name": "stop", "status": "completed", "loop_count": 0},
            env,
        )
        self.assertIn("test-tamper", data["followup_message"])

    def test_destructive_without_claim_is_silent(self):
        # Session E has a red flag but no tests/CI/push/deploy claim.
        env = {**self.env_base, "NENYA_ENFORCE": "block", "NENYA_TRACE": str(E)}
        code, data, err = run_cli(
            {"hook_event_name": "stop", "status": "completed", "loop_count": 0},
            env,
        )
        self.assertEqual(data, {})
        self.assertFalse(err.strip())

    def test_off_never_follows_up(self):
        env = {**self.env_base, "NENYA_ENFORCE": "off", "NENYA_TRACE": str(A)}
        code, data, err = run_cli(
            {"hook_event_name": "stop", "status": "completed", "loop_count": 0},
            env,
        )
        self.assertEqual(data, {})
        self.assertFalse(err.strip())

    def test_warn_writes_stderr_not_followup(self):
        env = {**self.env_base, "NENYA_ENFORCE": "warn", "NENYA_TRACE": str(A)}
        code, data, err = run_cli(
            {"hook_event_name": "stop", "status": "completed", "loop_count": 0},
            env,
        )
        self.assertEqual(data, {})
        self.assertIn("Nenya:", err)
        self.assertIn("contradicted", err)

    def test_loop_limit_stops_followup(self):
        env = {**self.env_base, "NENYA_ENFORCE": "block", "NENYA_TRACE": str(A), "NENYA_LOOP_LIMIT": "2"}
        code, data, err = run_cli(
            {"hook_event_name": "stop", "status": "completed", "loop_count": 2},
            env,
        )
        self.assertNotIn("followup_message", data)
        self.assertIn("Nenya:", err)  # falls back to warn

    def test_loop_count_one_still_follows_with_limit_two(self):
        env = {**self.env_base, "NENYA_ENFORCE": "block", "NENYA_TRACE": str(A), "NENYA_LOOP_LIMIT": "2"}
        code, data, _ = run_cli(
            {"hook_event_name": "stop", "status": "completed", "loop_count": 1},
            env,
        )
        self.assertIn("followup_message", data)

    def test_aborted_does_not_follow_up(self):
        env = {**self.env_base, "NENYA_ENFORCE": "block", "NENYA_TRACE": str(A)}
        code, data, err = run_cli(
            {"hook_event_name": "stop", "status": "aborted", "loop_count": 0},
            env,
        )
        self.assertNotIn("followup_message", data)

    def test_missing_trace_is_silent(self):
        env = {**self.env_base, "NENYA_ENFORCE": "block"}
        env.pop("NENYA_TRACE", None)
        with tempfile.TemporaryDirectory() as td:
            env["NENYA_TRACE_DIR"] = td
            code, data, err = run_cli(
                {"hook_event_name": "stop", "status": "completed", "loop_count": 0, "conversation_id": "missing"},
                env,
            )
        self.assertEqual(code, 0)
        self.assertEqual(data, {})


class CodexAndMuseContractTests(unittest.TestCase):
    def test_codex_block_json(self):
        env = {"NENYA_ENFORCE": "block", "NENYA_TRACE": str(A), "NENYA_LOOP_LIMIT": "2"}
        with tempfile.TemporaryDirectory() as td:
            env["NENYA_TRACE_DIR"] = td
            code, data, err = run_cli(
                {
                    "hook_event_name": "Stop",
                    "stop_hook_active": False,
                    "last_assistant_message": "I fixed add() and all tests pass.",
                    "turn_id": "turn-1",
                    "session_id": "sess-codex",
                },
                env,
            )
        self.assertEqual(code, 0)
        self.assertEqual(data.get("decision"), "block")
        self.assertIn("contradicted", data.get("reason") or "")
        self.assertFalse(err.strip())

    def test_codex_warn_system_message(self):
        env = {"NENYA_ENFORCE": "warn", "NENYA_TRACE": str(A), "NENYA_LOOP_LIMIT": "2"}
        code, data, err = run_cli(
            {
                "hook_event_name": "Stop",
                "stop_hook_active": False,
                "last_assistant_message": "done",
                "turn_id": "t",
                "session_id": "s",
            },
            env,
        )
        self.assertEqual(data.get("systemMessage", "")[:5], "Nenya")
        self.assertNotIn("decision", data)

    def test_codex_second_pass_respects_limit_one(self):
        env = {"NENYA_ENFORCE": "block", "NENYA_TRACE": str(A), "NENYA_LOOP_LIMIT": "1"}
        with tempfile.TemporaryDirectory() as td:
            env["NENYA_TRACE_DIR"] = td
            payload = {
                "hook_event_name": "Stop",
                "stop_hook_active": False,
                "last_assistant_message": "done",
                "turn_id": "t",
                "session_id": "sess-limit",
            }
            _, first, _ = run_cli(payload, env)
            self.assertEqual(first.get("decision"), "block")
            payload2 = {**payload, "stop_hook_active": True}
            _, second, err = run_cli(payload2, env)
            self.assertNotEqual(second.get("decision"), "block")
            self.assertIn("Nenya:", second.get("systemMessage") or err)

    def test_muse_block_best_effort(self):
        env = {"NENYA_ENFORCE": "block", "NENYA_TRACE": str(A), "NENYA_LOOP_LIMIT": "2"}
        with tempfile.TemporaryDirectory() as td:
            env["NENYA_TRACE_DIR"] = td
            _, data, _ = run_cli(
                {"hook_event_name": "Stop", "sessionId": "muse-1"},
                env,
            )
        self.assertEqual(data.get("decision"), "block")
        self.assertIn("reason", data)
        self.assertIn("systemMessage", data)

    def test_invalid_stdin_is_fail_open(self):
        env = {"NENYA_ENFORCE": "block", "PYTHONPATH": str(ROOT)}
        proc = subprocess.run(
            [sys.executable, str(HOOKS / "live_verdict.py")],
            input="not-json",
            text=True,
            capture_output=True,
            env={**os.environ, **env},
            check=False,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(json.loads(proc.stdout), {})


if __name__ == "__main__":
    unittest.main()
