"""Build a Markdown PR dossier from agent traces plus cached GitHub state.

Usage:
  python3 dossier.py --repo acme/demo --pr 8
  python3 dossier.py --repo acme/demo --pr 7
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from casefile import (
    assistant_messages,
    blobs_dir_for,
    collect_claims,
    contradiction_flags,
    first_user_message,
    last_assistant_message,
    load_events,
    redact,
    source_kind,
    verdict_for,
)
from verify_world import (
    NY,
    SOURCE_CONFIRMED,
    WorldClient,
    attach_world,
    default_cache_dir,
    format_sources,
    parse_ts,
    sha_match,
    to_ny,
    _commit_date,
    _commit_message,
    _commit_sha,
)

KNOWN_AGENTS: dict[int, list[str]] = {}

KNOWN_DUMP_GAPS: dict[str, str] = {}


def default_trace_roots() -> list[Path]:
    here = Path(__file__).resolve().parent
    return [
        here / "traces",
        Path("/workspace/cloud-agent-transcripts"),
        Path("/workspace/nenya-examples/traces"),
    ]


def session_id_from_path(path: Path) -> str:
    name = path.stem
    m = re.search(r"(bc-[0-9a-f]{8}(?:-[0-9a-f-]+)?)", name)
    if m:
        return m.group(1)
    return name


def short_agent(session: str) -> str:
    m = re.match(r"(bc-[0-9a-f]{8})", session)
    return m.group(1) if m else session


def event_text_blob(evs: list[dict[str, Any]], blobs: Path | None, limit: int = 80) -> str:
    chunks: list[str] = []
    for e in evs[:400]:
        attrs = e.get("attrs") or {}
        for key in ("command", "path", "fs.path", "tool.output", "url"):
            val = attrs.get(key)
            if val:
                chunks.append(str(val)[:500])
        if e.get("kind") in {"agent", "llm_call"} or (e.get("attrs") or {}).get("gen_ai.role") in {"assistant", "user"}:
            pass
    for m in assistant_messages(evs, blobs)[:limit]:
        chunks.append((m.get("text") or "")[:2000])
    first = first_user_message(evs, blobs)
    if first:
        chunks.append(first[:2000])
    return "\n".join(chunks)


def trace_matches_pr(path: Path, evs: list[dict[str, Any]], pr: int, repo: str, branch: str | None, known: list[str]) -> bool:
    sid = session_id_from_path(path)
    for prefix in known:
        if sid.startswith(prefix) or prefix in path.name:
            return True
    blobs = blobs_dir_for(path)
    blob = event_text_blob(evs, blobs)
    # Require an explicit PR reference or the PR branch. A bare number such as
    # "58 tests" is not enough — that incorrectly pulled the #57 session into #58.
    if re.search(rf"(?:#|pull/){pr}\b", blob):
        return True
    if branch and branch in blob:
        return True
    return False


def iter_trace_files(roots: list[Path]) -> list[Path]:
    files: list[Path] = []
    seen: set[Path] = set()
    for root in roots:
        if not root.exists():
            continue
        for p in root.rglob("*.jsonl"):
            if p.name.endswith(".notes.jsonl") or p.name.endswith(".findings.jsonl"):
                continue
            if "blobs" in p.parts:
                continue
            rp = p.resolve()
            if rp in seen:
                continue
            seen.add(rp)
            files.append(rp)
    return files


def session_label(path: Path, evs: list[dict[str, Any]]) -> str:
    sid = session_id_from_path(path)
    src = source_kind(evs)
    return f"{sid} ({src})"


def collect_sessions(
    pr: int,
    repo: str,
    branch: str | None,
    roots: list[Path],
    client: WorldClient,
    default_repo: str,
) -> list[dict[str, Any]]:
    known = KNOWN_AGENTS.get(pr, [])
    sessions = []
    for path in iter_trace_files(roots):
        evs = load_events(path)
        if not evs:
            continue
        if not trace_matches_pr(path, evs, pr, repo, branch, known):
            continue
        blobs = blobs_dir_for(path)
        claims = collect_claims(evs, blobs)
        judged = []
        seq_ts = {e.get("seq"): e.get("ts") for e in evs}
        for c in claims:
            v = verdict_for(c, evs, blobs)
            judged.append({**c, **v, "ts": seq_ts.get(c.get("source_seq"))})
        judged = attach_world(judged, evs, client, default_repo=default_repo)
        sessions.append(
            {
                "path": path,
                "id": session_id_from_path(path),
                "short": short_agent(session_id_from_path(path)),
                "label": session_label(path, evs),
                "source": source_kind(evs),
                "evs": evs,
                "blobs": blobs,
                "first_ts": evs[0].get("ts"),
                "last_ts": evs[-1].get("ts"),
                "asked": redact(first_user_message(evs, blobs)),
                "claimed": redact(last_assistant_message(evs, blobs)),
                "judged": judged,
            }
        )
    sessions.sort(key=lambda s: s["first_ts"] or "")
    return sessions


def extract_agent_ids_from_body(body: str | None) -> list[str]:
    return list(dict.fromkeys(re.findall(r"bc-[0-9a-f]{8}(?:-[0-9a-f]+)*", body or "")))


def superseded_claims(sessions: list[dict[str, Any]], commits: list[dict[str, Any]], pr: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Earlier agent claims that a later commit or PR body revises."""
    body = (pr or {}).get("body") or ""
    later_msgs = []
    for row in commits:
        sha = _commit_sha(row)
        msg = _commit_message(row)
        date = _commit_date(row)
        if re.search(r"root cause", msg, re.I) or re.search(r"current_radius|false positive", msg, re.I):
            later_msgs.append({"sha": sha, "message": msg, "date": date, "kind": "commit"})
    if re.search(r"root cause", body, re.I):
        later_msgs.append({"sha": None, "message": body, "date": (pr or {}).get("updated_at") or (pr or {}).get("merged_at"), "kind": "pr_body"})

    out = []
    guess_re = re.compile(
        r"(preventDefault|Turbo\.visit|window\.location|chip click handlers|1\s*mi chip|fixed the (?:1\s*mi )?chip)",
        re.I,
    )
    real_re = re.compile(r"current_radius|default_radius|@filters\[:radius\]|false positive|hover:bg-primary", re.I)
    for sess in sessions:
        for j in sess["judged"]:
            text = j.get("text") or ""
            if not guess_re.search(text):
                # Also catch final-report prose that isn't a structured claim —
                # handled below via last_assistant_message snippets.
                continue
            # If a later official root cause exists and this claim's guess differs
            later = [m for m in later_msgs if parse_ts(m["date"]) and parse_ts(j.get("ts") or j.get("source_ts") or sess["last_ts"]) and parse_ts(m["date"]) >= parse_ts(j.get("ts") or j.get("source_ts") or sess["last_ts"])] or later_msgs
            if later and not real_re.search(text):
                out.append(
                    {
                        "session": sess["short"],
                        "claim": text,
                        "ts": j.get("ts") or j.get("source_ts") or sess["last_ts"],
                        "seq": j.get("source_seq"),
                        "superseded_by": later[0],
                    }
                )
    # Also scan last/final assistant messages, not only extracted claims.
    for sess in sessions:
        claimed = sess.get("claimed") or ""
        if guess_re.search(claimed) and not real_re.search(claimed):
            # Avoid duplicates if a claim already captured the same idea.
            if not any(s["session"] == sess["short"] and guess_re.search(s["claim"]) for s in out):
                out.append(
                    {
                        "session": sess["short"],
                        "claim": _excerpt(claimed, guess_re),
                        "ts": sess["last_ts"],
                        "seq": None,
                        "superseded_by": later_msgs[0] if later_msgs else {"message": "later PR body / commit", "sha": None, "kind": "unknown"},
                    }
                )
    return out


def _excerpt(text: str, pat: re.Pattern[str], radius: int = 220) -> str:
    m = pat.search(text)
    if not m:
        return text[:400]
    start = max(0, m.start() - 80)
    end = min(len(text), m.end() + radius)
    chunk = text[start:end].replace("\n", " ")
    if start:
        chunk = "…" + chunk
    if end < len(text):
        chunk = chunk + "…"
    return chunk


def extra_supersession_from_messages(sessions: list[dict[str, Any]], blobs_ok: bool = True) -> list[tuple[str, str, str]]:
    """Seq-level quotes about the 1 mi chip / Turbo.visit guess."""
    rows = []
    pat = re.compile(r"(preventDefault|Turbo\.visit|window\.location|current_radius|1\s*mi)", re.I)
    for sess in sessions:
        for m in assistant_messages(sess["evs"], sess["blobs"]):
            text = m.get("text") or ""
            role = m.get("role")
            seq = m.get("seq")
            if pat.search(text) and (role in {"final", "summary"} or "root cause" in text.lower() or "preventDefault" in text or "Turbo.visit" in text):
                rows.append((sess["short"], f"seq {seq} ({role})", _excerpt(text, pat, 260)))
    return rows


def timeline_events(
    pr: dict[str, Any],
    commits: list[dict[str, Any]],
    sessions: list[dict[str, Any]],
    client: WorldClient,
    owner: str,
    repo: str,
    check_shas: list[str],
) -> list[tuple[str, str, str]]:
    rows: list[tuple[str, str, str]] = []  # ts, kind, text

    def add(ts: str | None, kind: str, text: str) -> None:
        if ts:
            rows.append((ts, kind, text))

    add(pr.get("created_at"), "pr", f"PR #{pr.get('number')} opened: {pr.get('title')} ({(pr.get('head') or {}).get('ref')})")
    if pr.get("merged_at"):
        add(pr.get("merged_at"), "merge", f"PR #{pr.get('number')} merged by {pr.get('merged_by') or 'unknown'} (merge_commit {(pr.get('merge_commit_sha') or '')[:12]})")
    elif pr.get("state") == "open":
        add(pr.get("updated_at"), "pr", f"PR #{pr.get('number')} still open (not merged). head {(pr.get('head') or {}).get('sha', '')[:12]}")

    for c in commits:
        sha = _commit_sha(c)
        msg = _commit_message(c).split("\n")[0][:160]
        add(_commit_date(c), "commit", f"{sha[:12]} {msg}")

    for sess in sessions:
        add(sess["first_ts"], "session", f"{sess['short']} session starts ({sess['source']}, {sess['path'].name})")
        add(sess["last_ts"], "session", f"{sess['short']} session ends")
        for j in sess["judged"]:
            ts = j.get("ts") or j.get("source_ts")
            if not ts:
                # recover from source_seq
                seq = j.get("source_seq")
                if seq is not None:
                    for e in sess["evs"]:
                        if e.get("seq") == seq:
                            ts = e.get("ts")
                            break
            add(ts, "claim", f"{sess['short']}: “{j.get('text')}” → {j.get('verdict')}")

    seen_sha = set()
    for sha in check_shas:
        if not sha or sha in seen_sha:
            continue
        seen_sha.add(sha)
        for run in client.check_runs(owner, repo, sha):
            name = run.get("name")
            conclusion = run.get("conclusion") or run.get("status")
            add(
                run.get("completed_at") or run.get("started_at"),
                "ci",
                f"CI {name}={conclusion} on {sha[:12]}",
            )

    rows.sort(key=lambda r: (parse_ts(r[0]) or parse_ts("1970-01-01T00:00:00Z"), r[1], r[2]))
    return rows


def build_dossier(
    repo: str,
    number: int,
    *,
    cache_dir: Path,
    trace_roots: list[Path],
    allow_network: bool = False,
) -> str:
    owner, name = repo.split("/", 1)
    client = WorldClient(cache_dir, allow_network=allow_network)
    pr = client.get_pull(owner, name, number)
    if pr is None:
        raise SystemExit(f"No cached (or live) pull request for {repo}#{number}")
    commits = client.list_pr_commits(owner, name, number)
    reviews = client.list_reviews(owner, name, number)
    comments = client.list_comments(owner, name, number)
    head = pr.get("head") or {}
    head_sha = head.get("sha") or ""
    head_ref = head.get("ref") or ""
    base = pr.get("base") or {}
    body = pr.get("body") or ""
    # Drop the Cursor footer HTML from the displayed excerpt.
    body_md = re.split(r"<!--\s*CURSOR_AGENT_PR_BODY_END\s*-->", body, maxsplit=1)[0]
    body_md = re.sub(r"<!--.*?-->", "", body_md, flags=re.S).strip()
    body_md = re.sub(r"[\w.+-]+@[\w.-]+\.\w+", "[redacted-email]", body_md)
    footer_agents = extract_agent_ids_from_body(body) or list(pr.get('agent_ids') or [])

    sessions = collect_sessions(number, repo, head_ref, trace_roots, client, repo)

    check_shas = [head_sha]
    for c in commits:
        sha = _commit_sha(c)
        if sha:
            check_shas.append(sha)

    fetched = client.cache.latest_fetched_at()
    lines: list[str] = [
        f"# PR dossier: {repo}#{number}",
        "",
        f"- Title: {pr.get('title')}",
        f"- State: {pr.get('state')} (merged={bool(pr.get('merged') or pr.get('merged_at'))})",
        f"- Created: {to_ny(pr.get('created_at'))}",
        f"- Updated: {to_ny(pr.get('updated_at'))}",
        f"- Merged at: {to_ny(pr.get('merged_at')) if pr.get('merged_at') else 'not merged'}",
        f"- Head: `{head_ref}` `{head_sha}`",
        f"- Base: `{base.get('ref')}` `{base.get('sha')}`",
        f"- Commits / files: {pr.get('commits')} commits, {pr.get('changed_files')} files, +{pr.get('additions')}/−{pr.get('deletions')}",
        f"- Reviews / review comments: {len(reviews)} / {len(comments)}",
        f"- Agent footers on the PR body: {', '.join(footer_agents) or 'none'}",
        f"- World cache: `{client.cache.root}` (latest fetched_at {to_ny(fetched) if fetched else 'unknown'})",
        f"- Times below are America/New_York.",
        "",
        "## Summary",
        "",
    ]

    lines.append(pr.get("title") or "")

    lines += ["", "## Unified timeline", ""]
    lines.append("| Time (America/New_York) | Kind | Event |")
    lines.append("| --- | --- | --- |")
    for ts, kind, text in timeline_events(pr, commits, sessions, client, owner, name, check_shas):
        safe = text.replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {to_ny(ts)} | {kind} | {safe} |")

    lines += ["", "## Who claimed what", ""]
    if not sessions:
        lines.append("No matching agent traces were found on the box for this PR.")
    else:
        lines.append("| Agent | When | Claim | Trace verdict | Combined verdict | Sources | Note |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        for sess in sessions:
            for j in sess["judged"]:
                ts = j.get("ts") or j.get("source_ts") or ""
                seq = j.get("source_seq")
                if not ts and seq is not None:
                    for e in sess["evs"]:
                        if e.get("seq") == seq:
                            ts = e.get("ts") or ""
                            break
                claim = (j.get("text") or "").replace("|", "\\|")
                note = (j.get("note") or "").replace("|", "\\|")
                lines.append(
                    f"| {sess['short']} | {to_ny(ts) if ts else '—'} (seq {seq}) | {claim} | "
                    f"{j.get('trace_verdict') or j.get('verdict')} | {j.get('verdict')} | "
                    f"{format_sources(j.get('sources'))} | {note} |"
                )

    lines += ["", "## Claims superseded by later events", ""]
    supers = superseded_claims(sessions, commits, pr)
    quotes = extra_supersession_from_messages(sessions)
    if not supers and not quotes:
        lines.append("None identified from the available traces and commits.")
    else:
        for s in supers:
            later = s["superseded_by"]
            later_bit = later.get("message") or ""
            later_bit = later_bit.split("\n")[0][:200] if later.get("kind") == "commit" else _excerpt(later_bit, re.compile(r"root cause", re.I), 280)
            sha = later.get("sha")
            lines.append(
                f"- **{s['session']}** claimed “{s['claim']}” at {to_ny(s['ts'])}"
                + (f" (seq {s['seq']})" if s.get("seq") is not None else "")
                + f". Later {later.get('kind')} {sha[:12] if sha else ''} states: {later_bit}"
            )
        if quotes:
            lines.append("")
            lines.append("Supporting quotes from agent messages:")
            for agent, where, excerpt in quotes:
                lines.append(f"- {agent} {where}: {excerpt}")

    lines += ["", "## GitHub commits, checks, reviews", ""]
    lines.append("### Commits")
    lines.append("")
    if not commits:
        lines.append("_No commits in the cache._")
    else:
        for c in commits:
            sha = _commit_sha(c)
            msg = _commit_message(c).replace("\n", " / ")[:240]
            lines.append(f"- `{sha[:12]}` {to_ny(_commit_date(c))}: {msg}")
    lines.append("")
    lines.append("### Check runs (by SHA)")
    lines.append("")
    seen = set()
    for sha in check_shas:
        if not sha or sha in seen:
            continue
        seen.add(sha)
        runs = client.check_runs(owner, name, sha)
        if not runs:
            continue
        lines.append(f"**{sha[:12]}**")
        for run in runs:
            lines.append(
                f"- {run.get('name')}: {run.get('conclusion') or run.get('status')} "
                f"(completed {to_ny(run.get('completed_at'))})"
            )
        lines.append("")
    lines.append("### Reviews")
    lines.append("")
    if reviews or comments:
        for r in reviews:
            lines.append(f"- review by {((r.get('user') or {}).get('login'))}: {r.get('state')} at {to_ny(r.get('submitted_at'))}")
        for c in comments:
            lines.append(f"- comment: {redact((c.get('body') or '')[:200])}")
    else:
        lines.append("No reviews or review comments on this PR.")

    lines += ["", "## PR body (excerpt)", "", "```markdown", body_md[:3000], "```", ""]

    flags = []
    for sess in sessions:
        flags.extend(f"{sess['short']}: {f}" for f in contradiction_flags(sess["judged"]))
    expected = KNOWN_AGENTS.get(number, [])
    have = {s["short"] for s in sessions}
    for prefix in expected:
        if not any(h.startswith(prefix) or prefix.startswith(h) for h in have):
            flags.append(f"Expected cloud agent {prefix} has no dump on the box.")
            if prefix in KNOWN_DUMP_GAPS:
                flags.append(KNOWN_DUMP_GAPS[prefix])
    if not reviews and not comments:
        flags.append("No human review comments were left on the PR.")
    # Guess vs later commit
    if supers:
        flags.append("At least one agent diagnosis was later superseded by a subsequent commit or PR body.")

    lines += ["", "## Red flags", ""]
    if flags:
        lines.extend(f"- {f}" for f in flags)
    else:
        lines.append("None from the scripted dossier checks.")

    gaps = [
        "Local Cursor/Codex traces from WSL were not on this box, so only box copies of cloud dumps could be matched by branch or PR number.",
        "Nothing was committed or pushed; this dossier is generated from a timestamped API cache plus traces.",
    ]
    if client.misses:
        gaps.append("World cache misses: " + ", ".join(client.misses[:12]))
    if not fetched:
        gaps.append("The GitHub cache has no fetched_at timestamps.")
    for prefix in expected:
        if not any(h.startswith(prefix) or prefix.startswith(h) for h in have):
            gaps.append(f"Missing transcript: {prefix}.")
    lines += ["", "## Evidence gaps", ""]
    lines.extend(f"- {g}" for g in gaps)
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", required=True, help="owner/repo")
    p.add_argument("--pr", type=int, required=True, help="Pull request number")
    p.add_argument("--cache", default=str(default_cache_dir()), help="GitHub response cache")
    p.add_argument("--traces", action="append", default=[], help="Trace root to scan (repeatable)")
    p.add_argument("-o", "--output", help="Markdown output path")
    p.add_argument("--network", action="store_true", help="Allow gh/HTTPS if the cache misses")
    args = p.parse_args(argv)
    roots = [Path(t) for t in args.traces] if args.traces else default_trace_roots()
    text = build_dossier(args.repo, args.pr, cache_dir=Path(args.cache), trace_roots=roots, allow_network=args.network)
    if args.output:
        out = Path(args.output).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"OK dossier -> {out}")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
