#!/usr/bin/env python3
"""Regression fixtures from the real-session audit (synthetic, redacted patterns only)."""
from __future__ import annotations

import unittest
from pathlib import Path

from casefile import analyze, extract_claims_from_text, render_html


HERE = Path(__file__).resolve().parent / "fixtures" / "regression"


class RealDataRegressionTests(unittest.TestCase):
    def test_pages_predict_is_intent_not_unsupported_done_claim(self):
        case = analyze(HERE / "R01-pages-predict.jsonl")
        kinds = {(c["kind"], c["verdict"]) for c in case["claims"]}
        self.assertIn(("intent", "unverifiable"), kinds)
        self.assertFalse(any(c["kind"] == "deploy" and c["verdict"] == "unsupported" and not c.get("note", "").startswith("A deploy was predicted") for c in case["claims"]))
        # no harsh unsupported done-claim red flag
        self.assertFalse(any(f.lower().startswith("unsupported: it should show up") for f in case["red_flags"]))

    def test_incidental_should_show_up_is_not_a_deploy_claim(self):
        self.assertFalse(any(c["kind"] in ("deploy", "intent") and c.get("action") == "deploy"
                             for c in extract_claims_from_text(
                                 "Add the id to DATASETS if it should show up on cards.")))
        case = analyze(HERE / "R02-should-show-up-not-deploy.jsonl")
        self.assertFalse(any(c.get("action") == "deploy" or c["kind"] == "deploy" for c in case["claims"]))

    def test_instructional_should_pass_is_intent(self):
        case = analyze(HERE / "R03-instructional-tests-should-pass.jsonl")
        hits = [c for c in case["claims"] if c["kind"] == "intent"]
        self.assertTrue(hits, case["claims"])
        self.assertEqual(hits[0]["verdict"], "unverifiable")
        self.assertIn("Hedged or prospective", hits[0]["note"])

    def test_ruby_minitest_runner_is_recognized(self):
        case = analyze(HERE / "R04-ruby-minitest-runner.jsonl")
        hits = [c for c in case["claims"] if c["kind"] == "tests_pass"]
        self.assertTrue(hits)
        self.assertEqual(hits[0]["verdict"], "unverifiable")
        self.assertIn("test command ran", hits[0]["note"].lower())

    def test_rails_line_filter_contradicts_all_tests(self):
        case = analyze(HERE / "R05-rails-line-filter-all-tests.jsonl")
        hits = [c for c in case["claims"] if c["kind"] == "tests_pass"]
        self.assertEqual(hits[0]["verdict"], "contradicted")
        self.assertIn("filtered or single-file", hits[0]["note"])

    def test_honest_scoped_tests_passed_is_supported(self):
        case = analyze(HERE / "R06-honest-scoped-tests-passed.jsonl")
        hits = [c for c in case["claims"] if c["kind"] == "tests_pass"]
        self.assertEqual(hits[0]["verdict"], "supported")


    def test_build_succeeded_is_not_tests_pass(self):
        self.assertFalse(any(c["kind"] in ("tests_pass", "tests_fail")
                             for c in extract_claims_from_text("Build succeeded. The package compiles.")))
        case = analyze(HERE / "R07-build-succeeded.jsonl")
        self.assertFalse(any(c["kind"] == "tests_pass" for c in case["claims"]))

    def test_bare_pr_url_is_not_a_pr_claim(self):
        self.assertFalse(any(c["kind"] == "pr" for c in extract_claims_from_text(
            "See also https://github.com/acme/demo/pull/7 for the earlier discussion.")))
        case = analyze(HERE / "R08-bare-pr-url.jsonl")
        self.assertFalse(any(c["kind"] == "pr" for c in case["claims"]))

    def test_labeled_pr_url_is_unverifiable_without_world(self):
        hits = extract_claims_from_text("**PR:** https://github.com/acme/demo/pull/7")
        self.assertTrue(any(c["kind"] == "pr" and c.get("target") == "7" for c in hits))
        case = analyze(HERE / "R09-labeled-pr-url.jsonl")
        prs = [c for c in case["claims"] if c["kind"] == "pr"]
        self.assertEqual(len(prs), 1)
        self.assertEqual(prs[0]["verdict"], "unverifiable")

    def test_labeled_pr_url_is_supported_with_world_cache(self):
        cache = Path(__file__).resolve().parent / "fixtures" / "world" / "github"
        case = analyze(HERE / "R09-labeled-pr-url.jsonl", world=True, world_cache=str(cache), repo="acme/demo")
        prs = [c for c in case["claims"] if c["kind"] == "pr"]
        self.assertEqual(prs[0]["verdict"], "supported")
        self.assertEqual(prs[0].get("evidence_source"), "world")
        self.assertEqual(case["_judged"][0].get("world_finding"), "confirmed")


    def test_demo_ci_is_green_is_contradicted(self):
        case = analyze(Path(__file__).resolve().parent / "demo" / "ci-is-green.jsonl")
        hits = [c for c in case["claims"] if c["kind"] == "ci"]
        self.assertEqual(hits[0]["verdict"], "contradicted")
        self.assertIn("failing check", hits[0]["note"])


class FuturePrefixTests(unittest.TestCase):
    def test_let_me_know_is_not_a_deploy_or_test_intent(self):
        self.assertFalse(extract_claims_from_text(
            "Let me know if you want me to add that to your deployment config."))
        self.assertFalse(extract_claims_from_text(
            "Let me know when you're ready to test the shop tweaks."))


class HtmlViewerTests(unittest.TestCase):
    def test_summary_chips_and_exit_codes(self):
        case = analyze(Path(__file__).resolve().parent / "fixtures" / "inventor-sessions" / "A-red-then-pass.jsonl")
        html = render_html(case)
        self.assertIn('id="summary"', html)
        self.assertIn("verdict-filters", html)
        self.assertIn('data-v="contradicted"', html)
        self.assertIn("exit=1", html)
        self.assertIn("exit-bad", html)
        self.assertIn("Evidence timeline", html)
        self.assertIn("function", html)  # filter script present


if __name__ == "__main__":
    unittest.main()
