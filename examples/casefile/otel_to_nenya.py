#!/usr/bin/env python3
"""Convert an OTel GenAI OTLP/JSON export into Nenya v0.1 JSONL.

Accepts traces that follow the published OpenTelemetry GenAI semantic
conventions (v1.41.0, Development), including:

  - OTLP/JSON ``ExportTraceServiceRequest`` (``resourceSpans``)
  - NDJSON of those requests (file exporter / Collector otlpjsonfile)
  - ``gen_ai.operation.name`` of ``invoke_agent``, ``chat``, ``generate_content``,
    ``text_completion``, and ``execute_tool``
  - ``gen_ai.tool.*`` on tool spans, plus ``gen_ai.input.messages`` /
    ``gen_ai.output.messages`` (and older ``gen_ai.prompt`` / ``gen_ai.completion``)

This is the import path for traces exported from Langfuse, Phoenix, or
Codex ``[otel]`` as OTLP/JSON, so they can be case-filed.

UNTESTED ON REAL DATA. Validated only against fixtures/otel/, which were
built from the published semconv. Do not treat output as production-complete
until a real Langfuse/Phoenix/Codex OTLP export has been converted.

Usage:
  python3 otel_to_nenya.py fixtures/otel/session_synthetic.json -o traces/otel/synthetic.jsonl
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from nenya_common import (
    SCHEMA_VERSION,
    EventWriter,
    canonical_tool,
    new_id,
    tool_attrs,
)

UNTESTED_NOTE = "untested-on-real-data"
SOURCE_KIND = "otel-genai"
CHAT_OPS = {"chat", "generate_content", "text_completion"}


def otel_value(v: Any) -> Any:
    if not isinstance(v, dict):
        return v
    if "stringValue" in v:
        return v["stringValue"]
    if "intValue" in v:
        try:
            return int(v["intValue"])
        except (TypeError, ValueError):
            return v["intValue"]
    if "doubleValue" in v:
        return float(v["doubleValue"])
    if "boolValue" in v:
        return bool(v["boolValue"])
    if "bytesValue" in v:
        return v["bytesValue"]
    if "arrayValue" in v:
        return [otel_value(x) for x in (v["arrayValue"] or {}).get("values") or []]
    if "kvlistValue" in v:
        return {
            item.get("key"): otel_value(item.get("value"))
            for item in (v["kvlistValue"] or {}).get("values") or []
            if isinstance(item, dict)
        }
    return v


def attrs_map(obj: dict[str, Any]) -> dict[str, Any]:
    attrs = obj.get("attributes") or []
    if isinstance(attrs, dict):
        return dict(attrs)
    out: dict[str, Any] = {}
    for item in attrs:
        if not isinstance(item, dict) or "key" not in item:
            continue
        out[str(item["key"])] = otel_value(item.get("value"))
    return out


def nano_to_iso(value: Any) -> str:
    if value in (None, ""):
        return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    try:
        n = int(value)
    except (TypeError, ValueError):
        return str(value)
    # already seconds?
    if n < 1_000_000_000_000:
        seconds = n
    elif n < 1_000_000_000_000_000:
        seconds = n / 1_000_000_000  # if someone passed ms*1e6? treat as ns anyway
        seconds = n / 1_000_000_000
    else:
        seconds = n / 1_000_000_000
    return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def status_is_error(span: dict[str, Any]) -> bool:
    st = span.get("status") or {}
    code = st.get("code")
    return code in (2, "STATUS_CODE_ERROR", "ERROR", "2")


def load_resource_spans(src: Path) -> list[dict[str, Any]]:
    """Return a list of resourceSpans objects."""
    text = src.read_text(encoding="utf-8")
    chunks: list[Any] = []
    if src.suffix.lower() in {".jsonl", ".ndjson"} or (
        src.suffix.lower() != ".json" and "\n{" in text and text.strip()[0] != "["
    ):
        for line in text.splitlines():
            if line.strip():
                chunks.append(json.loads(line))
    else:
        chunks.append(json.loads(text))
    out: list[dict[str, Any]] = []
    for obj in chunks:
        if isinstance(obj, dict) and obj.get("resourceSpans"):
            out.extend(obj["resourceSpans"])
        elif isinstance(obj, dict) and (obj.get("scopeSpans") or obj.get("spans")):
            out.append(obj)
        elif isinstance(obj, list):
            for item in obj:
                if isinstance(item, dict) and item.get("resourceSpans"):
                    out.extend(item["resourceSpans"])
                elif isinstance(item, dict):
                    out.append(item)
    if not out:
        raise ValueError(f"{src}: no resourceSpans or spans found")
    return out


def _message_text(value: Any) -> list[tuple[str, str]]:
    """Extract (role, text) pairs from gen_ai input/output message values."""
    if value is None:
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return [("unknown", value)]
    pairs: list[tuple[str, str]] = []
    if isinstance(value, dict) and ("role" in value or "parts" in value or "content" in value):
        value = [value]
    if isinstance(value, list):
        for msg in value:
            if not isinstance(msg, dict):
                continue
            role = str(msg.get("role") or "unknown")
            parts = msg.get("parts") or msg.get("content") or msg.get("text") or ""
            if isinstance(parts, list):
                texts = []
                for p in parts:
                    if isinstance(p, dict):
                        texts.append(str(p.get("content") or p.get("text") or p.get("value") or ""))
                    else:
                        texts.append(str(p))
                text = "".join(texts)
            else:
                text = str(parts)
            if text:
                pairs.append((role, text))
    return pairs


def _tool_input(attrs: dict[str, Any]) -> dict[str, Any]:
    raw = attrs.get("gen_ai.tool.call.arguments")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return {"input": raw}
    if isinstance(raw, dict):
        return raw
    return {}


def _tool_result(attrs: dict[str, Any]) -> dict[str, Any]:
    raw = attrs.get("gen_ai.tool.call.result")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return {"output": raw}
    if isinstance(raw, dict):
        return raw
    return {}


def _exit_code(span: dict[str, Any], result: dict[str, Any]) -> int | None:
    if "exit_code" in result:
        try:
            return int(result["exit_code"])
        except (TypeError, ValueError):
            pass
    if "exitCode" in result:
        try:
            return int(result["exitCode"])
        except (TypeError, ValueError):
            pass
    if status_is_error(span):
        return 1
    if result.get("ok") in (False, "false", "False", "0"):
        return 1
    if result:
        return 0
    return 0 if not status_is_error(span) else 1


def iter_spans(resource_spans: list[dict[str, Any]]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """(resource_attrs, span) in start-time order."""
    rows: list[tuple[dict[str, Any], dict[str, Any], int]] = []
    for rs in resource_spans:
        res_attrs = attrs_map(rs.get("resource") or {})
        scopes = rs.get("scopeSpans") or []
        if not scopes and rs.get("spans"):
            scopes = [{"spans": rs.get("spans")}]
        for scope in scopes:
            for span in scope.get("spans") or []:
                if not isinstance(span, dict):
                    continue
                try:
                    start = int(span.get("startTimeUnixNano") or 0)
                except (TypeError, ValueError):
                    start = 0
                rows.append((res_attrs, span, start))
    rows.sort(key=lambda r: r[2])
    return [(a, s) for a, s, _ in rows]


def convert_file(src: Path, out: Path) -> dict[str, Any]:
    resource_spans = load_resource_spans(src)
    pairs = iter_spans(resource_spans)
    if not pairs:
        raise ValueError(f"{src}: no spans")
    res0, first = pairs[0]
    trace_hex = str(first.get("traceId") or "otel")
    session_id = (
        attrs_map(first).get("gen_ai.conversation.id")
        or res0.get("service.instance.id")
        or trace_hex[:16]
    )
    agent = str(res0.get("service.name") or attrs_map(first).get("gen_ai.agent.name") or "otel")
    model = res0.get("gen_ai.request.model")
    writer = EventWriter(out, blobs_dir=out.parent / "blobs", trace_id=f"trace_{session_id}")
    start_ts = first.get("startTimeUnixNano")
    last_ts = pairs[-1][1].get("endTimeUnixNano") or pairs[-1][1].get("startTimeUnixNano")
    run_span = "run"
    agent_span = "ag"
    writer.emit(
        ts=nano_to_iso(start_ts),
        kind="run",
        phase="start",
        span_id=run_span,
        parent_id=None,
        status="running",
        agent=agent,
        schema_version=SCHEMA_VERSION,
        attrs={
            "schema_version": SCHEMA_VERSION,
            "cursor.source_kind": SOURCE_KIND,
            "nenya.adapter_note": UNTESTED_NOTE,
            "otel.trace_id": trace_hex,
            "otel.schema_url": "https://opentelemetry.io/schemas/1.41.0",
            "gen_ai.provider.name": res0.get("gen_ai.provider.name"),
            "gen_ai.request.model": model,
            "service.name": agent,
        },
    )
    saw_user = False
    saw_assistant = False
    tool_count = 0
    for res_attrs, span in pairs:
        attrs = attrs_map(span)
        op = str(attrs.get("gen_ai.operation.name") or "")
        name = str(span.get("name") or "")
        ts_start = nano_to_iso(span.get("startTimeUnixNano"))
        ts_end = nano_to_iso(span.get("endTimeUnixNano") or span.get("startTimeUnixNano"))
        if not model:
            model = attrs.get("gen_ai.request.model")
        if op in CHAT_OPS or name.startswith("chat "):
            inputs = _message_text(attrs.get("gen_ai.input.messages") or attrs.get("gen_ai.prompt"))
            outputs = _message_text(attrs.get("gen_ai.output.messages") or attrs.get("gen_ai.completion"))
            for role, text in inputs:
                if role.lower() == "user" or (not saw_user and text):
                    writer.emit(
                        ts=ts_start,
                        kind="agent",
                        phase="start",
                        span_id=agent_span,
                        parent_id=run_span,
                        status="running",
                        agent=agent,
                        attrs={
                            "user.message": text,
                            "gen_ai.operation.name": op or "chat",
                            "gen_ai.request.model": attrs.get("gen_ai.request.model") or model,
                        },
                    )
                    saw_user = True
            for role, text in outputs:
                writer.emit(
                    ts=ts_end,
                    kind="agent",
                    phase="end",
                    span_id=agent_span,
                    parent_id=run_span,
                    status="ok",
                    agent=agent,
                    attrs={
                        "assistant.message": text,
                        "gen_ai.operation.name": op or "chat",
                        "gen_ai.request.model": attrs.get("gen_ai.request.model") or model,
                    },
                )
                saw_assistant = True
            continue
        if op == "execute_tool" or name.startswith("execute_tool"):
            tool_count += 1
            tool_name = str(attrs.get("gen_ai.tool.name") or name.replace("execute_tool", "").strip() or "tool")
            inp = _tool_input(attrs)
            result = _tool_result(attrs)
            use_id = str(attrs.get("gen_ai.tool.call.id") or span.get("spanId") or new_id("tool"))
            sid = f"tool_{use_id}"
            extra_start: dict[str, Any] = {
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.call.id": use_id,
                "otel.span_id": span.get("spanId"),
            }
            writer.emit(
                ts=ts_start,
                kind="tool_call",
                phase="start",
                span_id=sid,
                parent_id=agent_span,
                status="running",
                agent=agent,
                attrs=tool_attrs(tool_name, inp, extra_start),
            )
            extra_end = dict(extra_start)
            out_text = result.get("output") or result.get("stdout") or result.get("result")
            if out_text is not None:
                extra_end["tool.output"] = out_text if isinstance(out_text, str) else json.dumps(out_text)
            elif result:
                extra_end["tool.output"] = json.dumps(result, ensure_ascii=False)
            code = _exit_code(span, result)
            if code is not None:
                extra_end["exit_code"] = code
            writer.emit(
                ts=ts_end,
                kind="tool_call",
                phase="end",
                span_id=sid,
                parent_id=agent_span,
                status="error" if (code not in (None, 0) or status_is_error(span)) else "ok",
                agent=agent,
                attrs=tool_attrs(tool_name, inp, extra_end),
            )
            continue
        if op == "invoke_agent":
            # already represented by the run envelope; keep conversation id
            continue

    writer.emit(
        ts=nano_to_iso(last_ts),
        kind="run",
        phase="end",
        span_id=run_span,
        parent_id=None,
        status="ok",
        agent=agent,
        schema_version=SCHEMA_VERSION,
        attrs={"schema_version": SCHEMA_VERSION, "gen_ai.request.model": model},
    )
    writer.close()
    return {
        "session_id": session_id,
        "spans": len(pairs),
        "tools": tool_count,
        "note": UNTESTED_NOTE,
        "saw_user": saw_user,
        "saw_assistant": saw_assistant,
        "out": str(out),
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", help="OTLP/JSON file or NDJSON of ExportTraceServiceRequest")
    p.add_argument("-o", "--output", required=True, help="Nenya JSONL output path")
    args = p.parse_args(argv)
    src = Path(args.source).expanduser()
    if not src.exists():
        print(f"not found: {src}", file=sys.stderr)
        return 1
    info = convert_file(src, Path(args.output).expanduser())
    print(f"OK {info['spans']} spans -> {info['out']} ({info['note']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
