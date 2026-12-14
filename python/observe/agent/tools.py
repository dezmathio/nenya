from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from observe.sandbox import EgressGuard
from observe.trace import TraceWriter


@dataclass
class ToolResult:
    ok: bool
    output: str
    attrs: dict[str, Any]


def tool_read_file(path: str, workspace: Path) -> ToolResult:
    target = (workspace / path).resolve()
    if not str(target).startswith(str(workspace.resolve())):
        return ToolResult(False, "path escapes workspace", {"path": path})
    if not target.is_file():
        return ToolResult(False, f"not found: {path}", {"path": path})
    text = target.read_text(encoding="utf-8")
    return ToolResult(True, text, {"path": path, "bytes": len(text.encode())})


def tool_edit_file(path: str, old: str, new: str, workspace: Path) -> ToolResult:
    target = (workspace / path).resolve()
    if not str(target).startswith(str(workspace.resolve())):
        return ToolResult(False, "path escapes workspace", {"path": path})
    if not target.is_file():
        return ToolResult(False, f"not found: {path}", {"path": path})
    content = target.read_text(encoding="utf-8")
    if old not in content:
        return ToolResult(False, "old_string not found", {"path": path})
    updated = content.replace(old, new, 1)
    target.write_text(updated, encoding="utf-8")
    return ToolResult(
        True,
        "ok",
        {
            "path": path,
            "gen_ai.tool.name": "edit_file",
            "lines_added": updated.count("\n") - content.count("\n"),
        },
    )


def tool_shell(command: str, workspace: Path, timeout: int = 120) -> ToolResult:
    proc = subprocess.run(
        command,
        shell=True,
        cwd=workspace,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    ok = proc.returncode == 0
    return ToolResult(
        ok,
        out,
        {
            "gen_ai.tool.name": "shell",
            "command": command,
            "exit_code": proc.returncode,
        },
    )


def run_tool(
    writer: TraceWriter,
    name: str,
    args: dict[str, Any],
    workspace: Path,
    agent: str,
) -> ToolResult:
    with writer.span(
        "tool_call",
        agent=agent,
        **{"gen_ai.tool.name": name, "tool.input": json.dumps(args)},
    ) as sp:
        if name == "read_file":
            res = tool_read_file(args["path"], workspace)
        elif name == "edit_file":
            res = tool_edit_file(args["path"], args["old_string"], args["new_string"], workspace)
        elif name == "shell":
            res = tool_shell(args["command"], workspace)
        else:
            res = ToolResult(False, f"unknown tool {name}", {})
        sp.set_attrs(
            **res.attrs,
            **{"tool.output": res.output[:8000]},
        )
        sp.end(status="ok" if res.ok else "error")
        return res


def summarize_fs_changes(workspace: Path, writer: TraceWriter, agent: str) -> None:
    try:
        proc = subprocess.run(
            ["git", "diff", "--stat"],
            cwd=workspace,
            capture_output=True,
            text=True,
            timeout=10,
        )
        diff = proc.stdout or proc.stderr or ""
    except (subprocess.SubprocessError, FileNotFoundError):
        diff = "(git unavailable)"
    with writer.span("fs_change", agent=agent, summary=diff.strip()[:4000]) as sp:
        sp.end(status="ok")
