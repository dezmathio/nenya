"""Git-history intent context for Nenya case files.

Looks up the original intent behind code an agent touched or made claims about:
  - git blame for lines/methods to find the commit that introduced them
  - git log for commit messages, authors, dates
  - PR titles from merge commits or trailer references

Works offline against a local repo checkout. Degrades gracefully when there's
no git repo, shallow clones, or missing history. Bounds lookups to stay fast.

Usage:
    from git_history import gather_history_context

    context = gather_history_context(
        repo_path="/path/to/repo",
        touched_files=["src/api.py", "tests/test_api.py"],
        line_ranges={"src/api.py": [(10, 25), (100, 110)]},
        symbols=["calculate_radius", "default_radius"],
    )
"""
from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MAX_BLAME_LINES = 500
MAX_COMMITS_PER_FILE = 20
MAX_LOG_DEPTH = 100
GIT_TIMEOUT = 10


@dataclass
class CommitInfo:
    sha: str
    author: str
    author_date: str
    message: str
    pr_number: str | None = None
    pr_title: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "sha": self.sha,
            "author": self.author,
            "date": self.author_date,
            "message": self.message,
            "pr_number": self.pr_number,
            "pr_title": self.pr_title,
        }


@dataclass
class LineHistory:
    path: str
    line: int
    original_line: int | None
    commit: CommitInfo
    code_snippet: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "line": self.line,
            "original_line": self.original_line,
            "commit": self.commit.to_dict(),
            "snippet": self.code_snippet,
        }


@dataclass
class SymbolHistory:
    symbol: str
    path: str
    definition_line: int | None
    introducing_commit: CommitInfo | None
    recent_commits: list[CommitInfo] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "path": self.path,
            "definition_line": self.definition_line,
            "introducing_commit": self.introducing_commit.to_dict() if self.introducing_commit else None,
            "recent_commits": [c.to_dict() for c in self.recent_commits],
        }


@dataclass
class FileHistory:
    path: str
    commits: list[CommitInfo] = field(default_factory=list)
    line_history: list[LineHistory] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "commits": [c.to_dict() for c in self.commits],
            "line_history": [lh.to_dict() for lh in self.line_history],
        }


@dataclass
class HistoryContext:
    repo_path: str
    is_git_repo: bool
    is_shallow: bool
    files: dict[str, FileHistory] = field(default_factory=dict)
    symbols: dict[str, SymbolHistory] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "repo_path": self.repo_path,
            "is_git_repo": self.is_git_repo,
            "is_shallow": self.is_shallow,
            "files": {k: v.to_dict() for k, v in self.files.items()},
            "symbols": {k: v.to_dict() for k, v in self.symbols.items()},
            "errors": self.errors,
        }

    def has_history(self) -> bool:
        return bool(self.files or self.symbols) and self.is_git_repo


def _run_git(repo_path: str, args: list[str], timeout: int = GIT_TIMEOUT) -> tuple[str, int]:
    """Run a git command and return (stdout, return_code)."""
    try:
        proc = subprocess.run(
            ["git", "-C", repo_path, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return proc.stdout, proc.returncode
    except subprocess.TimeoutExpired:
        return "", 1
    except (FileNotFoundError, OSError):
        return "", 1


def is_git_repo(path: str) -> bool:
    """Check if the path is inside a git repository."""
    stdout, code = _run_git(path, ["rev-parse", "--is-inside-work-tree"])
    return code == 0 and stdout.strip() == "true"


def is_shallow_clone(repo_path: str) -> bool:
    """Check if the repository is a shallow clone."""
    stdout, code = _run_git(repo_path, ["rev-parse", "--is-shallow-repository"])
    return code == 0 and stdout.strip() == "true"


def get_repo_root(path: str) -> str | None:
    """Get the root of the git repository containing path."""
    stdout, code = _run_git(path, ["rev-parse", "--show-toplevel"])
    return stdout.strip() if code == 0 else None


PR_MERGE_RE = re.compile(r"Merge pull request #(\d+)")
PR_SQUASH_RE = re.compile(r"\(#(\d+)\)$")
PR_TRAILER_RE = re.compile(r"(?:Closes|Fixes|Resolves|Part of|Related to)\s+#(\d+)", re.I)


def _extract_pr_from_message(message: str) -> tuple[str | None, str | None]:
    """Extract PR number and title from a commit message.

    Returns (pr_number, pr_title) where pr_title is the commit subject
    for squash merges or the PR ref for merge commits.
    """
    lines = message.strip().split("\n")
    subject = lines[0] if lines else ""

    m = PR_MERGE_RE.search(subject)
    if m:
        pr_title = None
        if len(lines) > 2:
            pr_title = lines[2].strip()
        return m.group(1), pr_title

    m = PR_SQUASH_RE.search(subject)
    if m:
        title = PR_SQUASH_RE.sub("", subject).strip()
        return m.group(1), title

    for line in lines[1:]:
        m = PR_TRAILER_RE.search(line)
        if m:
            return m.group(1), subject

    return None, None


def parse_commit(raw: str) -> CommitInfo | None:
    """Parse a commit from git log --format output."""
    lines = raw.strip().split("\n")
    if len(lines) < 3:
        return None
    sha = lines[0].strip()
    author = lines[1].strip()
    date = lines[2].strip()
    message = "\n".join(lines[3:]).strip() if len(lines) > 3 else ""

    if not sha or len(sha) < 7:
        return None

    pr_number, pr_title = _extract_pr_from_message(message)
    return CommitInfo(
        sha=sha,
        author=author,
        author_date=date,
        message=message,
        pr_number=pr_number,
        pr_title=pr_title,
    )


def get_file_commits(repo_path: str, file_path: str, max_commits: int = MAX_COMMITS_PER_FILE) -> list[CommitInfo]:
    """Get recent commits that touched a file."""
    stdout, code = _run_git(
        repo_path,
        [
            "log",
            f"-n{max_commits}",
            "--format=%H%n%an%n%aI%n%B%x00",
            "--follow",
            "--",
            file_path,
        ],
    )
    if code != 0 or not stdout.strip():
        return []

    commits = []
    for block in stdout.split("\x00"):
        block = block.strip()
        if not block:
            continue
        commit = parse_commit(block)
        if commit:
            commits.append(commit)
    return commits


def get_line_range_commits(
    repo_path: str,
    file_path: str,
    start_line: int,
    end_line: int,
    max_commits: int = MAX_COMMITS_PER_FILE,
) -> list[CommitInfo]:
    """Get commits that touched a specific line range."""
    stdout, code = _run_git(
        repo_path,
        [
            "log",
            f"-n{max_commits}",
            f"-L{start_line},{end_line}:{file_path}",
            "--format=%H%n%an%n%aI%n%B%x00",
            "--no-patch",
        ],
    )
    if code != 0 or not stdout.strip():
        return []

    commits = []
    for block in stdout.split("\x00"):
        block = block.strip()
        if not block:
            continue
        commit = parse_commit(block)
        if commit:
            commits.append(commit)
    return commits


BLAME_LINE_RE = re.compile(
    r"^([0-9a-f]+)\s+.*?\((.+?)\s+(\d{4}-\d{2}-\d{2})\s+\d+:\d+:\d+\s+[+-]\d{4}\s+(\d+)\)\s?(.*)$"
)
BLAME_PORCELAIN_SHA_RE = re.compile(r"^([0-9a-f]{40})\s+(\d+)\s+(\d+)")


def get_line_blame(
    repo_path: str,
    file_path: str,
    line: int,
) -> tuple[str | None, int | None]:
    """Get the commit SHA and original line number for a specific line.

    Returns (sha, original_line) or (None, None) on failure.
    """
    stdout, code = _run_git(
        repo_path,
        ["blame", "-p", f"-L{line},{line}", "--", file_path],
    )
    if code != 0 or not stdout.strip():
        return None, None

    for line_text in stdout.split("\n"):
        m = BLAME_PORCELAIN_SHA_RE.match(line_text)
        if m:
            return m.group(1), int(m.group(2))
    return None, None


def get_range_blame(
    repo_path: str,
    file_path: str,
    start_line: int,
    end_line: int,
) -> list[tuple[int, str, int | None]]:
    """Blame a line range, returning (line, sha, original_line) tuples."""
    if end_line - start_line > MAX_BLAME_LINES:
        end_line = start_line + MAX_BLAME_LINES

    stdout, code = _run_git(
        repo_path,
        ["blame", "-p", f"-L{start_line},{end_line}", "--", file_path],
    )
    if code != 0 or not stdout.strip():
        return []

    results = []
    current_sha = None
    current_orig = None
    current_final = start_line

    for line_text in stdout.split("\n"):
        m = BLAME_PORCELAIN_SHA_RE.match(line_text)
        if m:
            current_sha = m.group(1)
            current_orig = int(m.group(2))
            current_final = int(m.group(3))
        elif line_text.startswith("\t") and current_sha:
            results.append((current_final, current_sha, current_orig))

    return results


def get_commit_info(repo_path: str, sha: str) -> CommitInfo | None:
    """Get full commit info for a SHA."""
    stdout, code = _run_git(
        repo_path,
        ["log", "-1", "--format=%H%n%an%n%aI%n%B", sha],
    )
    if code != 0 or not stdout.strip():
        return None
    return parse_commit(stdout)


def find_symbol_definition(
    repo_path: str,
    file_path: str,
    symbol: str,
) -> int | None:
    """Find the line number where a symbol is defined in a file.

    Uses simple regex matching for function/method/class definitions.
    """
    full_path = Path(repo_path) / file_path
    if not full_path.is_file():
        return None

    try:
        content = full_path.read_text(encoding="utf-8", errors="replace")
    except (OSError, IOError):
        return None

    patterns = [
        rf"^\s*def\s+{re.escape(symbol)}\s*\(",
        rf"^\s*async\s+def\s+{re.escape(symbol)}\s*\(",
        rf"^\s*class\s+{re.escape(symbol)}\s*[:\(]",
        rf"^\s*function\s+{re.escape(symbol)}\s*\(",
        rf"^\s*(?:const|let|var)\s+{re.escape(symbol)}\s*=",
        rf"^\s*{re.escape(symbol)}\s*:\s*function",
        rf"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+{re.escape(symbol)}",
        rf"^\s*{re.escape(symbol)}\s*=\s*(?:lambda|->|\{{)",
    ]

    for i, line in enumerate(content.split("\n"), 1):
        for pattern in patterns:
            if re.search(pattern, line, re.I):
                return i
    return None


def get_symbol_history(
    repo_path: str,
    file_path: str,
    symbol: str,
    context_lines: int = 5,
) -> SymbolHistory:
    """Get history for a symbol (function/method/class)."""
    definition_line = find_symbol_definition(repo_path, file_path, symbol)

    introducing_commit = None
    recent_commits = []

    if definition_line is not None:
        end_line = definition_line + context_lines
        sha, orig_line = get_line_blame(repo_path, file_path, definition_line)
        if sha:
            introducing_commit = get_commit_info(repo_path, sha)

        recent_commits = get_line_range_commits(
            repo_path, file_path, definition_line, end_line, max_commits=5
        )
    else:
        stdout, code = _run_git(
            repo_path,
            [
                "log",
                "-n5",
                "--format=%H%n%an%n%aI%n%B%x00",
                f"-S{symbol}",
                "--",
                file_path,
            ],
        )
        if code == 0 and stdout.strip():
            for block in stdout.split("\x00"):
                block = block.strip()
                if not block:
                    continue
                commit = parse_commit(block)
                if commit:
                    recent_commits.append(commit)
            if recent_commits:
                introducing_commit = recent_commits[-1]

    return SymbolHistory(
        symbol=symbol,
        path=file_path,
        definition_line=definition_line,
        introducing_commit=introducing_commit,
        recent_commits=recent_commits[:5],
    )


def _extract_touched_files_from_events(events: list[dict[str, Any]]) -> set[str]:
    """Extract file paths that were touched in agent events."""
    files = set()
    for e in events:
        attrs = e.get("attrs") or {}
        for key in ("path", "fs.path", "file_path", "target_file"):
            p = attrs.get(key)
            if isinstance(p, str) and p and not p.startswith("/"):
                files.add(p)

        tool_input = attrs.get("tool.input") or ""
        if isinstance(tool_input, str):
            for match in re.findall(r'"(?:path|file_path|target_file)":\s*"([^"]+)"', tool_input):
                if match and not match.startswith("/"):
                    files.add(match)
    return files


def _extract_symbols_from_claims(claims: list[dict[str, Any]]) -> set[str]:
    """Extract potential symbol names from claims."""
    symbols = set()
    symbol_re = re.compile(r"\b([a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)*)\b", re.I)
    skip_words = {
        "the", "and", "for", "with", "that", "this", "from", "into",
        "file", "function", "method", "class", "test", "tests", "code",
        "true", "false", "none", "null", "return", "import", "def",
    }

    for claim in claims:
        text = f"{claim.get('text', '')} {claim.get('target', '')}"
        for match in symbol_re.findall(text):
            if len(match) > 2 and match.lower() not in skip_words:
                symbols.add(match)
    return symbols


def gather_history_context(
    repo_path: str | Path,
    touched_files: list[str] | None = None,
    line_ranges: dict[str, list[tuple[int, int]]] | None = None,
    symbols: list[str] | None = None,
    events: list[dict[str, Any]] | None = None,
    claims: list[dict[str, Any]] | None = None,
) -> HistoryContext:
    """Gather git history context for touched code.

    Args:
        repo_path: Path to the git repository
        touched_files: List of file paths to gather history for
        line_ranges: Dict mapping file paths to list of (start, end) line ranges
        symbols: List of symbol names (functions/methods/classes) to look up
        events: Optional agent events to extract touched files from
        claims: Optional claims to extract symbol names from

    Returns:
        HistoryContext with file and symbol history
    """
    repo_path = str(repo_path)
    context = HistoryContext(
        repo_path=repo_path,
        is_git_repo=False,
        is_shallow=False,
    )

    if not is_git_repo(repo_path):
        context.errors.append("Not a git repository")
        return context

    context.is_git_repo = True
    context.is_shallow = is_shallow_clone(repo_path)

    all_files: set[str] = set(touched_files or [])
    if events:
        all_files.update(_extract_touched_files_from_events(events))

    all_symbols: set[str] = set(symbols or [])
    if claims:
        all_symbols.update(_extract_symbols_from_claims(claims))

    for file_path in list(all_files)[:20]:
        full_path = Path(repo_path) / file_path
        if not full_path.is_file():
            continue

        file_hist = FileHistory(path=file_path)
        file_hist.commits = get_file_commits(repo_path, file_path)

        ranges = (line_ranges or {}).get(file_path, [])
        seen_shas: set[str] = set()

        for start, end in ranges[:10]:
            blame_results = get_range_blame(repo_path, file_path, start, end)
            for line_num, sha, orig_line in blame_results:
                if sha in seen_shas:
                    continue
                seen_shas.add(sha)

                commit = get_commit_info(repo_path, sha)
                if commit:
                    try:
                        lines = full_path.read_text(encoding="utf-8", errors="replace").split("\n")
                        snippet = lines[line_num - 1] if 0 < line_num <= len(lines) else ""
                    except (OSError, IOError):
                        snippet = ""

                    file_hist.line_history.append(
                        LineHistory(
                            path=file_path,
                            line=line_num,
                            original_line=orig_line,
                            commit=commit,
                            code_snippet=snippet[:200],
                        )
                    )

        if file_hist.commits or file_hist.line_history:
            context.files[file_path] = file_hist

    for symbol in list(all_symbols)[:30]:
        for file_path in all_files:
            sym_hist = get_symbol_history(repo_path, file_path, symbol)
            if sym_hist.introducing_commit or sym_hist.recent_commits:
                context.symbols[symbol] = sym_hist
                break

    return context


def format_commit_summary(commit: CommitInfo, include_message: bool = True) -> str:
    """Format a commit for display."""
    parts = [f"`{commit.sha[:8]}`"]
    if commit.pr_number:
        parts.append(f"(PR #{commit.pr_number})")
    parts.append(f"by {commit.author}")
    parts.append(f"on {commit.author_date[:10]}")

    summary = " ".join(parts)

    if include_message:
        msg_first_line = commit.message.split("\n")[0][:80]
        if commit.pr_title and commit.pr_title != msg_first_line:
            summary += f": {commit.pr_title}"
        else:
            summary += f": {msg_first_line}"

    return summary


def format_why_this_code_exists(
    context: HistoryContext,
    file_path: str,
    symbol: str | None = None,
) -> str:
    """Format a 'why this code exists' explanation for a file/symbol."""
    lines = []

    if symbol and symbol in context.symbols:
        sym_hist = context.symbols[symbol]
        if sym_hist.introducing_commit:
            lines.append(f"**{symbol}** was introduced in {format_commit_summary(sym_hist.introducing_commit)}")
            if sym_hist.introducing_commit.pr_title:
                lines.append(f"  - PR title: {sym_hist.introducing_commit.pr_title}")
        if sym_hist.recent_commits and sym_hist.recent_commits != [sym_hist.introducing_commit]:
            lines.append(f"  - Recently changed by: {', '.join(format_commit_summary(c, False) for c in sym_hist.recent_commits[:3])}")

    if file_path in context.files:
        file_hist = context.files[file_path]
        if file_hist.commits and not lines:
            latest = file_hist.commits[0]
            lines.append(f"**{file_path}** last changed in {format_commit_summary(latest)}")

        if file_hist.line_history:
            unique_commits = {}
            for lh in file_hist.line_history:
                if lh.commit.sha not in unique_commits:
                    unique_commits[lh.commit.sha] = lh
            if unique_commits and not any("introduced" in l for l in lines):
                lh = list(unique_commits.values())[0]
                lines.append(f"  - Line {lh.line} introduced in {format_commit_summary(lh.commit)}")

    if not lines:
        if context.is_shallow:
            return f"Limited history available (shallow clone) for {file_path}"
        return f"No git history found for {file_path}"

    return "\n".join(lines)


def summarize_intent_from_history(context: HistoryContext) -> list[dict[str, Any]]:
    """Summarize original intent from gathered history context.

    Returns a list of intent summaries suitable for case file display.
    """
    summaries = []

    for symbol, sym_hist in context.symbols.items():
        if not sym_hist.introducing_commit:
            continue
        commit = sym_hist.introducing_commit
        summary = {
            "type": "symbol",
            "name": symbol,
            "path": sym_hist.path,
            "line": sym_hist.definition_line,
            "introducing_sha": commit.sha,
            "introducing_date": commit.author_date,
            "introducing_author": commit.author,
            "introducing_message": commit.message.split("\n")[0][:200],
            "pr_number": commit.pr_number,
            "pr_title": commit.pr_title,
        }
        summaries.append(summary)

    for file_path, file_hist in context.files.items():
        if file_path in [s.get("path") for s in summaries]:
            continue
        if not file_hist.commits:
            continue
        latest = file_hist.commits[0]
        summary = {
            "type": "file",
            "name": file_path,
            "path": file_path,
            "line": None,
            "latest_sha": latest.sha,
            "latest_date": latest.author_date,
            "latest_author": latest.author,
            "latest_message": latest.message.split("\n")[0][:200],
            "pr_number": latest.pr_number,
            "pr_title": latest.pr_title,
            "total_commits": len(file_hist.commits),
        }
        summaries.append(summary)

    return summaries
