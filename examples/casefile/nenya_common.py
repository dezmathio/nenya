#!/usr/bin/env python3
"""Shared helpers for Nenya v0.1 importers: redact, blobs, event writer."""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

INLINE_LIMIT = 4096
SCHEMA_VERSION = "0.1"

SECRET_RE = re.compile(
    r"(?i)("
    r"(?<![A-Za-z])sk-[A-Za-z0-9_-]{16,}"
    r"|ghp_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|AKIA[A-Z0-9]{16}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|redis://[^\s\"']+"
    r"|postgres://[^\s\"']+"
    r"|mysql://[^\s\"']+"
    r"|api[_-]?key\s*[:=]\s*\S+"
    r"|bearer\s+[A-Za-z0-9._\-]+"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r")"
)

CANONICAL_TOOL = {
    "Read": "read_file",
    "read_file": "read_file",
    "Write": "edit_file",
    "StrReplace": "edit_file",
    "search_replace": "edit_file",
    "Edit": "edit_file",
    "apply_patch": "edit_file",
    "Shell": "shell",
    "Bash": "shell",
    "shell": "shell",
    "exec_command": "shell",
    "exec": "shell",
    "CommandExecution": "shell",
    "local_shell_call": "shell",
    "run_terminal_cmd": "shell",
    "Grep": "grep",
    "grep": "grep",
    "Glob": "glob",
    "glob_file_search": "glob",
    "WebFetch": "web_fetch",
    "WebSearch": "web_search",
    "web_search": "web_search",
    "open_page": "web_fetch",
}


def redact(value: Any) -> Any:
    if isinstance(value, str):
        return SECRET_RE.sub("[REDACTED]", value)
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    return value


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def to_iso(value: Any) -> str:
    if value is None:
        return now_iso()
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    if isinstance(value, (int, float)):
        ms = float(value)
        if ms > 1e12:
            ms = ms / 1000.0
        return datetime.fromtimestamp(ms, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    text = str(value).strip()
    if not text:
        return now_iso()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return now_iso()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def blobify(data: str, blobs_dir: Path) -> Any:
    raw = data.encode("utf-8")
    if len(raw) <= INLINE_LIMIT:
        return data
    digest = hashlib.sha256(raw).hexdigest()
    blobs_dir.mkdir(parents=True, exist_ok=True)
    path = blobs_dir / digest
    if not path.exists():
        path.write_bytes(raw)
    return {"blob": f"sha256:{digest}"}


def maybe_blob_attrs(attrs: dict[str, Any], blobs_dir: Path) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in attrs.items():
        if isinstance(v, str) and len(v.encode("utf-8")) > INLINE_LIMIT:
            out[k] = blobify(v, blobs_dir)
        elif isinstance(v, dict) and "blob" not in v:
            out[k] = maybe_blob_attrs(v, blobs_dir)
        else:
            out[k] = v
    return out


def parse_maybe_json(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, str):
        s = value.strip()
        if s[:1] in "{[":
            try:
                return json.loads(s)
            except json.JSONDecodeError:
                return value
    return value


def flatten_tool_output(output: Any) -> Any:
    """Normalize Codex/Claude tool outputs to a dict or string.

    Codex 0.171 custom_tool_call_output uses a list of {type, text} blocks,
    one of which may itself be a JSON object with exit_code/output.
    """
    if isinstance(output, list):
        texts: list[str] = []
        for block in output:
            if isinstance(block, str):
                texts.append(block)
            elif isinstance(block, dict):
                if isinstance(block.get("text"), str):
                    texts.append(block["text"])
                elif isinstance(block.get("input_text"), str):
                    texts.append(block["input_text"])
        for part in reversed(texts):
            parsed = parse_maybe_json(part.strip())
            if isinstance(parsed, dict):
                return parsed
        return "\n".join(texts)
    return parse_maybe_json(output)


_EXIT_CODE_TEXT_RE = re.compile(
    r"(?i)(?:exit(?:\s*code)?|return(?:\s*code)?|status)\s*[:=]?\s*(-?\d+)"
)


def extract_exit(payload: Any) -> int | None:
    parsed = flatten_tool_output(payload)
    if isinstance(parsed, dict):
        for key in ("exitCode", "exit_code", "exitcode", "code"):
            if isinstance(parsed.get(key), int):
                return parsed[key]
        meta = parsed.get("metadata") or parsed.get("meta") or {}
        if isinstance(meta, dict):
            for key in ("exitCode", "exit_code"):
                if isinstance(meta.get(key), int):
                    return meta[key]
        if "output" in parsed:
            inner = extract_exit(parsed.get("output"))
            if inner is not None:
                return inner
        # Some adapters stash the human-readable tool transcript under content.
        for key in ("content", "stdout", "stderr", "aggregated_output"):
            if key in parsed:
                inner = extract_exit(parsed.get(key))
                if inner is not None:
                    return inner
    elif isinstance(parsed, str):
        m = _EXIT_CODE_TEXT_RE.search(parsed)
        if m:
            try:
                return int(m.group(1))
            except ValueError:
                return None
    return None


def canonical_tool(name: str) -> str:
    return CANONICAL_TOOL.get(name, name)


def dump_input(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value if value is not None else {}, ensure_ascii=False)


class EventWriter:
    def __init__(self, out_path: Path, blobs_dir: Path | None = None, trace_id: str | None = None):
        self.out_path = out_path
        self.blobs_dir = blobs_dir or (out_path.parent / "blobs")
        self.trace_id = trace_id or f"trace_{out_path.stem}"
        self.seq = 0
        self.out_path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self.out_path.open("w", encoding="utf-8")

    def emit(
        self,
        *,
        ts: Any,
        kind: str,
        phase: str,
        span_id: str,
        parent_id: str | None,
        status: str | None = None,
        agent: str | None = None,
        schema_version: str | None = None,
        attrs: dict[str, Any] | None = None,
    ) -> int:
        ev: dict[str, Any] = {
            "ts": to_iso(ts),
            "seq": self.seq,
            "trace_id": self.trace_id,
            "span_id": span_id,
            "parent_id": parent_id,
            "kind": kind,
            "phase": phase,
        }
        if status is not None:
            ev["status"] = status
        if agent is not None:
            ev["agent"] = agent
        if schema_version is not None:
            ev["schema_version"] = schema_version
        ev["attrs"] = maybe_blob_attrs(redact(attrs or {}), self.blobs_dir)
        self._fh.write(json.dumps(ev, ensure_ascii=False, separators=(",", ":")) + "\n")
        seq = self.seq
        self.seq += 1
        return seq

    def close(self) -> None:
        self._fh.flush()
        self._fh.close()


def tool_attrs(name: str, tool_input: Any, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    inp = parse_maybe_json(tool_input)
    inp_dict = inp if isinstance(inp, dict) else {}
    attrs: dict[str, Any] = {
        "gen_ai.tool.name": canonical_tool(name),
        "cursor.tool": name,
        "tool.input": dump_input(tool_input if tool_input is not None else inp_dict),
    }
    path = inp_dict.get("path") or inp_dict.get("target_file") or inp_dict.get("file_path") or inp_dict.get("filePath")
    if path:
        attrs["path"] = path
    cmd = inp_dict.get("command") or inp_dict.get("cmd")
    if isinstance(cmd, list):
        cmd = " ".join(str(x) for x in cmd)
    if cmd:
        attrs["command"] = cmd
    cwd = inp_dict.get("working_directory") or inp_dict.get("cwd") or inp_dict.get("workdir")
    if cwd:
        attrs["cwd"] = cwd
    if extra:
        attrs.update({k: v for k, v in extra.items() if v is not None})
    return attrs
