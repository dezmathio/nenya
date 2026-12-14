#!/usr/bin/env python3
"""Tests for git-history intent context feature.

Creates small fixture repos to test:
- Basic blame/log parsing
- PR number extraction from commit messages
- Agent "fixing" a deliberate workaround
- Agent claiming dead code that was added recently
- No-git and shallow-clone fallbacks
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from git_history import (
    CommitInfo,
    HistoryContext,
    gather_history_context,
    get_commit_info,
    get_file_commits,
    get_line_blame,
    get_range_blame,
    get_symbol_history,
    is_git_repo,
    is_shallow_clone,
    parse_commit,
    find_symbol_definition,
    _extract_pr_from_message,
    format_commit_summary,
    format_why_this_code_exists,
    summarize_intent_from_history,
)


def _git(repo_path: str, *args: str) -> str:
    """Run a git command in the given repo."""
    result = subprocess.run(
        ["git", "-C", repo_path, *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def _create_test_repo(tmp_dir: Path) -> Path:
    """Create a test repo with meaningful commit history."""
    repo = tmp_dir / "test-repo"
    repo.mkdir()

    _git(str(repo), "init")
    _git(str(repo), "config", "user.email", "test@example.com")
    _git(str(repo), "config", "user.name", "Test Author")

    (repo / "calc.py").write_text("""\
def add(a, b):
    return a + b

def multiply(a, b):
    return a * b
""")
    _git(str(repo), "add", "calc.py")
    _git(str(repo), "commit", "-m", "Initial: add basic math functions")

    (repo / "calc.py").write_text("""\
def add(a, b):
    return a + b

def multiply(a, b):
    return a * b

def default_radius():
    # WORKAROUND: Use 10 instead of user setting due to race condition in settings load.
    # See issue #42 for details. Remove once settings are loaded synchronously.
    return 10
""")
    _git(str(repo), "add", "calc.py")
    _git(str(repo), "commit", "-m", "Add default_radius workaround for race condition (#42)\n\nThis is a deliberate workaround, not a bug.")

    (repo / "utils.py").write_text("""\
def format_distance(miles):
    return f"{miles} mi"
""")
    _git(str(repo), "add", "utils.py")
    _git(str(repo), "commit", "-m", "Merge pull request #55 from feature/distance-format\n\nAdd distance formatting utility")

    (repo / "calc.py").write_text("""\
def add(a, b):
    return a + b

def multiply(a, b):
    return a * b

def default_radius():
    # WORKAROUND: Use 10 instead of user setting due to race condition in settings load.
    # See issue #42 for details. Remove once settings are loaded synchronously.
    return 10

def is_within_radius(point, center, radius=None):
    # Recently added for the chip click feature - DO NOT REMOVE
    if radius is None:
        radius = default_radius()
    return distance(point, center) <= radius
""")
    _git(str(repo), "add", "calc.py")
    _git(str(repo), "commit", "-m", "Add is_within_radius for chip clicks (#60)\n\nFixes JIRA-123")

    return repo


class TestPRExtraction(unittest.TestCase):
    def test_merge_commit(self):
        msg = "Merge pull request #55 from feature/distance-format\n\nAdd distance formatting utility"
        pr_num, pr_title = _extract_pr_from_message(msg)
        self.assertEqual(pr_num, "55")
        self.assertEqual(pr_title, "Add distance formatting utility")

    def test_squash_merge(self):
        msg = "Add is_within_radius for chip clicks (#60)"
        pr_num, pr_title = _extract_pr_from_message(msg)
        self.assertEqual(pr_num, "60")
        self.assertEqual(pr_title, "Add is_within_radius for chip clicks")

    def test_trailer_reference(self):
        msg = "Fix the bug\n\nFixes #42"
        pr_num, pr_title = _extract_pr_from_message(msg)
        self.assertEqual(pr_num, "42")
        self.assertEqual(pr_title, "Fix the bug")

    def test_no_pr(self):
        msg = "Just a regular commit"
        pr_num, pr_title = _extract_pr_from_message(msg)
        self.assertIsNone(pr_num)
        self.assertIsNone(pr_title)


class TestParseCommit(unittest.TestCase):
    def test_basic_parse(self):
        raw = "abc1234567890\nJohn Doe\n2024-01-15T10:30:00+00:00\nFix the bug (#42)"
        commit = parse_commit(raw)
        self.assertIsNotNone(commit)
        self.assertEqual(commit.sha, "abc1234567890")
        self.assertEqual(commit.author, "John Doe")
        self.assertEqual(commit.author_date, "2024-01-15T10:30:00+00:00")
        self.assertEqual(commit.message, "Fix the bug (#42)")
        self.assertEqual(commit.pr_number, "42")

    def test_multiline_message(self):
        raw = "def4567890123\nJane Smith\n2024-02-20T14:00:00Z\nMerge pull request #100 from feature\n\nAdd new feature"
        commit = parse_commit(raw)
        self.assertEqual(commit.pr_number, "100")
        self.assertEqual(commit.pr_title, "Add new feature")


class TestGitRepoDetection(unittest.TestCase):
    def test_is_git_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            self.assertFalse(is_git_repo(str(repo)))
            _git(str(repo), "init")
            self.assertTrue(is_git_repo(str(repo)))

    def test_is_shallow_clone(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            _git(str(repo), "init")
            _git(str(repo), "config", "user.email", "test@example.com")
            _git(str(repo), "config", "user.name", "Test")
            (repo / "file.txt").write_text("content")
            _git(str(repo), "add", ".")
            _git(str(repo), "commit", "-m", "init")
            self.assertFalse(is_shallow_clone(str(repo)))


class TestBlameAndLog(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = _create_test_repo(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_get_file_commits(self):
        commits = get_file_commits(str(self.repo), "calc.py")
        self.assertGreaterEqual(len(commits), 3)
        self.assertIn("is_within_radius", commits[0].message)
        self.assertIn("default_radius", commits[1].message)

    def test_get_line_blame(self):
        sha, orig_line = get_line_blame(str(self.repo), "calc.py", 7)
        self.assertIsNotNone(sha)
        commit = get_commit_info(str(self.repo), sha)
        self.assertIn("default_radius", commit.message.lower())

    def test_get_range_blame(self):
        results = get_range_blame(str(self.repo), "calc.py", 7, 12)
        self.assertGreater(len(results), 0)
        shas = {r[1] for r in results}
        self.assertGreaterEqual(len(shas), 1)


class TestSymbolHistory(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = _create_test_repo(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_find_symbol_definition(self):
        line = find_symbol_definition(str(self.repo), "calc.py", "default_radius")
        self.assertIsNotNone(line)
        content = (self.repo / "calc.py").read_text().split("\n")
        self.assertIn("default_radius", content[line - 1])

    def test_get_symbol_history(self):
        hist = get_symbol_history(str(self.repo), "calc.py", "default_radius")
        self.assertEqual(hist.symbol, "default_radius")
        self.assertEqual(hist.path, "calc.py")
        self.assertIsNotNone(hist.introducing_commit)
        self.assertIn("workaround", hist.introducing_commit.message.lower())

    def test_symbol_with_pr(self):
        hist = get_symbol_history(str(self.repo), "calc.py", "is_within_radius")
        self.assertIsNotNone(hist.introducing_commit)
        self.assertEqual(hist.introducing_commit.pr_number, "60")


class TestGatherHistoryContext(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = _create_test_repo(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_gather_basic(self):
        context = gather_history_context(
            repo_path=str(self.repo),
            touched_files=["calc.py"],
            symbols=["default_radius"],
        )
        self.assertTrue(context.is_git_repo)
        self.assertFalse(context.is_shallow)
        self.assertIn("calc.py", context.files)
        self.assertIn("default_radius", context.symbols)

    def test_gather_with_line_ranges(self):
        context = gather_history_context(
            repo_path=str(self.repo),
            touched_files=["calc.py"],
            line_ranges={"calc.py": [(7, 12)]},
        )
        file_hist = context.files.get("calc.py")
        self.assertIsNotNone(file_hist)
        self.assertGreater(len(file_hist.line_history), 0)

    def test_no_git_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            context = gather_history_context(
                repo_path=tmp,
                touched_files=["nonexistent.py"],
            )
            self.assertFalse(context.is_git_repo)
            self.assertIn("Not a git repository", context.errors)

    def test_to_dict(self):
        context = gather_history_context(
            repo_path=str(self.repo),
            touched_files=["calc.py"],
            symbols=["default_radius"],
        )
        d = context.to_dict()
        self.assertIn("files", d)
        self.assertIn("symbols", d)
        self.assertIn("is_git_repo", d)


class TestWorkaroundScenario(unittest.TestCase):
    """Test scenario: agent 'fixing' a deliberate workaround."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = _create_test_repo(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_workaround_history_reveals_intent(self):
        """History should show default_radius is a deliberate workaround."""
        hist = get_symbol_history(str(self.repo), "calc.py", "default_radius")
        self.assertIsNotNone(hist.introducing_commit)
        msg = hist.introducing_commit.message.lower()
        self.assertIn("workaround", msg)
        self.assertIn("race condition", msg)
        summary = format_why_this_code_exists(
            gather_history_context(str(self.repo), touched_files=["calc.py"], symbols=["default_radius"]),
            "calc.py",
            "default_radius",
        )
        self.assertIn("workaround", summary.lower())


class TestRecentlyAddedScenario(unittest.TestCase):
    """Test scenario: agent claiming code is dead when it was recently added."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = _create_test_repo(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_recent_addition_history(self):
        """History should show is_within_radius was recently added for a reason."""
        hist = get_symbol_history(str(self.repo), "calc.py", "is_within_radius")
        self.assertIsNotNone(hist.introducing_commit)
        self.assertIsNotNone(hist.introducing_commit.pr_number)
        self.assertEqual(hist.introducing_commit.pr_number, "60")
        self.assertIn("chip", hist.introducing_commit.message.lower())


class TestFormatting(unittest.TestCase):
    def test_format_commit_summary(self):
        commit = CommitInfo(
            sha="abc1234567890",
            author="John Doe",
            author_date="2024-01-15T10:30:00Z",
            message="Fix the bug (#42)",
            pr_number="42",
            pr_title="Fix the important bug",
        )
        summary = format_commit_summary(commit)
        self.assertIn("`abc12345`", summary)
        self.assertIn("PR #42", summary)
        self.assertIn("John Doe", summary)

    def test_summarize_intent(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = _create_test_repo(Path(tmp))
            context = gather_history_context(
                repo_path=str(repo),
                touched_files=["calc.py"],
                symbols=["default_radius"],
            )
            summaries = summarize_intent_from_history(context)
            self.assertGreater(len(summaries), 0)
            sym_summary = next((s for s in summaries if s.get("type") == "symbol"), None)
            self.assertIsNotNone(sym_summary)
            self.assertEqual(sym_summary["name"], "default_radius")


class TestCasefileIntegration(unittest.TestCase):
    """Test integration with casefile.py."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = _create_test_repo(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_analyze_with_git_history(self):
        from casefile import analyze

        trace_path = Path(self.tmp.name) / "trace.jsonl"
        events = [
            {
                "ts": "2024-01-01T00:00:00Z",
                "seq": 0,
                "trace_id": "t",
                "span_id": "s0",
                "parent_id": None,
                "kind": "run",
                "phase": "start",
                "status": "running",
                "attrs": {"schema_version": "0.1"},
            },
            {
                "ts": "2024-01-01T00:00:01Z",
                "seq": 1,
                "trace_id": "t",
                "span_id": "s1",
                "parent_id": "s0",
                "kind": "agent",
                "phase": "start",
                "status": "ok",
                "attrs": {"user.message": "Fix the default_radius function"},
            },
            {
                "ts": "2024-01-01T00:00:02Z",
                "seq": 2,
                "trace_id": "t",
                "span_id": "s2",
                "parent_id": "s1",
                "kind": "tool_call",
                "phase": "end",
                "status": "ok",
                "attrs": {
                    "gen_ai.tool.name": "edit_file",
                    "path": "calc.py",
                    "tool.input": json.dumps({
                        "path": "calc.py",
                        "old_string": "return 10",
                        "new_string": "return get_user_radius()",
                    }),
                },
            },
            {
                "ts": "2024-01-01T00:00:03Z",
                "seq": 3,
                "trace_id": "t",
                "span_id": "s1",
                "parent_id": "s0",
                "kind": "agent",
                "phase": "end",
                "status": "ok",
                "attrs": {"assistant.message": "I fixed the default_radius function."},
            },
            {
                "ts": "2024-01-01T00:00:04Z",
                "seq": 4,
                "trace_id": "t",
                "span_id": "s0",
                "parent_id": None,
                "kind": "run",
                "phase": "end",
                "status": "ok",
                "attrs": {},
            },
        ]
        trace_path.write_text("\n".join(json.dumps(e) for e in events) + "\n")

        case = analyze(
            trace_path,
            git_history=True,
            workspace=str(self.repo),
        )
        self.assertIn("git_history", case)

    def test_render_markdown_includes_history(self):
        from casefile import analyze, render_markdown

        trace_path = Path(self.tmp.name) / "trace.jsonl"
        events = [
            {
                "ts": "2024-01-01T00:00:00Z",
                "seq": 0,
                "trace_id": "t",
                "span_id": "s0",
                "parent_id": None,
                "kind": "run",
                "phase": "start",
                "status": "running",
                "attrs": {"schema_version": "0.1"},
            },
            {
                "ts": "2024-01-01T00:00:01Z",
                "seq": 1,
                "trace_id": "t",
                "span_id": "s1",
                "parent_id": "s0",
                "kind": "tool_call",
                "phase": "end",
                "status": "ok",
                "attrs": {
                    "gen_ai.tool.name": "edit_file",
                    "path": "calc.py",
                },
            },
            {
                "ts": "2024-01-01T00:00:02Z",
                "seq": 2,
                "trace_id": "t",
                "span_id": "s0",
                "parent_id": None,
                "kind": "run",
                "phase": "end",
                "status": "ok",
                "attrs": {},
            },
        ]
        trace_path.write_text("\n".join(json.dumps(e) for e in events) + "\n")

        case = analyze(
            trace_path,
            git_history=True,
            workspace=str(self.repo),
        )
        md = render_markdown(case)
        if case.get("_history_context"):
            self.assertIn("Why this code exists", md)


class TestEdgeCases(unittest.TestCase):
    def test_missing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            _git(str(repo), "init")
            _git(str(repo), "config", "user.email", "test@example.com")
            _git(str(repo), "config", "user.name", "Test")

            context = gather_history_context(
                repo_path=str(repo),
                touched_files=["nonexistent.py"],
            )
            self.assertTrue(context.is_git_repo)
            self.assertEqual(len(context.files), 0)

    def test_binary_file_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            _git(str(repo), "init")
            _git(str(repo), "config", "user.email", "test@example.com")
            _git(str(repo), "config", "user.name", "Test")
            (repo / "image.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            _git(str(repo), "add", ".")
            _git(str(repo), "commit", "-m", "Add image")

            line = find_symbol_definition(str(repo), "image.png", "anything")
            self.assertIsNone(line)


if __name__ == "__main__":
    unittest.main()
