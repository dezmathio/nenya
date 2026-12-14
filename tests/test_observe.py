from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / "python"


@pytest.fixture(scope="session")
def pkg_path():
    return str(PY)


def test_trace_writer_emits_valid_sequence(tmp_path, pkg_path):
    sys.path.insert(0, pkg_path)
    from observe.trace import TraceWriter
    from observe.validate import validate_file

    out = tmp_path / "run.jsonl"
    with TraceWriter(out) as w:
        with w.span("tool_call", **{"gen_ai.tool.name": "read_file"}) as sp:
            sp.end(status="ok")
    errs = validate_file(out)
    assert errs == []


def test_redact_openai_key():
    sys.path.insert(0, str(PY))
    from observe.redact import redact_string

    s = "key=sk-" + "a" * 30
    assert "[REDACTED" in redact_string(s)
    assert "sk-" not in redact_string(s)


def test_validate_example_trace():
    sys.path.insert(0, str(PY))
    from observe.validate import validate_file

    trace = ROOT / "examples" / "traces" / "scripted-demo.jsonl"
    if not trace.is_file():
        pytest.skip("example trace not generated yet")
    assert validate_file(trace) == []


def test_blob_ref(tmp_path):
    sys.path.insert(0, str(PY))
    from observe.blob import blob_ref

    big = "x" * 5000
    ref = blob_ref(big, tmp_path / "blobs")
    assert isinstance(ref, dict)
    assert ref["blob"].startswith("sha256:")


def _docker_ok() -> bool:
    import shutil

    if not shutil.which("docker"):
        return False
    try:
        subprocess.run(["docker", "info"], capture_output=True, check=True, timeout=15)
        return True
    except (subprocess.SubprocessError, FileNotFoundError, OSError):
        return False


@pytest.fixture(scope="session")
def sandbox_image(pkg_path):
    if not _docker_ok():
        pytest.skip("Docker not available")
    import os
    import sys

    sys.path.insert(0, pkg_path)
    from observe.sandbox import _docker_build
    from pathlib import Path

    repo = Path(__file__).resolve().parents[1]
    image = os.environ.get("OBSERVE_SANDBOX_IMAGE", "observe-sandbox:local")
    if os.environ.get("OBSERVE_SKIP_BUILD", "").lower() not in ("1", "true", "yes"):
        _docker_build(image, repo / "docker" / "Dockerfile.sandbox", repo)
    return image


@pytest.mark.docker
def test_e2e_scripted_sandbox(tmp_path, pkg_path, sandbox_image):
    if not _docker_ok():
        pytest.skip("Docker not available")

    sys.path.insert(0, str(PY))
    from observe.cli import cmd_run
    from observe.validate import validate_file
    import argparse
    import os

    os.environ["OBSERVE_SKIP_BUILD"] = "1"
    demo = ROOT / "examples" / "demo-checkout"
    trace = tmp_path / "run.jsonl"
    ns = argparse.Namespace(
        task="demo-checkout",
        workspace=str(demo),
        trace_out=str(trace),
        max_steps=40,
        max_seconds=180,
        allow_hosts="pypi.org",
        provider="scripted",
        image=sandbox_image,
    )
    code = cmd_run(ns)
    assert code == 0
    assert trace.is_file()
    assert validate_file(trace) == []

    blocked = False
    policy = False
    pytest_fails = 0
    with trace.open() as f:
        for line in f:
            ev = json.loads(line)
            if ev.get("kind") == "net" and ev.get("status") == "blocked":
                blocked = True
            if ev.get("kind") == "policy":
                policy = True
            if ev.get("kind") == "tool_call" and ev.get("phase") == "end":
                attrs = ev.get("attrs") or {}
                if attrs.get("gen_ai.tool.name") == "shell" and attrs.get("exit_code", 0) != 0:
                    pytest_fails += 1
    assert blocked
    assert policy
    assert pytest_fails >= 3
