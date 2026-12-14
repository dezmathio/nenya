from __future__ import annotations

import json
import os
from typing import Any


def llm_notes(events: list[dict], findings: list[dict], provider: str | None = None) -> list[dict]:
    mode = (provider or os.environ.get("OBSERVE_NARRATE_PROVIDER", "openai")).lower()
    span_index = _span_summary(events)
    prompt = (
        "Write 3-5 short observer notes for this agent trace. "
        "Each note MUST include span_ids from the trace that support the claim. "
        "Return JSON array: [{text, span_ids, severity}].\n\n"
        f"Findings:\n{json.dumps(findings[:12], indent=2)}\n\n"
        f"Spans:\n{json.dumps(span_index[:40], indent=2)}"
    )
    raw = _complete(mode, prompt)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    out: list[dict] = []
    for item in data:
        if isinstance(item, dict) and item.get("text") and item.get("span_ids"):
            out.append(item)
    return out


def _span_summary(events: list[dict]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    rows: list[dict] = []
    for ev in events:
        sid = ev.get("span_id")
        if not sid or sid in seen:
            continue
        if ev.get("phase") != "start":
            continue
        seen.add(sid)
        rows.append(
            {
                "span_id": sid,
                "kind": ev.get("kind"),
                "agent": ev.get("agent"),
                "attrs": ev.get("attrs"),
            }
        )
    return rows


def _complete(mode: str, prompt: str) -> str:
    if mode == "anthropic":
        import anthropic

        client = anthropic.Anthropic()
        model = os.environ.get("ANTHROPIC_MODEL", "claude-3-5-haiku-latest")
        msg = client.messages.create(
            model=model,
            max_tokens=800,
            messages=[{"role": "user", "content": prompt}],
        )
        parts = [b.text for b in msg.content if hasattr(b, "text")]
        return "".join(parts)
    from openai import OpenAI

    client = OpenAI()
    model = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
    resp = client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": prompt}],
        response_format={"type": "json_object"},
    )
    content = resp.choices[0].message.content or "{}"
    if content.strip().startswith("{"):
        parsed = json.loads(content)
        if "notes" in parsed:
            return json.dumps(parsed["notes"])
    return content
