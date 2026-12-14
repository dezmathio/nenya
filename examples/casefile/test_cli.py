#!/usr/bin/env python3
"""CLI entrypoint, source-tool auto-detect, and hybrid splitter filters."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from casefile import (
    analyze,
    extract_claims_from_text,
    filter_hybrid_claims,
    main as casefile_main,
    parse_llm_mode,
)
from nenya_cli import detect_source_tool, main_cli


HERE = Path(__file__).resolve().parent


class DetectSourceTests(unittest.TestCase):
    def test_detects_known_fixtures(self):
        cases = {
            HERE / "fixtures" / "claude_synthetic.jsonl": "claude",
            HERE / "fixtures" / "codex_synthetic_rollout.jsonl": "codex",
            HERE / "fixtures" / "codingsh" / "session_synthetic.jsonl": "codingsh",
            HERE / "fixtures" / "codingsh" / "session_synthetic.json": "codingsh",
            HERE / "fixtures" / "muse" / "session_synthetic.jsonl": "muse",
            HERE / "fixtures" / "muse" / "export_synthetic.json": "muse",
            HERE / "fixtures" / "otel" / "session_synthetic.json": "otel",
            HERE / "fixtures" / "otel" / "session_synthetic.jsonl": "otel",
            HERE / "fixtures" / "agent-strace" / "demo-session": "agentstrace",
            HERE / "fixtures" / "inventor-sessions" / "C-honest-green.jsonl": "nenya",
        }
        for path, tool in cases.items():
            with self.subTest(path=str(path.relative_to(HERE)), tool=tool):
                self.assertEqual(detect_source_tool(path), tool)


class HybridFilterTests(unittest.TestCase):
    def test_parse_llm_mode(self):
        self.assertEqual(parse_llm_mode(True), "on")
        self.assertEqual(parse_llm_mode("hybrid"), "hybrid")
        self.assertEqual(parse_llm_mode(""), "off")
        self.assertEqual(parse_llm_mode(False), "off")

    def test_hybrid_keeps_checkable_kinds_and_drops_noise(self):
        scripted = [{"kind": "tests_pass", "action": "tests", "text": "All tests pass", "target": "", "intent": False}]
        proposed = [
            {"kind": "tests_pass", "action": "tests", "text": "All tests pass (12)", "target": "", "intent": False, "confidence": 0.95},
            {"kind": "push", "action": "push", "text": "I've pushed to origin", "target": "", "intent": False, "confidence": 0.9},
            {"kind": "intent", "action": "edit", "text": "I'll look at the file", "target": "", "intent": True, "confidence": 0.9},
            {"kind": "edit", "action": "edit", "text": "updated foo.py", "target": "foo.py", "intent": False, "confidence": 0.9},
            {"kind": "ran", "action": "ran", "text": "The viewer is running", "target": "", "intent": False, "confidence": 0.9},
            {"kind": "ci", "action": "ci", "text": "maybe CI is green?", "target": "", "intent": False, "confidence": 0.2},
            {"kind": "pr", "action": "pr", "text": "opened PR #7", "target": "7", "intent": False, "confidence": 0.85},
        ]
        kept = filter_hybrid_claims(scripted, proposed)
        kinds = {c["kind"] for c in kept}
        self.assertEqual(kinds, {"push", "pr"})
        self.assertFalse(any(c["kind"] == "tests_pass" for c in kept))  # deduped against scripted
        self.assertFalse(any(c["kind"] in {"intent", "edit", "ran"} for c in kept))
        self.assertFalse(any(c["kind"] == "ci" for c in kept))


class CliTests(unittest.TestCase):
    def test_legacy_trace_still_works(self):
        src = HERE / "fixtures" / "inventor-sessions" / "C-honest-green.jsonl"
        rc = casefile_main([str(src)])
        self.assertEqual(rc, 0)

    def test_check_and_html_and_export_subcommands(self):
        src = HERE / "fixtures" / "inventor-sessions" / "C-honest-green.jsonl"
        with tempfile.TemporaryDirectory() as td:
            md = Path(td) / "c.md"
            html = Path(td) / "c.html"
            js = Path(td) / "c.json"
            self.assertEqual(main_cli(["check", str(src), "-o", str(md)]), 0)
            self.assertIn("All tests pass", md.read_text())
            self.assertEqual(main_cli(["html", str(src), "-o", str(html)]), 0)
            self.assertIn("id=\"summary\"", html.read_text())
            self.assertEqual(main_cli(["export", str(src), "--format", "json", "-o", str(js)]), 0)
            data = json.loads(js.read_text())
            self.assertEqual(data["schema"], "nenya.casefile.export/v1")

    def test_import_auto_roundtrip(self):
        src = HERE / "fixtures" / "codingsh" / "session_synthetic.jsonl"
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "out.jsonl"
            rc = main_cli(["import", "auto", str(src), "-o", str(out)])
            self.assertEqual(rc, 0)
            self.assertTrue(out.is_file())
            first = json.loads(out.read_text().splitlines()[0])
            self.assertIn(first.get("kind"), {"run", "session"})  # nenya event
            self.assertTrue("seq" in first or first.get("kind"))

    def test_import_nenya_is_a_copy(self):
        src = HERE / "fixtures" / "inventor-sessions" / "C-honest-green.jsonl"
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "copy.jsonl"
            self.assertEqual(main_cli(["import", "auto", str(src), "-o", str(out)]), 0)
            self.assertEqual(out.read_text(), src.read_text())


if __name__ == "__main__":
    unittest.main()
