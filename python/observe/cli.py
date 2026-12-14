from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from observe.validate import validate_file


def cmd_lint(args: argparse.Namespace) -> int:
    from observe.lint.engine import health_score, lint_trace, load_events, write_findings

    path = Path(args.path)
    if not path.is_file():
        print(f"not found: {path}", file=sys.stderr)
        return 1
    events = load_events(path)
    findings = lint_trace(events)
    score = health_score(findings)
    out = write_findings(path, findings, in_place=args.in_place)
    for f in findings:
        print(f"[{f.severity}] {f.detector}: {f.title}")
    print(f"health_score={score} findings={len(findings)} -> {out}")
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    from observe.lint.engine import health_score, lint_trace, load_events

    path = Path(args.path)
    events = load_events(path)
    findings = lint_trace(events)
    score = health_score(findings)
    threshold = args.fail_on
    order = {"low": 1, "medium": 2, "high": 3}
    min_level = order.get(threshold, 3)
    bad = [f for f in findings if order.get(f.severity, 0) >= min_level]
    print(f"health_score={score} failing>={threshold}: {len(bad)}")
    for f in bad:
        print(f"  [{f.severity}] {f.title}")
    return 1 if bad else 0


def cmd_narrate(args: argparse.Namespace) -> int:
    from observe.narrate.engine import run_narrate, write_notes

    path = Path(args.path)
    notes = run_narrate(path, mode=args.mode)
    out = write_notes(path, notes)
    for n in notes:
        cites = ", ".join(n.get("span_ids", [])[:3])
        print(f"[{n.get('severity')}] {n.get('text')[:80]}… ({cites})")
    print(f"notes={len(notes)} -> {out}")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    path = Path(args.path)
    errors = validate_file(path)
    if errors:
        for e in errors:
            print(e, file=sys.stderr)
        print(f"INVALID ({len(errors)} issues)", file=sys.stderr)
        return 1
    print(f"OK: {path}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    from observe.sandbox import run_sandbox_task

    if getattr(args, "skip_build", False):
        os.environ["OBSERVE_SKIP_BUILD"] = "1"
    task = args.task
    workspace = Path(args.workspace).resolve()
    if not workspace.is_dir():
        print(f"workspace not found: {workspace}", file=sys.stderr)
        return 1
    trace_out = Path(args.trace_out).resolve() if args.trace_out else workspace / "observe" / "run.jsonl"
    allowlist = [h.strip() for h in (args.allow_hosts or "").split(",") if h.strip()]
    return run_sandbox_task(
        task=task,
        workspace=workspace,
        trace_out=trace_out,
        max_steps=args.max_steps,
        max_seconds=args.max_seconds,
        allow_hosts=allowlist,
        provider_mode=args.provider,
        image=args.image,
    )


def cmd_agent(args: argparse.Namespace) -> int:
    from observe.agent.runner import run_reference_agent

    workspace = Path(args.workspace).resolve()
    trace_out = Path(args.trace_out).resolve()
    allowlist = [h.strip() for h in (args.allow_hosts or "").split(",") if h.strip()]
    return run_reference_agent(
        workspace=workspace,
        trace_out=trace_out,
        task=args.task,
        max_steps=args.max_steps,
        allow_hosts=allowlist,
    )


def cmd_demo_artifacts(args: argparse.Namespace) -> int:
    """Regenerate committed demo trace + lint + narrate (local agent, no Docker)."""
    repo_root = Path(__file__).resolve().parents[2]
    demo = repo_root / "examples" / "demo-checkout"
    trace_out = repo_root / "examples" / "traces" / "scripted-demo.jsonl"
    trace_out.parent.mkdir(parents=True, exist_ok=True)
    os.environ["OBSERVE_PROVIDER"] = "scripted"
    agent_ns = argparse.Namespace(
        workspace=str(demo),
        trace_out=str(trace_out),
        task="demo-checkout",
        max_steps=50,
        allow_hosts="pypi.org",
    )
    code = cmd_agent(agent_ns)
    if code != 0:
        return code
    cmd_lint(argparse.Namespace(path=str(trace_out), in_place=False))
    cmd_narrate(argparse.Namespace(path=str(trace_out), mode="scripted"))
    return 0


def cmd_demo_scripted(args: argparse.Namespace) -> int:
    repo_root = Path(__file__).resolve().parents[2]
    demo = repo_root / "examples" / "demo-checkout"
    trace_out = repo_root / "examples" / "traces" / "scripted-demo.jsonl"
    trace_out.parent.mkdir(parents=True, exist_ok=True)
    if trace_out.exists():
        trace_out.unlink()
    blobs = trace_out.parent / "blobs"
    if blobs.is_dir():
        for p in blobs.iterdir():
            p.unlink()
    os.environ.setdefault("OBSERVE_PROVIDER", "scripted")
    code = cmd_run(
        argparse.Namespace(
            task="demo-checkout",
            workspace=str(demo),
            trace_out=str(trace_out),
            max_steps=40,
            max_seconds=120,
            allow_hosts="pypi.org",
            provider="scripted",
            image=args.image,
            skip_build=getattr(args, "skip_build", False),
        )
    )
    if code != 0:
        return code
    lint_ns = argparse.Namespace(path=str(trace_out), in_place=False)
    cmd_lint(lint_ns)
    narr_ns = argparse.Namespace(path=str(trace_out), mode="scripted")
    cmd_narrate(narr_ns)
    return 0


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="observe", description="Agent run observability CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="Validate a JSONL trace file")
    p_val.add_argument("path", help="Path to run.jsonl")
    p_val.set_defaults(func=cmd_validate)

    p_run = sub.add_parser("run", help="Run a task in the Docker sandbox")
    p_run.add_argument("task", help="Task name (e.g. demo-checkout)")
    p_run.add_argument("--workspace", default=".", help="Host workspace directory to mount")
    p_run.add_argument("--trace-out", default=None, help="Host path for run.jsonl")
    p_run.add_argument("--max-steps", type=int, default=30)
    p_run.add_argument("--max-seconds", type=int, default=300)
    p_run.add_argument("--allow-hosts", default="", help="Comma-separated egress allowlist")
    p_run.add_argument("--provider", default=os.environ.get("OBSERVE_PROVIDER", "scripted"))
    p_run.add_argument("--image", default="observe-sandbox:local")
    p_run.add_argument("--skip-build", action="store_true", help="Skip docker build if image exists")
    p_run.set_defaults(func=cmd_run)

    p_agent = sub.add_parser("agent", help="Run reference agent locally (no Docker)")
    p_agent.add_argument("--workspace", required=True)
    p_agent.add_argument("--trace-out", required=True)
    p_agent.add_argument("--task", default="demo-checkout")
    p_agent.add_argument("--max-steps", type=int, default=30)
    p_agent.add_argument("--allow-hosts", default="pypi.org")
    p_agent.set_defaults(func=cmd_agent)

    p_demo = sub.add_parser("demo-scripted", help="Regenerate examples/traces/scripted-demo.jsonl")
    p_demo.add_argument("--image", default="observe-sandbox:local")
    p_demo.add_argument("--skip-build", action="store_true")
    p_demo.set_defaults(func=cmd_demo_scripted)

    p_art = sub.add_parser("demo-artifacts", help="Regenerate demo trace + findings + notes locally")
    p_art.set_defaults(func=cmd_demo_artifacts)

    p_lint = sub.add_parser("lint", help="Run linters on a trace")
    p_lint.add_argument("path")
    p_lint.add_argument("--in-place", action="store_true", help="Write findings into trace file")
    p_lint.set_defaults(func=cmd_lint)

    p_check = sub.add_parser("check", help="CI gate on linter severity")
    p_check.add_argument("path")
    p_check.add_argument("--fail-on", default="high", choices=["low", "medium", "high"])
    p_check.set_defaults(func=cmd_check)

    p_narr = sub.add_parser("narrate", help="Generate observer notes")
    p_narr.add_argument("path")
    p_narr.add_argument("--mode", default=None, help="scripted|openai|anthropic")
    p_narr.set_defaults(func=cmd_narrate)

    args = parser.parse_args(argv)
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
