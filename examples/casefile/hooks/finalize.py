#!/usr/bin/env python3
"""Lint and narrate a captured Nenya trace (scripted mode).

Usage:
  python3 ~/nenya-examples/hooks/finalize.py [TRACE.jsonl]
  python3 ~/nenya-examples/hooks/finalize.py              # latest ~/nenya-traces/*.jsonl

Looks for the vendored observe CLI under ~/nenya-examples/vendor/nenya,
or uses $NENYA_PYTHON / $PYTHONPATH if already set.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

EXAMPLES = Path(__file__).resolve().parent.parent
DEFAULT_TRACES = Path.home() / "nenya-traces"
VENDOR_ROOT = EXAMPLES / "vendor" / "nenya"
VENDOR_PY = VENDOR_ROOT / "python"
VENDOR_DEPS = VENDOR_ROOT / "pydeps"
VENV_PY = VENDOR_ROOT / ".venv" / "bin" / "python"


def _can_import_jsonschema(py: str) -> bool:
    try:
        r = subprocess.run(
            [py, "-c", "import jsonschema"],
            capture_output=True,
            check=False,
        )
        return r.returncode == 0
    except OSError:
        return False


def find_python() -> str:
    env = os.environ.get("NENYA_PYTHON")
    if env:
        return env
    if VENV_PY.exists() and _can_import_jsonschema(str(VENV_PY)):
        return str(VENV_PY)
    return sys.executable


def find_latest(trace_dir: Path) -> Path:
    candidates = [
        p
        for p in trace_dir.glob("*.jsonl")
        if p.name != "_hook_errors.log" and not p.name.startswith("_")
    ]
    if not candidates:
        raise SystemExit(f"no traces in {trace_dir}")
    return max(candidates, key=lambda p: p.stat().st_mtime)


def run(cmd: list[str], env: dict[str, str]) -> int:
    print("+", " ".join(cmd), flush=True)
    proc = subprocess.run(cmd, env=env)
    return proc.returncode


def main() -> int:
    if len(sys.argv) > 1:
        trace = Path(sys.argv[1]).expanduser().resolve()
    else:
        trace = find_latest(DEFAULT_TRACES)
    if not trace.is_file():
        raise SystemExit(f"trace not found: {trace}")

    py = find_python()
    env = os.environ.copy()
    existing = env.get("PYTHONPATH", "")
    parts = [str(VENDOR_PY)]
    if VENDOR_DEPS.is_dir():
        parts.append(str(VENDOR_DEPS))
    if existing:
        parts.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(parts)

    print(f"trace: {trace}")
    rc = 0
    for args in (
        ["-m", "observe.cli", "validate", str(trace)],
        ["-m", "observe.cli", "lint", str(trace)],
        ["-m", "observe.cli", "narrate", str(trace), "--mode", "scripted"],
    ):
        step_rc = run([py, *args], env)
        if step_rc != 0:
            rc = step_rc
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
