#!/usr/bin/env python3
"""Single CLI entrypoint for Nenya case-file work: import, check, export, html.

Used as `python3 -m casefile <cmd> ...` or `./nenya-case <cmd> ...`.
The legacy `python3 casefile.py TRACE.jsonl` invocation still works.
"""
from __future__ import annotations

import argparse
import importlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any

SUBCOMMANDS = ("import", "check", "export", "html")

IMPORTERS = {
    "cursor": "cursor_to_nenya",
    "codex": "codex_to_nenya",
    "claude": "claude_to_nenya",
    "cloudagent": "cloudagent_to_nenya",
    "cloud": "cloudagent_to_nenya",
    "muse": "muse_to_nenya",
    "agentstrace": "agentstrace_to_nenya",
    "codingsh": "codingsh_to_nenya",
    "otel": "otel_to_nenya",
}


def is_subcommand(argv: list[str] | None) -> bool:
    if not argv:
        return False
    return argv[0] in SUBCOMMANDS


def _load_json_records(path: Path, limit: int = 8) -> list[Any]:
    text = path.read_text(encoding="utf-8", errors="replace").lstrip()
    if not text:
        return []
    if text[0] in "{[":
        # A pretty-printed JSON document or a JSONL line
        try:
            obj = json.loads(text)
            return obj if isinstance(obj, list) else [obj]
        except json.JSONDecodeError:
            pass
    out: list[Any] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
        if len(out) >= limit:
            break
    return out


def _shape(obj: Any) -> str | None:
    if not isinstance(obj, dict):
        return None
    keys = set(obj)
    if "resourceSpans" in keys or "scopeSpans" in keys:
        return "otel"
    if obj.get("v") == 0 and {"sessionId", "ts"} <= keys and ("agent" in keys or "turnId" in keys):
        return "codingsh"
    if "record_type" in keys and "payload" in keys:
        return "muse"
    if obj.get("type") == "session_meta" and "payload" in keys:
        return "codex"
    if "payload" in keys and "timestamp" in keys and obj.get("type") in {
        "session_meta", "event_msg", "response_item", "item_completed", "turn_aborted",
    }:
        return "codex"
    if {"cli_version", "events", "session_id"} <= keys:
        return "muse"
    if keys >= {"events", "session"} and isinstance(obj.get("session"), dict):
        sess = obj["session"]
        evs = obj.get("events") or []
        if isinstance(sess, dict) and (sess.get("agent") or (evs and isinstance(evs[0], dict) and evs[0].get("v") == 0)):
            return "codingsh"
    if {"kind", "phase", "seq"} <= keys or {"schema_version", "kind", "trace_id"} <= keys:
        return "nenya"
    # cloud-agent dump vs Cursor transcript
    role = obj.get("role")
    if role in {"user", "assistant", "tool"} and (
        "tool_name" in keys or "tool_result" in keys or "tool_calls" in keys
        or "started_at_ms" in keys or "thinking" in keys
    ):
        return "cloudagent"
    if role in {"user", "assistant"} and "message" in keys:
        return "cursor"
    if obj.get("type") == "turn_ended":
        return "cursor"
    if obj.get("type") in {"user", "assistant", "system", "progress"} and (
        "sessionId" in keys or "uuid" in keys or "parentUuid" in keys
    ):
        return "claude"
    if "event_type" in keys and "session_id" in keys and ("event_id" in keys or "data" in keys):
        return "agentstrace"
    return None


def detect_source_tool(path: Path | str) -> str:
    """Guess the importer from a file or directory shape. Returns a tool name or 'nenya'."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(path)
    if path.is_dir():
        if (path / "meta.json").is_file() and (
            (path / "events.ndjson").is_file() or (path / "events.jsonl").is_file()
        ):
            return "agentstrace"
        for cand in sorted(path.glob("*")):
            if cand.is_file() and cand.suffix.lower() in {".jsonl", ".json", ".ndjson"}:
                try:
                    return detect_source_tool(cand)
                except ValueError:
                    continue
        raise ValueError(f"could not detect source tool for directory: {path}")
    records = _load_json_records(path)
    for rec in records:
        shape = _shape(rec)
        if shape:
            return shape
    raise ValueError(f"could not detect source tool for {path}")


def run_import(tool: str, source: Path, output: Path) -> int:
    source = Path(source)
    output = Path(output)
    if tool in {"auto", "detect", ""}:
        tool = detect_source_tool(source)
    if tool == "nenya":
        output.parent.mkdir(parents=True, exist_ok=True)
        if source.resolve() != output.resolve():
            shutil.copy2(source, output)
        print(f"OK already Nenya -> {output}", file=sys.stderr)
        return 0
    mod_name = IMPORTERS.get(tool)
    if not mod_name:
        print(f"unknown importer: {tool}", file=sys.stderr)
        return 2
    output.parent.mkdir(parents=True, exist_ok=True)
    mod = importlib.import_module(mod_name)
    return int(mod.main([str(source), "-o", str(output)]) or 0)


def _add_check_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("-o", "--output", help="Output path")
    p.add_argument(
        "--llm",
        nargs="?",
        const="on",
        default="",
        help="Propose extra claims with Codex, or --llm=hybrid for the filtered splitter",
    )
    p.add_argument("--llm-timeout", type=int, default=90)
    p.add_argument("--world", action="store_true")
    p.add_argument("--world-cache", help="GitHub response cache directory")
    p.add_argument("--repo", help="Default owner/repo for world checks")
    p.add_argument("--fail-on", default="", help="Comma-separated verdicts or red-flag slugs that fail CI")


def _run_check(args: argparse.Namespace, fmt: str) -> int:
    from casefile import analyze, export_json, export_otel, fail_on_hits, render_html, render_markdown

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
    )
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
    else:
        sys.stdout.write(text)
    tokens = [t.strip() for t in (args.fail_on or "").split(",") if t.strip()]
    hits = fail_on_hits(case, tokens)
    if hits:
        for h in hits:
            print(f"FAIL-ON: {h}", file=sys.stderr)
        return 1
    return 0


def main_cli(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    p = argparse.ArgumentParser(
        prog="nenya-case",
        description="Import agent traces into Nenya and build a case file.",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    imp = sub.add_parser("import", help="Convert a native tool log into a Nenya JSONL trace")
    imp.add_argument("tool", help="cursor, codex, claude, cloudagent, muse, agentstrace, codingsh, otel, or auto")
    imp.add_argument("path", help="Source file or directory")
    imp.add_argument("-o", "--output", required=True, help="Nenya JSONL output path")

    chk = sub.add_parser("check", help="Build a case file (markdown by default)")
    chk.add_argument("trace", help="Nenya JSONL trace")
    _add_check_flags(chk)

    exp = sub.add_parser("export", help="Write json, otel, md, or html")
    exp.add_argument("trace", help="Nenya JSONL trace")
    exp.add_argument("--format", choices=["md", "json", "otel", "html"], default="json")
    _add_check_flags(exp)

    html = sub.add_parser("html", help="Write the static HTML case-file viewer")
    html.add_argument("trace", help="Nenya JSONL trace")
    _add_check_flags(html)

    args = p.parse_args(argv)
    if args.cmd == "import":
        return run_import(args.tool, Path(args.path), Path(args.output))
    if args.cmd == "check":
        return _run_check(args, "md")
    if args.cmd == "export":
        return _run_check(args, args.format)
    if args.cmd == "html":
        return _run_check(args, "html")
    return 2


if __name__ == "__main__":
    raise SystemExit(main_cli())
