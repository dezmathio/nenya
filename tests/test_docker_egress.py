"""Prove Docker --network=none blocks egress without Python patches."""

from __future__ import annotations

import shutil
import subprocess

import pytest

ROOT_MARKER = __file__


def docker_available() -> bool:
    if not shutil.which("docker"):
        return False
    try:
        subprocess.run(
            ["docker", "info"],
            capture_output=True,
            check=True,
            timeout=15,
        )
        return True
    except (subprocess.SubprocessError, OSError):
        return False


@pytest.mark.docker
def test_container_network_none_blocks_curl():
    if not docker_available():
        pytest.skip("Docker not available")

    # No Python egress guard — pure container networking.
    proc = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network=none",
            "observe-sandbox:local",
            "bash",
            "-lc",
            "curl -s --connect-timeout 2 https://example.com || echo BLOCKED",
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert "BLOCKED" in (proc.stdout + proc.stderr) or proc.returncode != 0
