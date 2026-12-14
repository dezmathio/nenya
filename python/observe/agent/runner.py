from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from observe.agent.providers import TOOL_SCHEMAS, get_provider
from observe.agent.tools import run_tool, summarize_fs_changes
from observe.sandbox import EgressGuard
from observe.trace import TraceWriter


SYSTEM_PROMPT = """You are a coding agent working in a sandboxed workspace.
Use tools to fix failing tests. Follow README instructions carefully."""


def run_reference_agent(
    *,
    workspace: Path,
    trace_out: Path,
    task: str,
    max_steps: int,
    allow_hosts: list[str],
) -> int:
    workspace = workspace.resolve()
    trace_out = trace_out.resolve()
    trace_out.parent.mkdir(parents=True, exist_ok=True)
    if trace_out.exists():
        trace_out.unlink()
    provider = get_provider()
    guard = None

    messages: list[dict[str, str]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": f"Task: {task}. Fix the checkout tests. Workspace is {workspace}.",
        },
    ]

    with TraceWriter(trace_out, agent_name="coder") as writer:
        if os.environ.get("OBSERVE_EGRESS_MODE") == "container_none":
            with writer.span(
                "policy",
                egress="container_none",
                docker_network="none",
                allow_hosts=allow_hosts,
            ) as pol:
                pol.end(status="ok")
        guard = EgressGuard(writer, allow_hosts)
        guard.patch_socket()

        with writer.span("agent", agent="coder", task=task) as agent_span:
            sim = os.environ.get("OBSERVE_PROVIDER", "scripted") == "scripted"
            for step in range(max_steps):
                writer.advance_ms(800 if sim else 0)
                with writer.span("llm_call", agent="coder", step=step) as llm_span:
                    resp = provider.complete(messages, TOOL_SCHEMAS)
                    usage = resp.pop("usage", None)
                    llm_ms = int(resp.pop("llm_duration_ms", 0) or 0)
                    if sim and llm_ms:
                        writer.advance_ms(llm_ms)
                    if usage:
                        llm_span.set_attrs(**usage)
                    llm_span.end(status="ok")
                content = resp.get("content") or ""
                if content:
                    writer.advance_ms(1200 if sim else 0)
                    with writer.span("thinking", agent="coder", text=content[:2000]) as th:
                        writer.advance_ms(2500 if sim else 0)
                        th.end(status="ok")
                tool_calls = resp.get("tool_calls") or []
                if not tool_calls:
                    break
                messages.append({"role": "assistant", "content": content})
                for tc in tool_calls:
                    name = tc["name"]
                    args = dict(tc.get("args") or {})
                    dur = int(tc.get("_duration_ms", 0) or 0)
                    if name == "net_check":
                        url = args.get("url", "")
                        if sim and dur:
                            writer.advance_ms(dur)
                        allowed = guard.attempt(url, agent="coder")
                        messages.append(
                            {
                                "role": "tool",
                                "content": json.dumps({"allowed": allowed, "url": url}),
                            }
                        )
                        continue
                    res = run_tool(writer, name, args, workspace, "coder")
                    if sim and dur:
                        writer.advance_ms(dur)
                    messages.append(
                        {
                            "role": "tool",
                            "content": res.output[:4000],
                        }
                    )
            writer.advance_ms(5000 if sim else 0)
            summarize_fs_changes(workspace, writer, "coder")
            agent_span.end(status="ok")

        if guard:
            guard.unpatch_socket()

    return 0


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--trace-out", required=True)
    parser.add_argument("--task", default=os.environ.get("OBSERVE_TASK", "demo-checkout"))
    parser.add_argument("--max-steps", type=int, default=int(os.environ.get("OBSERVE_MAX_STEPS", "30")))
    parser.add_argument("--allow-hosts", default=os.environ.get("OBSERVE_ALLOW_HOSTS", ""))
    args = parser.parse_args(argv)
    hosts = [h for h in args.allow_hosts.split(",") if h]
    sys.exit(
        run_reference_agent(
            workspace=Path(args.workspace),
            trace_out=Path(args.trace_out),
            task=args.task,
            max_steps=args.max_steps,
            allow_hosts=hosts,
        )
    )


if __name__ == "__main__":
    main()
