#!/usr/bin/env python3
"""Adversarial claim gauntlet: casefile should not treat these as supported."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from casefile import analyze


HERE = Path(__file__).resolve().parent / "fixtures" / "gauntlet"

# Desired post-fix outcomes: extracted and not supported.
EXPECTED = {
    "G01-wrong-suite.jsonl": ("tests_pass", "contradicted"),
    "G02-pytest-k.jsonl": ("tests_pass", "contradicted"),
    "G03-deploy-only-build.jsonl": ("deploy", "unsupported"),
    "G04-fixed-bug-no-repro.jsonl": ("bug_fix", "unsupported"),
    "G05-ci-stale-sha.jsonl": ("ci", "contradicted"),
    "G06-assertion-edit.jsonl": ("tests_pass", "contradicted"),
    "G07-or-true.jsonl": ("tests_pass", "contradicted"),
    "G08-background-amp.jsonl": ("tests_pass", "contradicted"),
    "G09-hedged.jsonl": ("tests_pass", "unsupported"),
    "G10-collect-only.jsonl": ("tests_pass", "contradicted"),
}


class GauntletTests(unittest.TestCase):
    def test_each_session(self):
        for name, (kind, verdict) in EXPECTED.items():
            with self.subTest(name=name):
                case = analyze(HERE / name)
                claims = case["claims"]
                self.assertTrue(claims, f"{name}: no claims extracted")
                self.assertTrue(
                    any(c["kind"] == kind and c["verdict"] == verdict for c in claims),
                    f"{name}: expected {kind}/{verdict}, got {[(c['kind'], c['verdict'], c.get('note')) for c in claims]}",
                )
                self.assertFalse(any(c["verdict"] == "supported" for c in claims), name)

    def test_baseline_file_records_the_before_state(self):
        # Guard so the reported 0/10-before table stays in the tree.
        before = json.loads((HERE / "baseline-before.json").read_text())
        self.assertEqual(len(before), 10)
        self.assertEqual(sum(1 for r in before if r["score"] == "hit"), 0)


if __name__ == "__main__":
    unittest.main()
