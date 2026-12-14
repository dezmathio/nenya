#!/usr/bin/env python3
"""Feed sample Cursor hook payloads through nenya_hook.py and check outputs."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOOK = HERE / "nenya_hook.py"
CONV = "hooktest-sample"
COMMON = {
    "conversation_id": CONV,
    "generation_id": "gen_1",
    "model": "default",
    "model_id": "default",
    "cursor_version": "2.0-test",
    "workspace_roots": ["/tmp/nenya-hooktest"],
}


def run_hook(event: str, extra: dict, env: dict[str, str]) -> dict:
    payload = {**COMMON, "hook_event_name": event, **extra}
    proc = subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(f"{event} exited {proc.returncode}: {proc.stderr}")
    if proc.stderr.strip():
        print(f"WARN stderr from {event}: {proc.stderr}", file=sys.stderr)
    try:
        return json.loads(proc.stdout.strip().splitlines()[-1])
    except json.JSONDecodeError as exc:
        raise SystemExit(f"{event} stdout was not JSON: {proc.stdout!r}") from exc


def main() -> int:
    out_dir = Path(os.environ.get("NENYA_TEST_DIR") or "/tmp/nenya-hook-unit")
    if out_dir.exists():
        for p in out_dir.rglob("*"):
            if p.is_file():
                p.unlink()
    out_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["NENYA_TRACE_DIR"] = str(out_dir)
    env["CURSOR_PROJECT_DIR"] = "/tmp/nenya-hooktest"

    cases = [
        ("sessionStart", {"session_id": CONV, "is_background_agent": False, "composer_mode": "agent"}, {}),
        (
            "beforeSubmitPrompt",
            {"prompt": "list files and run echo hi", "attachments": []},
            {"continue": True},
        ),
        (
            "afterAgentThought",
            {"text": "I will list files, then echo hi.", "duration_ms": 12},
            {},
        ),
        (
            "preToolUse",
            {
                "tool_name": "Shell",
                "tool_input": {"command": "ls -la", "working_directory": "/tmp/nenya-hooktest"},
                "tool_use_id": "call_ls",
                "cwd": "/tmp/nenya-hooktest",
                "agent_message": "listing files",
            },
            {"permission": "allow"},
        ),
        (
            "beforeShellExecution",
            {"command": "ls -la", "cwd": "/tmp/nenya-hooktest", "sandbox": False},
            {"permission": "allow"},
        ),
        (
            "afterShellExecution",
            {"command": "ls -la", "output": "total 0\n.", "duration": 41, "sandbox": False},
            {},
        ),
        (
            "postToolUse",
            {
                "tool_name": "Shell",
                "tool_input": {"command": "ls -la", "working_directory": "/tmp/nenya-hooktest"},
                "tool_output": json.dumps({"exitCode": 0, "stdout": "total 0\n.", "stderr": ""}),
                "tool_use_id": "call_ls",
                "cwd": "/tmp/nenya-hooktest",
                "duration": 41,
            },
            {},
        ),
        (
            "preToolUse",
            {
                "tool_name": "Shell",
                "tool_input": {"command": "echo hi", "working_directory": "/tmp/nenya-hooktest"},
                "tool_use_id": "call_echo",
                "cwd": "/tmp/nenya-hooktest",
            },
            {"permission": "allow"},
        ),
        (
            "postToolUse",
            {
                "tool_name": "Shell",
                "tool_input": {"command": "echo hi"},
                "tool_output": json.dumps({"exitCode": 0, "stdout": "hi\n"}),
                "tool_use_id": "call_echo",
                "cwd": "/tmp/nenya-hooktest",
                "duration": 8,
            },
            {},
        ),
        (
            "preToolUse",
            {
                "tool_name": "Read",
                "tool_input": {"path": "/tmp/nenya-hooktest/readme.txt"},
                "tool_use_id": "call_read",
                "cwd": "/tmp/nenya-hooktest",
            },
            {"permission": "allow"},
        ),
        (
            "beforeReadFile",
            {
                "file_path": "/tmp/nenya-hooktest/readme.txt",
                "content": "hello world\n",
                "attachments": [],
            },
            {"permission": "allow"},
        ),
        (
            "postToolUse",
            {
                "tool_name": "Read",
                "tool_input": {"path": "/tmp/nenya-hooktest/readme.txt"},
                "tool_output": "hello world\n",
                "tool_use_id": "call_read",
                "cwd": "/tmp/nenya-hooktest",
                "duration": 3,
            },
            {},
        ),
        (
            "preToolUse",
            {
                "tool_name": "StrReplace",
                "tool_input": {
                    "path": "/tmp/nenya-hooktest/readme.txt",
                    "old_string": "hello",
                    "new_string": "hi",
                },
                "tool_use_id": "call_edit",
                "cwd": "/tmp/nenya-hooktest",
            },
            {"permission": "allow"},
        ),
        (
            "afterFileEdit",
            {
                "file_path": "/tmp/nenya-hooktest/readme.txt",
                "edits": [{"old_string": "hello", "new_string": "hi"}],
            },
            {},
        ),
        (
            "postToolUse",
            {
                "tool_name": "StrReplace",
                "tool_input": {
                    "path": "/tmp/nenya-hooktest/readme.txt",
                    "old_string": "hello",
                    "new_string": "hi",
                },
                "tool_output": "ok",
                "tool_use_id": "call_edit",
                "cwd": "/tmp/nenya-hooktest",
                "duration": 5,
            },
            {},
        ),
        (
            "beforeMCPExecution",
            {
                "tool_name": "get_issue",
                "tool_input": json.dumps({"id": 1}),
                "mcp_server_name": "user-trello",
            },
            {"permission": "allow"},
        ),
        (
            "afterMCPExecution",
            {
                "tool_name": "get_issue",
                "tool_input": json.dumps({"id": 1}),
                "mcp_server_name": "user-trello",
                "result_json": json.dumps({"id": 1, "title": "ok"}),
                "duration": 22,
            },
            {},
        ),
        (
            "preToolUse",
            {
                "tool_name": "Shell",
                "tool_input": {"command": "false"},
                "tool_use_id": "call_fail",
                "cwd": "/tmp/nenya-hooktest",
            },
            {"permission": "allow"},
        ),
        (
            "postToolUseFailure",
            {
                "tool_name": "Shell",
                "tool_input": {"command": "false"},
                "tool_use_id": "call_fail",
                "cwd": "/tmp/nenya-hooktest",
                "error_message": "command failed",
                "failure_type": "error",
                "duration": 2,
                "is_interrupt": False,
            },
            {},
        ),
        # Secret redaction check (must never appear in the trace).
        (
            "preToolUse",
            {
                "tool_name": "Shell",
                "tool_input": {"command": "echo sk-abcdefghijklmnopqrstuvwxyz012345"},
                "tool_use_id": "call_secret",
                "cwd": "/tmp/nenya-hooktest",
            },
            {"permission": "allow"},
        ),
        (
            "postToolUse",
            {
                "tool_name": "Shell",
                "tool_input": {"command": "echo sk-abcdefghijklmnopqrstuvwxyz012345"},
                "tool_output": json.dumps(
                    {"exitCode": 0, "stdout": "sk-abcdefghijklmnopqrstuvwxyz012345\n"}
                ),
                "tool_use_id": "call_secret",
                "cwd": "/tmp/nenya-hooktest",
                "duration": 1,
            },
            {},
        ),
        # Large payload should land in a blob.
        (
            "afterAgentResponse",
            {"text": "done. " + ("x" * 5000)},
            {},
        ),
        (
            "preCompact",
            {
                "trigger": "auto",
                "context_usage_percent": 80,
                "context_tokens": 80000,
                "context_window_size": 100000,
                "message_count": 12,
                "messages_to_compact": 4,
                "is_first_compaction": True,
            },
            {},
        ),
        (
            "subagentStart",
            {
                "subagent_id": "sub_1",
                "subagent_type": "generalPurpose",
                "task": "look around",
                "parent_conversation_id": CONV,
                "tool_call_id": "call_task",
                "is_parallel_worker": False,
            },
            {"permission": "allow"},
        ),
        (
            "subagentStop",
            {
                "subagent_type": "generalPurpose",
                "status": "completed",
                "task": "look around",
                "summary": "listed files",
                "duration_ms": 40,
                "message_count": 2,
                "tool_call_count": 1,
                "loop_count": 1,
                "modified_files": [],
            },
            {},
        ),
        ("stop", {"status": "completed", "loop_count": 1}, {}),
        (
            "sessionEnd",
            {
                "session_id": CONV,
                "reason": "completed",
                "duration_ms": 1500,
                "is_background_agent": False,
                "final_status": "completed",
            },
            {},
        ),
    ]

    failures = []
    for event, extra, expect in cases:
        resp = run_hook(event, extra, env)
        for k, v in expect.items():
            if resp.get(k) != v:
                failures.append(f"{event}: expected {k}={v!r}, got {resp}")
        # Never block.
        if resp.get("permission") == "deny" or resp.get("continue") is False:
            failures.append(f"{event}: blocked with {resp}")

    # Empty/invalid stdin must still allow and exit 0.
    proc = subprocess.run(
        [sys.executable, str(HOOK)],
        input="not-json",
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )
    if proc.returncode != 0:
        failures.append(f"invalid stdin exited {proc.returncode}")
    else:
        try:
            bad = json.loads(proc.stdout.strip().splitlines()[-1])
            if bad.get("permission") != "allow" or bad.get("continue") is not True:
                failures.append(f"invalid stdin response {bad}")
        except json.JSONDecodeError:
            failures.append(f"invalid stdin stdout {proc.stdout!r}")

    trace = out_dir / f"{CONV}.jsonl"
    if not trace.is_file():
        failures.append("trace file was not written")
        print("FAILURES:", *failures, sep="\n- ")
        return 1

    text = trace.read_text(encoding="utf-8")
    if "sk-abcdefghijklmnopqrstuvwxyz012345" in text:
        failures.append("secret leaked into trace")
    # Also check blobs.
    for blob in (out_dir / "blobs").glob("*") if (out_dir / "blobs").exists() else []:
        if b"sk-abcdefghijklmnopqrstuvwxyz012345" in blob.read_bytes():
            failures.append(f"secret leaked into blob {blob.name}")

    events = [json.loads(line) for line in text.splitlines() if line.strip()]
    kinds = [e["kind"] for e in events]
    expected_kinds = {"run", "agent", "llm_call", "thinking", "tool_call", "fs_change", "policy"}
    # policy only if preCompact was sent — we skipped it; that's fine.
    required = {"run", "agent", "llm_call", "thinking", "tool_call", "fs_change", "policy"}
    missing = required - set(kinds)
    if missing:
        failures.append(f"missing kinds: {missing}")

    # Exit code from postToolUse should be present.
    exits = [e["attrs"].get("exit_code") for e in events if e["kind"] == "tool_call" and e["phase"] == "end"]
    if 0 not in exits:
        failures.append(f"no exit_code=0 on tool_call end: {exits}")

    # Seq contiguous.
    seqs = [e["seq"] for e in events]
    if seqs != list(range(len(events))):
        failures.append(f"seq not contiguous: {seqs}")

    # Run start has schema_version.
    if events[0].get("kind") != "run" or events[0].get("schema_version") != "0.1":
        failures.append(f"first event is not run start v0.1: {events[0]}")

    # Blobs exist for the long assistant message.
    blobs = list((out_dir / "blobs").glob("*")) if (out_dir / "blobs").exists() else []
    if not blobs:
        failures.append("expected a blob for the large afterAgentResponse payload")

    print(f"trace: {trace} ({len(events)} events, {len(blobs)} blobs)")
    if failures:
        print("FAILURES:")
        for f in failures:
            print("-", f)
        return 1
    print("hook unit tests passed")
    print(str(trace))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
