from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

from observe.trace import TraceWriter


def _is_docker_available() -> bool:
    try:
        subprocess.run(
            ["docker", "info"],
            capture_output=True,
            check=True,
            timeout=10,
        )
        return True
    except (subprocess.SubprocessError, FileNotFoundError, OSError):
        return False


def _docker_build(image: str, dockerfile: Path, context: Path) -> None:
    if os.environ.get("OBSERVE_SKIP_BUILD", "").lower() in ("1", "true", "yes"):
        return
    subprocess.run(
        ["docker", "build", "-t", image, "-f", str(dockerfile), str(context)],
        check=True,
    )


def run_sandbox_task(
    *,
    task: str,
    workspace: Path,
    trace_out: Path,
    max_steps: int,
    max_seconds: int,
    allow_hosts: list[str],
    provider_mode: str,
    image: str,
) -> int:
    if not _is_docker_available():
        print("Docker is not available; run `observe agent` locally instead.", file=sys.stderr)
        return 2

    repo_root = Path(__file__).resolve().parents[2]
    dockerfile = repo_root / "docker" / "Dockerfile.sandbox"
    if not dockerfile.is_file():
        print(f"Missing {dockerfile}", file=sys.stderr)
        return 1

    _docker_build(image, dockerfile, repo_root)

    trace_out.parent.mkdir(parents=True, exist_ok=True)
    host_trace = trace_out.resolve()
    host_trace.parent.mkdir(parents=True, exist_ok=True)
    if host_trace.exists():
        host_trace.unlink()

    container_trace = Path("/observe-out/run.jsonl")
    env = {
        "OBSERVE_PROVIDER": provider_mode,
        "OBSERVE_TASK": task,
        "OBSERVE_MAX_STEPS": str(max_steps),
        "OBSERVE_ALLOW_HOSTS": ",".join(allow_hosts),
        "OBSERVE_EGRESS_MODE": "container_none",
        "PYTHONPATH": "/opt/observe/python",
    }
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        if os.environ.get(key):
            env[key] = os.environ[key]

    cmd = [
        "docker",
        "run",
        "--rm",
        "--network=none",
        f"--cpus={os.environ.get('OBSERVE_CPUS', '1')}",
        f"--memory={os.environ.get('OBSERVE_MEMORY', '512m')}",
        "-v",
        f"{workspace.resolve()}:/task:rw",
        "-v",
        f"{host_trace.parent}:/observe-out:rw",
        "-v",
        f"{repo_root / 'python'}:/opt/observe/python:ro",
        "-v",
        f"{repo_root / 'examples'}:/opt/examples:ro",
    ]
    for k, v in env.items():
        cmd.extend(["-e", f"{k}={v}"])

    inner = (
        "python -m observe.agent.runner "
        f"--workspace /task --trace-out {container_trace} "
        f"--task {task} --max-steps {max_steps} "
        f"--allow-hosts {','.join(allow_hosts)}"
    )
    cmd.extend([image, "bash", "-lc", inner])

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=max_seconds + 30,
        )
    except subprocess.TimeoutExpired:
        print("Sandbox timed out", file=sys.stderr)
        return 124

    # Copy trace from mount if runner wrote inside workspace instead
    alt = workspace / "observe" / "run.jsonl"
    if not host_trace.is_file() and alt.is_file():
        host_trace.write_bytes(alt.read_bytes())

    if proc.stdout:
        print(proc.stdout, end="")
    if proc.stderr:
        print(proc.stderr, file=sys.stderr, end="")

    return proc.returncode if proc.returncode is not None else 1


class EgressGuard:
    """Simple host allowlist; logs blocked attempts via trace net spans."""

    def __init__(self, writer: TraceWriter, allow_hosts: list[str]) -> None:
        self.writer = writer
        self.allow = {h.lower() for h in allow_hosts}
        self._orig_getaddrinfo = socket.getaddrinfo
        self._patched = False

    def check_url(self, url: str) -> bool:
        host = urlparse(url).hostname
        if not host:
            return False
        return host.lower() in self.allow

    def attempt(self, url: str, *, agent: str) -> bool:
        host = urlparse(url).hostname or url
        allowed = self.check_url(url)
        status = "ok" if allowed else "blocked"
        with self.writer.span(
            "net",
            agent=agent,
            url=url,
            host=host,
            allowed=allowed,
        ) as sp:
            sp.end(status=status)
        return allowed

    def patch_socket(self) -> None:
        if self._patched:
            return
        guard = self
        allow = self.allow

        def guarded_getaddrinfo(host, *args, **kwargs):
            h = (host or "").lower()
            if h and h not in allow and not h.endswith(".local"):
                with guard.writer.span(
                    "net",
                    host=h,
                    phase_note="getaddrinfo",
                ) as sp:
                    sp.end(status="blocked")
                raise OSError(f"Egress blocked for host: {host}")
            return guard._orig_getaddrinfo(host, *args, **kwargs)

        socket.getaddrinfo = guarded_getaddrinfo  # type: ignore[assignment]
        self._patched = True

    def unpatch_socket(self) -> None:
        if self._patched:
            socket.getaddrinfo = self._orig_getaddrinfo  # type: ignore[assignment]
            self._patched = False
