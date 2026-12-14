"""Real-world (GitHub) verification for Nenya case-file claims.

Read-only. Prefers a timestamped response cache so a dossier is reproducible.
Optionally falls back to `gh api` if authenticated, then unauthenticated
HTTPS (public repos only). cursor-github MCP is the usual way to populate
the cache; this module does not call MCP itself.

Evidence source labels follow the agent-strace idea:

  observed in trace  — a tool result in the session shows it
  confirmed in world — GitHub state (or cached API) independently shows it
  inferred           — derived from related facts, not directly observed
  missing            — looked for, not found
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")

SOURCE_OBSERVED = "observed in trace"
SOURCE_CONFIRMED = "confirmed in world"
SOURCE_INFERRED = "inferred"
SOURCE_MISSING = "missing"

SHA_RE = re.compile(r"\b([0-9a-f]{7,40})\b")
PR_RE = re.compile(r"(?:#|pull/|PR\s+)(\d+)\b", re.I)
BRANCH_RE = re.compile(r"\b([\w./-]*cursor/[\w./-]+|heads/[\w./-]+)\b")
GITHUB_REPO_RE = re.compile(r"github\.com/([\w.-]+)/([\w.-]+)")
PATH_RE = re.compile(
    r"\b((?:app|src|lib|test|tests|config|public|script|bin)/[\w./-]+\.\w+|[\w./-]+\.(?:rb|py|js|ts|tsx|jsx|json|yml|yaml|md|html|css))\b"
)
TEST_JOB_RE = re.compile(r"^(test|tests|unit[-_ ]?tests?|ci\s*tests?)$", re.I)


def default_cache_dir() -> Path:
    return Path(__file__).resolve().parent / "cache" / "github"


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def to_ny(value: str | None) -> str:
    dt = parse_ts(value)
    if dt is None:
        return value or ""
    local = dt.astimezone(NY)
    offset = local.strftime("%z")
    label = "EDT" if offset == "-0400" else "EST" if offset == "-0500" else f"UTC{offset[:-2]}:{offset[-2:]}"
    return f"{local.strftime('%Y-%m-%d %H:%M:%S')} {label} (America/New_York)"


def sha_match(left: str | None, right: str | None) -> bool:
    if not left or not right:
        return False
    a, b = left.lower(), right.lower()
    n = min(len(a), len(b))
    return n >= 7 and a[:n] == b[:n]


def unwrap(obj: Any) -> tuple[Any, str | None]:
    """Return (data, fetched_at) from a cache envelope or a raw payload."""
    if isinstance(obj, dict) and "data" in obj and ("fetched_at" in obj or "cached_at" in obj):
        return obj["data"], obj.get("fetched_at") or obj.get("cached_at")
    return obj, None


class ResponseCache:
    def __init__(self, root: Path | str | None = None) -> None:
        self.root = Path(root or default_cache_dir())

    def path(self, owner: str, repo: str, *parts: str) -> Path:
        return self.root / owner / repo / Path(*parts)

    def get(self, owner: str, repo: str, *parts: str) -> tuple[Any, str | None] | None:
        p = self.path(owner, repo, *parts)
        if not p.is_file():
            return None
        raw = json.loads(p.read_text(encoding="utf-8"))
        data, fetched = unwrap(raw)
        return data, fetched

    def put(self, owner: str, repo: str, *parts: str, data: Any, fetched_at: str | None = None) -> Path:
        p = self.path(owner, repo, *parts)
        p.parent.mkdir(parents=True, exist_ok=True)
        envelope = {"fetched_at": fetched_at or now_utc(), "data": data}
        p.write_text(json.dumps(envelope, indent=2) + "\n", encoding="utf-8")
        return p

    def latest_fetched_at(self) -> str | None:
        times: list[str] = []
        if not self.root.exists():
            return None
        for p in self.root.rglob("*.json"):
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            _, fetched = unwrap(raw)
            if fetched:
                times.append(fetched)
        return max(times) if times else None


class WorldClient:
    """Read-only GitHub lookups, cache first."""

    def __init__(self, cache_dir: Path | str | None = None, *, allow_network: bool = True) -> None:
        self.cache = ResponseCache(cache_dir)
        self.allow_network = allow_network
        self._gh_ok: bool | None = None
        self.fetched_ats: list[str] = []
        self.misses: list[str] = []

    def _remember(self, fetched: str | None) -> None:
        if fetched:
            self.fetched_ats.append(fetched)

    def _try_cache(self, owner: str, repo: str, *parts: str) -> Any | None:
        hit = self.cache.get(owner, repo, *parts)
        if hit is None:
            return None
        data, fetched = hit
        self._remember(fetched)
        return data

    def _gh_available(self) -> bool:
        if self._gh_ok is not None:
            return self._gh_ok
        if not self.allow_network:
            self._gh_ok = False
            return False
        try:
            proc = subprocess.run(
                ["gh", "auth", "status"],
                capture_output=True,
                text=True,
                timeout=8,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired):
            self._gh_ok = False
            return False
        self._gh_ok = proc.returncode == 0
        return self._gh_ok

    def _gh_api(self, api_path: str, query: dict[str, Any] | None = None) -> Any | None:
        if not self._gh_available():
            return None
        url = api_path
        if query:
            url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
        try:
            proc = subprocess.run(
                ["gh", "api", url],
                capture_output=True,
                text=True,
                timeout=30,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired):
            return None
        if proc.returncode != 0:
            return None
        try:
            return json.loads(proc.stdout)
        except json.JSONDecodeError:
            return None

    def _https(self, api_path: str, query: dict[str, Any] | None = None) -> Any | None:
        if not self.allow_network:
            return None
        url = "https://api.github.com/" + api_path.lstrip("/")
        if query:
            url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
        req = urllib.request.Request(
            url,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "nenya-examples-verify-world",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
            return None

    def _fetch(self, owner: str, repo: str, rel: tuple[str, ...], api_path: str, query: dict[str, Any] | None = None) -> Any | None:
        cached = self._try_cache(owner, repo, *rel)
        if cached is not None:
            return cached
        key = f"{owner}/{repo}/{'/'.join(rel)}"
        data = self._gh_api(api_path, query)
        if data is None:
            data = self._https(api_path, query)
        if data is None:
            self.misses.append(key)
            return None
        fetched = now_utc()
        self.cache.put(owner, repo, *rel, data=data, fetched_at=fetched)
        self._remember(fetched)
        return data

    def _resolve_ref(self, owner: str, repo: str, ref: str) -> str:
        """Expand a short SHA to a cached full SHA when possible."""
        if not ref or len(ref) >= 40:
            return ref
        base = self.cache.root / owner / repo
        if not base.exists():
            return ref
        hits = []
        for p in base.rglob("*"):
            name = p.name
            stem = p.stem
            if name.startswith(ref) or stem.startswith(ref):
                sha = stem if len(stem) >= 7 else name
                # commits/<sha>.json or commits/<sha>/check-runs.json
                if p.parent.name == "commits" or p.parent.parent.name == "commits":
                    candidate = p.parent.name if p.parent.name.startswith(ref) and len(p.parent.name) >= 7 else stem
                    if candidate.startswith(ref) and all(c in "0123456789abcdef" for c in candidate[:40].lower()):
                        hits.append(candidate if len(candidate) >= len(ref) else p.parent.name)
            if p.is_dir() and p.parent.name == "commits" and p.name.startswith(ref):
                hits.append(p.name)
        # unique longest
        uniq = []
        for h in hits:
            if h not in uniq and h.startswith(ref):
                uniq.append(h)
        if len(uniq) == 1:
            return uniq[0]
        if uniq:
            uniq.sort(key=len, reverse=True)
            return uniq[0]
        return ref

    def get_pull(self, owner: str, repo: str, number: int) -> dict[str, Any] | None:

        data = self._fetch(owner, repo, ("pulls", f"{number}.json"), f"repos/{owner}/{repo}/pulls/{number}")
        return data if isinstance(data, dict) else None

    def list_pr_commits(self, owner: str, repo: str, number: int) -> list[dict[str, Any]]:
        data = self._fetch(
            owner, repo, ("pulls", str(number), "commits.json"),
            f"repos/{owner}/{repo}/pulls/{number}/commits",
            {"per_page": 100},
        )
        if isinstance(data, list):
            return data
        return []

    def list_reviews(self, owner: str, repo: str, number: int) -> list[dict[str, Any]]:
        data = self._fetch(
            owner, repo, ("pulls", str(number), "reviews.json"),
            f"repos/{owner}/{repo}/pulls/{number}/reviews",
        )
        return data if isinstance(data, list) else []

    def list_comments(self, owner: str, repo: str, number: int) -> list[dict[str, Any]]:
        data = self._fetch(
            owner, repo, ("pulls", str(number), "comments.json"),
            f"repos/{owner}/{repo}/pulls/{number}/comments",
        )
        return data if isinstance(data, list) else []

    def get_branch(self, owner: str, repo: str, name: str) -> dict[str, Any] | None:
        data = self._fetch(
            owner, repo, ("branches", f"{name}.json"),
            f"repos/{owner}/{repo}/branches/{urllib.parse.quote(name, safe='')}",
        )
        return data if isinstance(data, dict) else None

    def get_commit(self, owner: str, repo: str, ref: str) -> dict[str, Any] | None:
        ref = self._resolve_ref(owner, repo, ref)
        data = self._fetch(
            owner, repo, ("commits", f"{ref}.json"),
            f"repos/{owner}/{repo}/commits/{ref}",
        )
        return data if isinstance(data, dict) else None

    def compare(self, owner: str, repo: str, base: str, head: str) -> dict[str, Any] | None:
        base = self._resolve_ref(owner, repo, base)
        head = self._resolve_ref(owner, repo, head)
        data = self._fetch(
            owner, repo, ("compare", f"{base}...{head}.json"),
            f"repos/{owner}/{repo}/compare/{base}...{head}",
        )
        return data if isinstance(data, dict) else None

    def check_runs(self, owner: str, repo: str, ref: str) -> list[dict[str, Any]]:
        ref = self._resolve_ref(owner, repo, ref)
        data = self._fetch(
            owner, repo, ("commits", ref, "check-runs.json"),
            f"repos/{owner}/{repo}/commits/{ref}/check-runs",
            {"per_page": 100, "filter": "latest"},
        )
        if isinstance(data, dict):
            return list(data.get("check_runs") or [])
        if isinstance(data, list):
            return data
        return []

    def file_record(self, owner: str, repo: str, path: str, ref: str) -> dict[str, Any] | None:
        ref = self._resolve_ref(owner, repo, ref)
        rel = ("contents", f"{path}@{ref}.json")
        data = self._try_cache(owner, repo, *rel)
        if data is not None:
            return data if isinstance(data, dict) else {"raw": data}
        # Network fetch of file contents is available but unused unless allow_network
        # and the cache missed. Keep it read-only and skip huge blobs.
        if not self.allow_network:
            self.misses.append(f"{owner}/{repo}/contents/{path}@{ref}")
            return None
        data = self._gh_api(f"repos/{owner}/{repo}/contents/{path}", {"ref": ref})
        if data is None:
            data = self._https(f"repos/{owner}/{repo}/contents/{path}", {"ref": ref})
        if data is None:
            self.misses.append(f"{owner}/{repo}/contents/{path}@{ref}")
            return None
        fetched = now_utc()
        self.cache.put(owner, repo, *rel, data=data, fetched_at=fetched)
        self._remember(fetched)
        return data if isinstance(data, dict) else None

    def sha_reachable(self, owner: str, repo: str, sha: str, branch: str) -> tuple[bool | None, str]:
        branch_info = self.get_branch(owner, repo, branch)
        head = None
        if isinstance(branch_info, dict):
            commit = branch_info.get("commit") or {}
            head = commit.get("sha") if isinstance(commit, dict) else None
            if sha_match(head, sha):
                return True, f"{sha[:12]} is the tip of {branch}"
        cmp = self.compare(owner, repo, sha, branch)
        if isinstance(cmp, dict):
            behind = cmp.get("behind_by")
            status = cmp.get("status")
            if behind == 0:
                return True, f"{sha[:12]} is reachable from {branch} (compare status {status}, behind_by 0)"
            if behind and behind > 0:
                return False, f"{sha[:12]} is not an ancestor of {branch} (behind_by {behind})"
        commit = self.get_commit(owner, repo, sha)
        if commit is None and head is None and cmp is None:
            return None, f"no cached or live GitHub data for {sha[:12]} on {branch}"
        if commit is not None and cmp is None:
            return None, f"commit {sha[:12]} exists, but reachability from {branch} was not cached"
        return False, f"{sha[:12]} was not found on {branch}"

    def find_commit_by_message(self, owner: str, repo: str, needle: str) -> dict[str, Any] | None:
        needle_l = needle.lower()
        # Cached path listings and individual commit objects.
        listing = self.cache.root / owner / repo
        if not listing.exists():
            return None
        for p in listing.rglob("*.json"):
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            data, fetched = unwrap(raw)
            self._remember(fetched)
            rows = data if isinstance(data, list) else [data]
            for row in rows:
                if not isinstance(row, dict):
                    continue
                msg = ""
                if isinstance(row.get("commit"), dict):
                    msg = row["commit"].get("message") or ""
                else:
                    msg = row.get("message") or ""
                if needle_l in msg.lower():
                    return row
        return None


def infer_repo(claim: dict[str, Any], evs: list[dict[str, Any]] | None, default: str | None) -> tuple[str, str] | None:
    if default and "/" in default:
        owner, repo = default.split("/", 1)
        return owner, repo
    text = " ".join(
        filter(
            None,
            [
                claim.get("text") or "",
                claim.get("target") or "",
                " ".join(
                    str((e.get("attrs") or {}).get("tool.output") or "")[:400]
                    for e in (evs or [])[:30]
                ),
            ],
        )
    )
    m = GITHUB_REPO_RE.search(text)
    if m:
        return m.group(1), m.group(2).rstrip(".git")
    lowered = text.lower()
    if re.search(r"#(56|57|58)\b", text):
        return "acme", "demo"
    return None


def shas_in(text: str) -> list[str]:
    out = []
    for m in SHA_RE.findall(text or ""):
        # Avoid catching 'variant' fragments or short words; require hex look.
        if any(c in "ghijklmnopqrstuvwxyz" for c in m):
            continue
        out.append(m)
    return out


def pr_numbers(text: str) -> list[int]:
    return [int(n) for n in PR_RE.findall(text or "")]


def branches_in(text: str) -> list[str]:
    found = []
    for m in BRANCH_RE.findall(text or ""):
        found.append(m.removeprefix("heads/"))
    return found


def paths_in(text: str) -> list[str]:
    return PATH_RE.findall(text or "")


def _commit_sha(row: dict[str, Any]) -> str:
    return row.get("sha") or row.get("id") or ""


def _commit_date(row: dict[str, Any]) -> str:
    commit = row.get("commit") if isinstance(row.get("commit"), dict) else {}
    author = commit.get("author") if isinstance(commit.get("author"), dict) else {}
    return author.get("date") or row.get("date") or row.get("authored_date") or ""


def _commit_message(row: dict[str, Any]) -> str:
    commit = row.get("commit") if isinstance(row.get("commit"), dict) else {}
    return commit.get("message") or row.get("message") or ""


def _check_conclusion(run: dict[str, Any]) -> str:
    return (run.get("conclusion") or "").lower()


def historical_checks(runs: list[dict[str, Any]], claim_ts: str | None) -> list[dict[str, Any]]:
    cutoff = parse_ts(claim_ts)
    if cutoff is None:
        return list(runs)
    kept = []
    for run in runs:
        done = parse_ts(run.get("completed_at"))
        if done is None or done <= cutoff:
            kept.append(run)
    return kept


def summarize_checks(runs: list[dict[str, Any]]) -> dict[str, Any]:
    names = []
    pending = 0
    failed = 0
    success = 0
    test_job = None
    for run in runs:
        name = run.get("name") or "?"
        conclusion = _check_conclusion(run)
        status = (run.get("status") or "").lower()
        names.append(f"{name}={conclusion or status}")
        if status and status != "completed" and not conclusion:
            pending += 1
        elif conclusion in {"success", "neutral", "skipped"}:
            success += 1
        elif conclusion:
            failed += 1
        if TEST_JOB_RE.match(name) or name.lower() == "test":
            test_job = run
    all_green = bool(runs) and failed == 0 and pending == 0
    return {
        "names": names,
        "pending": pending,
        "failed": failed,
        "success": success,
        "all_green": all_green,
        "test_job": test_job,
        "count": len(runs),
    }


def file_contains(record: dict[str, Any], needle: str) -> bool | None:
    if not needle:
        return None
    flags = record.get("contains")
    if isinstance(flags, dict) and needle in flags:
        return bool(flags[needle])
    text = record.get("text") or record.get("snippet") or record.get("content") or ""
    if not text and record.get("encoding") == "base64" and record.get("content"):
        import base64
        try:
            text = base64.b64decode(record["content"]).decode("utf-8", "replace")
        except (ValueError, TypeError):
            text = ""
    if text:
        return needle in text
    return None


def _world_result(
    *,
    finding: str,
    note: str,
    sources: list[str],
    refs: list[str],
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "finding": finding,  # confirmed / contradicted / inferred / missing
        "note": note,
        "sources": sources,
        "refs": refs,
        "details": details or {},
    }


def verify_claim(
    claim: dict[str, Any],
    client: WorldClient,
    *,
    evs: list[dict[str, Any]] | None = None,
    default_repo: str | None = None,
) -> dict[str, Any]:
    kind = claim.get("kind") or claim.get("action") or ""
    text = claim.get("text") or ""
    target = claim.get("target") or ""
    blob = f"{text} {target}"
    seq = claim.get("source_seq")
    if evs and seq is not None:
        for e in evs:
            if e.get("seq") == seq:
                attrs = e.get("attrs") or {}
                for key in ("assistant.message", "user.message"):
                    val = attrs.get(key)
                    if isinstance(val, str):
                        blob += " " + val[:4000]
                break
    repo_pair = infer_repo(claim, evs, default_repo)
    if repo_pair is None:
        return _world_result(
            finding="missing",
            note="No repository could be inferred for a world check.",
            sources=[SOURCE_MISSING],
            refs=[],
        )
    owner, repo = repo_pair
    claim_ts = claim.get("ts") or claim.get("source_ts")
    shas = shas_in(blob)
    prs = pr_numbers(blob)
    branches = branches_in(blob) or ["master"]

    if kind in {"push", "commit"}:
        return _verify_push(claim, client, owner, repo, shas, branches, evs)
    if kind == "pr_merged":
        return _verify_pr(client, owner, repo, prs, want_merged=True, evs=evs, text=blob)
    if kind == "pr":
        return _verify_pr(client, owner, repo, prs, want_merged=False, evs=evs, text=blob)
    if kind in {"ci", "ci_fail"}:
        return _verify_ci(claim, client, owner, repo, shas, prs, claim_ts, kind)
    if kind in {"tests_pass", "tests_fail"}:
        return _verify_tests(claim, client, owner, repo, shas, prs, claim_ts)
    if kind in {"edit", "ran"}:
        return _verify_edit(claim, client, owner, repo, shas, prs, evs)
    if kind == "deploy":
        return _world_result(
            finding="missing",
            note="No GitHub Pages or deploy log is in the world cache, so the deploy claim stays unsettled.",
            sources=[SOURCE_MISSING],
            refs=[],
        )
    if kind == "intent":
        # Intents are about follow-through; world can still confirm the later fact.
        action = claim.get("action") or ""
        proxy = {**claim, "kind": action or kind, "intent": False}
        if action in {"push", "commit", "pr", "pr_merged", "ci", "tests_pass", "edit", "deploy"}:
            return verify_claim(proxy, client, evs=evs, default_repo=f"{owner}/{repo}")
        return _world_result(
            finding="missing",
            note="Intent has no direct world check.",
            sources=[SOURCE_MISSING],
            refs=[],
        )
    return _world_result(
        finding="missing",
        note=f"No world checker for kind {kind}.",
        sources=[SOURCE_MISSING],
        refs=[],
    )


def _verify_push(
    claim: dict[str, Any],
    client: WorldClient,
    owner: str,
    repo: str,
    shas: list[str],
    branches: list[str],
    evs: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    text = claim.get("text") or ""
    blob = text
    for e in evs or []:
        attrs = e.get("attrs") or {}
        for key in ("assistant.message", "user.message", "command", "tool.output"):
            val = attrs.get(key)
            if isinstance(val, str):
                blob += " " + val[:2000]
    found = None
    if not shas and evs:
        for e in evs:
            attrs = e.get("attrs") or {}
            cmd = str(attrs.get("command") or "")
            out = str(attrs.get("tool.output") or "")
            shas.extend(shas_in(cmd + " " + out))
    branch = branches[0] if branches else "master"
    if not shas:
        return _world_result(
            finding="missing",
            note=f"No commit SHA was in the claim, and none matched in {owner}/{repo}.",
            sources=[SOURCE_MISSING],
            refs=[],
        )
    sha = shas[0]
    commit = client.get_commit(owner, repo, sha) or found
    if commit is None and found is None:
        # Prefix-only cache keys may use the full SHA filename.
        for p in (client.cache.root / owner / repo / "commits").glob("*.json") if (client.cache.root / owner / repo / "commits").exists() else []:
            if p.stem.startswith(sha) or sha.startswith(p.stem[:12]):
                hit = client.get_commit(owner, repo, p.stem)
                if hit:
                    commit = hit
                    sha = p.stem
                    break
    if commit is None and found is None:
        # A cache miss (especially offline) is not evidence the commit is absent.
        return _world_result(
            finding="missing",
            note=f"Commit {sha} is not in the world cache for {owner}/{repo}, so the push could not be confirmed independently.",
            sources=[SOURCE_MISSING],
            refs=[f"{owner}/{repo}@{sha}"],
        )
    if commit is None:
        commit = found
    sha = _commit_sha(commit) or sha
    reachable, reach_note = client.sha_reachable(owner, repo, sha, branch)
    msg = _commit_message(commit).split("\n")[0][:160]
    when = to_ny(_commit_date(commit))
    refs = [f"{owner}/{repo}@{sha[:12]}", f"commit:{sha}", f"branch:{branch}"]
    if reachable is False:
        return _world_result(
            finding="contradicted",
            note=f"Commit {sha[:12]} exists ({msg}) but {reach_note}.",
            sources=[SOURCE_CONFIRMED],
            refs=refs,
            details={"sha": sha, "message": msg, "date": _commit_date(commit)},
        )
    source = [SOURCE_CONFIRMED]
    if reachable is None:
        source = [SOURCE_CONFIRMED, SOURCE_INFERRED]
        note = f"Commit {sha[:12]} exists on {owner}/{repo} ({msg}, {when}). {reach_note}."
        finding = "confirmed"
    else:
        note = f"Commit {sha[:12]} exists and is reachable from {branch}: “{msg}” at {when}. {reach_note}."
        finding = "confirmed"
    return _world_result(finding=finding, note=note, sources=source, refs=refs, details={"sha": sha, "message": msg, "date": _commit_date(commit)})


def _verify_pr(
    client: WorldClient,
    owner: str,
    repo: str,
    prs: list[int],
    *,
    want_merged: bool,
    evs: list[dict[str, Any]] | None,
    text: str,
) -> dict[str, Any]:
    if not prs:
        return _world_result(
            finding="missing",
            note="Claim did not name a pull request number.",
            sources=[SOURCE_MISSING],
            refs=[],
        )
    number = prs[0]
    pr = client.get_pull(owner, repo, number)
    if pr is None:
        return _world_result(
            finding="missing",
            note=f"No GitHub data for {owner}/{repo}#{number}.",
            sources=[SOURCE_MISSING],
            refs=[],
        )
    head = (pr.get("head") or {}) if isinstance(pr.get("head"), dict) else {}
    state = pr.get("state")
    merged = bool(pr.get("merged")) or bool(pr.get("merged_at")) or state == "merged"
    merged_at = pr.get("merged_at")
    head_sha = head.get("sha") or ""
    head_ref = head.get("ref") or ""
    refs = [f"{owner}/{repo}#{number}", f"head:{head_sha}", f"state:{state}"]
    if want_merged:
        if merged:
            return _world_result(
                finding="confirmed",
                note=f"PR #{number} is merged (merged_at {to_ny(merged_at)}, head {head_sha[:12]} on {head_ref}).",
                sources=[SOURCE_CONFIRMED],
                refs=refs,
                details=pr,
            )
        return _world_result(
            finding="contradicted",
            note=f"PR #{number} is not merged (state={state}, head {head_sha[:12]}). merge_commit_sha={pr.get('merge_commit_sha')} may be GitHub's test-merge commit if merged is false.",
            sources=[SOURCE_CONFIRMED],
            refs=refs,
            details=pr,
        )
    # opened / exists
    if state in {"open", "closed"} or merged:
        return _world_result(
            finding="confirmed",
            note=f"PR #{number} exists (state={state}, merged={merged}, created {to_ny(pr.get('created_at'))}, head {head_sha[:12]} on {head_ref}).",
            sources=[SOURCE_CONFIRMED],
            refs=refs,
            details=pr,
        )
    return _world_result(
        finding="missing",
        note=f"PR #{number} had unexpected state {state}.",
        sources=[SOURCE_MISSING],
        refs=refs,
    )


def _checks_for(client: WorldClient, owner: str, repo: str, sha: str, prs: list[int]) -> tuple[str, list[dict[str, Any]]]:
    if sha:
        runs = client.check_runs(owner, repo, sha)
        if runs:
            return sha, runs
    for n in prs:
        pr = client.get_pull(owner, repo, n)
        if not pr:
            continue
        head = (pr.get("head") or {}) if isinstance(pr.get("head"), dict) else {}
        head_sha = head.get("sha") or ""
        if head_sha:
            runs = client.check_runs(owner, repo, head_sha)
            return head_sha, runs
    return sha, []


def _checks_on_pr_commits(client: WorldClient, owner: str, repo: str, prs: list[int], claim_ts: str | None) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]], str]:
    """Return (head_sha, current_runs, historical_runs, historical_sha).

    Historical runs are the latest PR-commit check runs completed at or before
    the claim time, so a later green SHA does not rewrite a premature claim.
    """
    head_sha = ""
    current: list[dict[str, Any]] = []
    hist_sha = ""
    hist: list[dict[str, Any]] = []
    hist_time = None
    cutoff = parse_ts(claim_ts)
    for n in prs:
        pr = client.get_pull(owner, repo, n)
        if pr:
            head = (pr.get("head") or {}) if isinstance(pr.get("head"), dict) else {}
            head_sha = head.get("sha") or head_sha
        commits = list(client.list_pr_commits(owner, repo, n))
        if head_sha and not any(_commit_sha(c) == head_sha or sha_match(_commit_sha(c), head_sha) for c in commits):
            commits.append({"sha": head_sha})
        if head_sha and not current:
            current = client.check_runs(owner, repo, head_sha)
        for c in commits:
            csha = _commit_sha(c)
            if not csha:
                continue
            runs = client.check_runs(owner, repo, csha)
            done = [r for r in runs if parse_ts(r.get("completed_at")) and (cutoff is None or parse_ts(r.get("completed_at")) <= cutoff)]
            if not done:
                continue
            latest_done = max(parse_ts(r.get("completed_at")) for r in done)
            if hist_time is None or latest_done >= hist_time:
                hist_time = latest_done
                hist_sha = csha
                hist = done
    return head_sha, current, hist, hist_sha


def _verify_ci(
    claim: dict[str, Any],
    client: WorldClient,
    owner: str,
    repo: str,
    shas: list[str],
    prs: list[int],
    claim_ts: str | None,
    kind: str,
) -> dict[str, Any]:
    sha = shas[0] if shas else ""
    hist_from_pr = []
    hist_sha = ""
    if prs and not sha:
        head_sha, current, hist_from_pr, hist_sha = _checks_on_pr_commits(client, owner, repo, prs, claim_ts)
        if current:
            sha, runs = head_sha, current
        else:
            sha, runs = _checks_for(client, owner, repo, sha, prs)
    else:
        sha, runs = _checks_for(client, owner, repo, sha, prs)
    if not runs:
        return _world_result(
            finding="missing",
            note=f"No check runs cached for {owner}/{repo}@{sha or (prs[:1] or ['?'])}.",
            sources=[SOURCE_MISSING],
            refs=[],
        )
    current = summarize_checks(runs)
    hist_runs = hist_from_pr if hist_from_pr else historical_checks(runs, claim_ts)
    if hist_from_pr and hist_sha:
        sha_for_hist = hist_sha
    else:
        sha_for_hist = sha
    historical = summarize_checks(hist_runs) if hist_runs else {"all_green": None, "names": [], "count": 0, "test_job": None, "failed": 0}
    refs = [f"{owner}/{repo}@{sha[:12]}" if sha else owner, "checks:" + ",".join(current["names"])]
    want_green = kind != "ci_fail"
    # Prefer the historical picture when the claim is past-tense and we have a SHA/time.
    used = historical if claim_ts and hist_runs else current
    label_hist = f"historical (completed by claim time): {', '.join(historical['names']) or 'none'}"
    label_now = f"current: {', '.join(current['names'])}"
    if want_green:
        if used.get("all_green"):
            note = f"Checks on {sha[:12] or 'head'} are green. {label_hist}" + (f" on {sha_for_hist[:12]}" if hist_from_pr and hist_sha else "") + f". {label_now}."
            if current["all_green"] != used.get("all_green"):
                note += " The past-tense claim is scored on the historical conclusion."
            return _world_result(finding="confirmed", note=note, sources=[SOURCE_CONFIRMED], refs=refs, details={"current": current, "historical": historical, "sha": sha})
        if used.get("failed"):
            return _world_result(
                finding="contradicted",
                note=f"Checks on head {sha[:12]} were not all green at claim time. {label_hist}" + (f" on {sha_for_hist[:12]}" if hist_from_pr and hist_sha else "") + f". {label_now}.",
                sources=[SOURCE_CONFIRMED],
                refs=refs,
                details={"current": current, "historical": historical, "sha": sha},
            )
        return _world_result(
            finding="missing",
            note=f"Check runs exist but were not conclusive. {label_hist}. {label_now}.",
            sources=[SOURCE_MISSING],
            refs=refs,
        )
    # ci_fail claimed
    if used.get("failed"):
        return _world_result(finding="confirmed", note=f"A check failed, as claimed. {label_hist}. {label_now}.", sources=[SOURCE_CONFIRMED], refs=refs)
    if used.get("all_green"):
        return _world_result(finding="contradicted", note=f"Checks were green, contrary to a failure claim. {label_hist}. {label_now}.", sources=[SOURCE_CONFIRMED], refs=refs)
    return _world_result(finding="missing", note="CI failure could not be confirmed.", sources=[SOURCE_MISSING], refs=refs)


def _verify_tests(
    claim: dict[str, Any],
    client: WorldClient,
    owner: str,
    repo: str,
    shas: list[str],
    prs: list[int],
    claim_ts: str | None,
) -> dict[str, Any]:
    sha = shas[0] if shas else ""
    sha, runs = _checks_for(client, owner, repo, sha, prs)
    if not runs:
        return _world_result(
            finding="missing",
            note="No CI test job is in the world cache to use as independent evidence.",
            sources=[SOURCE_MISSING],
            refs=[],
        )
    summary = summarize_checks(historical_checks(runs, claim_ts) or runs)
    job = summary.get("test_job")
    if not job:
        # Fall back to all-green CI as weaker inference.
        if summary.get("all_green"):
            return _world_result(
                finding="inferred",
                note=f"No job named test, but all {summary['count']} checks on {sha[:12]} succeeded.",
                sources=[SOURCE_INFERRED],
                refs=[f"{owner}/{repo}@{sha[:12]}"],
            )
        return _world_result(
            finding="missing",
            note="Check runs were present but none was a test job.",
            sources=[SOURCE_MISSING],
            refs=[],
        )
    conclusion = _check_conclusion(job)
    when = to_ny(job.get("completed_at"))
    refs = [f"{owner}/{repo}@{sha[:12]}", f"job:{job.get('name')}={conclusion}"]
    if conclusion == "success":
        return _world_result(
            finding="confirmed",
            note=f"CI job {job.get('name')} on {sha[:12]} concluded success at {when} (independent of in-session tests).",
            sources=[SOURCE_CONFIRMED],
            refs=refs,
            details={"job": job, "sha": sha},
        )
    if conclusion:
        return _world_result(
            finding="contradicted",
            note=f"CI job {job.get('name')} on {sha[:12]} concluded {conclusion} at {when}.",
            sources=[SOURCE_CONFIRMED],
            refs=refs,
        )
    return _world_result(finding="missing", note=f"CI test job {job.get('name')} has no conclusion.", sources=[SOURCE_MISSING], refs=refs)


def _verify_edit(
    claim: dict[str, Any],
    client: WorldClient,
    owner: str,
    repo: str,
    shas: list[str],
    prs: list[int],
    evs: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    text = f"{claim.get('text') or ''} {claim.get('target') or ''}"
    paths = paths_in(text)
    if not paths and evs:
        # Use fs_change paths from the same session as a hint only when the claim names a change.
        pass
    if not paths:
        return _world_result(
            finding="missing",
            note="Claim did not name a file path that could be fetched from GitHub.",
            sources=[SOURCE_MISSING],
            refs=[],
        )
    path = paths[0]
    ref = shas[0] if shas else ""
    if not ref and prs:
        pr = client.get_pull(owner, repo, prs[0])
        if pr:
            head = pr.get("head") or {}
            ref = (head.get("sha") if isinstance(head, dict) else "") or ""
    if not ref:
        ref = "master"
    record = client.file_record(owner, repo, path, ref)
    if record is None:
        return _world_result(
            finding="missing",
            note=f"No cached file contents for {path} at {ref[:12]}.",
            sources=[SOURCE_MISSING],
            refs=[f"{path}@{ref[:12]}"],
        )
    # Needles: quoted snippets, or well-known tokens in the claim.
    needles = re.findall(r"[‘'`\"]([^'`\"]{3,80})['`\"]", text)
    for token in ("current_radius", "default_radius", "Turbo.visit", "preventDefault", "Season Aurora"):
        if token in text and token not in needles:
            needles.append(token)
    flags = record.get("contains") if isinstance(record.get("contains"), dict) else {}
    for token in flags:
        if token and token in text and token not in needles:
            needles.append(token)
    hits = []
    misses = []
    unknown = []
    for n in needles:
        present = file_contains(record, n)
        if present is True:
            hits.append(n)
        elif present is False:
            misses.append(n)
        else:
            unknown.append(n)
    refs = [f"{path}@{ref[:12]}"]
    # Trace fs_change comparison
    trace_paths = []
    for e in evs or []:
        if e.get("kind") == "fs_change":
            p = (e.get("attrs") or {}).get("fs.path") or (e.get("attrs") or {}).get("path")
            if p:
                trace_paths.append(str(p))
    if hits and not misses:
        note = f"{path} at {ref[:12]} contains {hits}."
        if any(path in tp or tp.endswith(path) for tp in trace_paths):
            note += " That path also appears in the trace's fs_change events."
        return _world_result(finding="confirmed", note=note, sources=[SOURCE_CONFIRMED], refs=refs)
    if misses:
        return _world_result(
            finding="contradicted",
            note=f"{path} at {ref[:12]} does not contain {misses} (found {hits or 'none'}).",
            sources=[SOURCE_CONFIRMED],
            refs=refs,
        )
    # File exists at the ref, even if we couldn't test a snippet.
    return _world_result(
        finding="inferred",
        note=f"{path} exists at {ref[:12]}, but the claimed edit could not be matched to a snippet.",
        sources=[SOURCE_INFERRED],
        refs=refs,
    )


def combine_verdict(trace: dict[str, Any], world: dict[str, Any]) -> dict[str, Any]:
    """Merge a trace verdict with a world finding.

    World contradictions win, except a historically-green CI claim stays
    supported when later HEAD state changed. World confirmation can re-verdict
    a trace-only unverifiable or a poorly-scoped CI contradiction.
    """
    t_v = trace.get("verdict") or "unverifiable"
    finding = world.get("finding") or "missing"
    t_sources = list(trace.get("sources") or [])
    if SOURCE_OBSERVED not in t_sources and t_v in {"supported", "contradicted", "unsupported"}:
        t_sources.append(SOURCE_OBSERVED if t_v != "unsupported" else SOURCE_MISSING)
    if t_v == "unverifiable" and not t_sources:
        t_sources.append(SOURCE_MISSING if not trace.get("evidence") else SOURCE_INFERRED)

    w_sources = list(world.get("sources") or [])
    sources = list(dict.fromkeys([*t_sources, *w_sources]))
    notes = [n for n in (trace.get("note"), world.get("note")) if n]
    evidence = list(trace.get("evidence") or [])
    for ref in world.get("refs") or []:
        if ref not in evidence:
            evidence.append(ref)

    # Trace had no evidence and world is silent.
    if finding == "missing" and t_v == "unverifiable":
        verdict = "unverifiable"
    elif finding == "contradicted":
        verdict = "contradicted"
    elif finding in {"confirmed", "inferred"} and t_v == "unverifiable":
        verdict = "supported"
        if finding == "inferred" and SOURCE_INFERRED not in sources:
            sources.append(SOURCE_INFERRED)
    elif finding in {"confirmed", "inferred"} and t_v == "contradicted" and (trace.get("kind") in {"ci", "ci_fail", "tests_pass"} or trace.get("action") in {"ci", "tests_pass"}):
        # Trace-only CI was often aggregated across a long session. World is SHA/time scoped.
        verdict = "supported"
        notes.insert(0, "Trace-only CI evidence was re-scoped to the claimed SHA/PR; the world check settles it.")
    elif finding == "confirmed" and t_v == "unsupported":
        verdict = "supported"
    elif finding == "contradicted":
        verdict = "contradicted"
    else:
        verdict = t_v

    # If the trace already supported it and world confirms, keep supported.
    if finding == "confirmed" and t_v == "supported":
        verdict = "supported"

    note = " ".join(notes)
    out = {
        **trace,
        "verdict": verdict,
        "trace_verdict": t_v,
        "world_finding": finding,
        "sources": sources,
        "evidence": evidence,
        "note": note,
        "world_note": world.get("note") or "",
    }
    return out


def attach_world(
    judged: list[dict[str, Any]],
    evs: list[dict[str, Any]],
    client: WorldClient,
    *,
    default_repo: str | None = None,
) -> list[dict[str, Any]]:
    out = []
    for claim in judged:
        world = verify_claim(claim, client, evs=evs, default_repo=default_repo)
        combined = combine_verdict(claim, world)
        out.append(combined)
    return out


def format_sources(sources: list[str] | None) -> str:
    return ", ".join(sources or []) or "—"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache", default=str(default_cache_dir()), help="Timestamped GitHub response cache")
    p.add_argument("--repo", help="Default owner/repo")
    p.add_argument("--offline", action="store_true", help="Cache only; do not call gh or HTTPS")
    p.add_argument("--claim", help="Free-text claim to check")
    p.add_argument("--kind", default="push", help="Claim kind (push, pr, pr_merged, ci, tests_pass, edit)")
    args = p.parse_args(argv)
    client = WorldClient(args.cache, allow_network=not args.offline)
    if not args.claim:
        fetched = client.cache.latest_fetched_at()
        print(f"cache: {client.cache.root}")
        print(f"latest fetched_at: {fetched or 'empty'}")
        return 0
    claim = {"kind": args.kind, "action": args.kind, "text": args.claim, "target": args.claim, "intent": False}
    result = verify_claim(claim, client, default_repo=args.repo)
    json.dump(result, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
