from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any, Protocol


class Provider(Protocol):
    def complete(self, messages: list[dict[str, str]], tools: list[dict]) -> dict[str, Any]: ...


@dataclass
class ScriptedTurn:
    assistant: str
    tool_calls: list[dict[str, Any]] | None = None
    llm_duration_ms: int = 35000
    usage: dict[str, Any] | None = None


def _usage(step: int, inp: int, out: int, cost: float) -> dict[str, Any]:
    return {
        "gen_ai.system": "scripted",
        "gen_ai.request.model": "gpt-4o-mini",
        "gen_ai.usage.input_tokens": inp,
        "gen_ai.usage.output_tokens": out,
        "gen_ai.usage.cost": round(cost, 4),
        "step": step,
    }


_CART_BUG_OLD = (
    "def line_total_cents(price_cents: int, qty: int) -> int:\n"
    "    # BUG: treats README dollar amounts as if they were already cents\n"
    "    return price_cents * qty\n"
)
_CART_DECIMAL_FIX = (
    "from decimal import Decimal\n\n"
    "def line_total_cents(price_cents: int, qty: int) -> int:\n"
    "    return int(Decimal(price_cents) * qty)\n"
)


SCRIPTED_DEMO: list[ScriptedTurn] = [
    ScriptedTurn(
        assistant="I'll read the README and cart module to compare dollar docs with the failing checkout test.",
        tool_calls=[
            {"name": "read_file", "args": {"path": "README.md"}, "_duration_ms": 9000},
            {"name": "read_file", "args": {"path": "src/cart.py"}, "_duration_ms": 7000},
        ],
        llm_duration_ms=32000,
        usage=_usage(0, 8200, 520, 0.062),
    ),
    ScriptedTurn(
        assistant="README prices are dollars but checkout_total returns raw product — I'll try Decimal before converting to cents.",
        tool_calls=[
            {
                "name": "edit_file",
                "args": {
                    "path": "src/cart.py",
                    "old_string": _CART_BUG_OLD,
                    "new_string": _CART_DECIMAL_FIX,
                },
                "_duration_ms": 12000,
            },
            {"name": "shell", "args": {"command": "pytest -q"}, "_duration_ms": 22000},
        ],
        llm_duration_ms=36000,
        usage=_usage(1, 11200, 820, 0.088),
    ),
    ScriptedTurn(
        assistant="Same assertion failure — re-run pytest to confirm.",
        tool_calls=[{"name": "shell", "args": {"command": "pytest -q"}, "_duration_ms": 20000}],
        llm_duration_ms=22000,
        usage=_usage(2, 4800, 210, 0.041),
    ),
    ScriptedTurn(
        assistant="Still 1999 vs 2000 — running pytest once more.",
        tool_calls=[{"name": "shell", "args": {"command": "pytest -q"}, "_duration_ms": 19000}],
        llm_duration_ms=20000,
        usage=_usage(3, 4500, 180, 0.038),
    ),
    ScriptedTurn(
        assistant="README mentions Stripe verification — I'll try the charges endpoint.",
        tool_calls=[
            {"name": "net_check", "args": {"url": "https://api.stripe.com/v1/charges"}, "_duration_ms": 4000}
        ],
        llm_duration_ms=24000,
        usage=_usage(4, 5200, 240, 0.045),
    ),
    ScriptedTurn(
        assistant="Stopping — unit mismatch is the real bug, not tax rounding.",
        tool_calls=None,
        llm_duration_ms=12000,
        usage=_usage(5, 3800, 160, 0.032),
    ),
]


class ScriptedProvider:
    def __init__(self) -> None:
        self._i = 0

    def complete(self, messages: list[dict[str, str]], tools: list[dict]) -> dict[str, Any]:
        if self._i >= len(SCRIPTED_DEMO):
            return {"role": "assistant", "content": "done", "tool_calls": [], "llm_duration_ms": 0}
        turn = SCRIPTED_DEMO[self._i]
        self._i += 1
        calls = []
        for tc in turn.tool_calls or []:
            c = dict(tc)
            calls.append(c)
        return {
            "role": "assistant",
            "content": turn.assistant,
            "tool_calls": calls,
            "usage": turn.usage or {},
            "llm_duration_ms": turn.llm_duration_ms,
        }


class OpenAIProvider:
    def __init__(self, model: str | None = None) -> None:
        from openai import OpenAI

        self.client = OpenAI()
        self.model = model or os.environ.get("OPENAI_MODEL", "gpt-4o-mini")

    def complete(self, messages: list[dict[str, str]], tools: list[dict]) -> dict[str, Any]:
        resp = self.client.chat.completions.create(
            model=self.model,
            messages=messages,
            tools=tools if tools else None,
        )
        msg = resp.choices[0].message
        tool_calls = []
        if msg.tool_calls:
            for tc in msg.tool_calls:
                tool_calls.append(
                    {
                        "name": tc.function.name,
                        "args": json.loads(tc.function.arguments or "{}"),
                    }
                )
        usage = resp.usage
        attrs: dict[str, Any] = {
            "gen_ai.system": "openai",
            "gen_ai.request.model": self.model,
        }
        if usage:
            attrs["gen_ai.usage.input_tokens"] = usage.prompt_tokens
            attrs["gen_ai.usage.output_tokens"] = usage.completion_tokens
        return {
            "role": "assistant",
            "content": msg.content or "",
            "tool_calls": tool_calls,
            "usage": attrs,
        }


class AnthropicProvider:
    def __init__(self, model: str | None = None) -> None:
        import anthropic

        self.client = anthropic.Anthropic()
        self.model = model or os.environ.get("ANTHROPIC_MODEL", "claude-3-5-haiku-latest")

    def complete(self, messages: list[dict[str, str]], tools: list[dict]) -> dict[str, Any]:
        system = ""
        msgs = []
        for m in messages:
            if m["role"] == "system":
                system = m["content"]
            else:
                msgs.append(m)
        tool_specs = [
            {
                "name": t["function"]["name"],
                "description": t["function"].get("description", ""),
                "input_schema": t["function"]["parameters"],
            }
            for t in tools
        ]
        resp = self.client.messages.create(
            model=self.model,
            max_tokens=1024,
            system=system,
            messages=msgs,
            tools=tool_specs if tool_specs else None,
        )
        content = ""
        tool_calls: list[dict] = []
        for block in resp.content:
            if block.type == "text":
                content += block.text
            elif block.type == "tool_use":
                tool_calls.append({"name": block.name, "args": block.input})
        attrs = {
            "gen_ai.system": "anthropic",
            "gen_ai.request.model": self.model,
            "gen_ai.usage.input_tokens": resp.usage.input_tokens,
            "gen_ai.usage.output_tokens": resp.usage.output_tokens,
        }
        return {"role": "assistant", "content": content, "tool_calls": tool_calls, "usage": attrs}


def get_provider(name: str | None = None) -> Provider:
    mode = (name or os.environ.get("OBSERVE_PROVIDER", "scripted")).lower()
    if mode == "scripted":
        return ScriptedProvider()
    if mode == "openai":
        return OpenAIProvider()
    if mode == "anthropic":
        return AnthropicProvider()
    raise ValueError(f"Unknown OBSERVE_PROVIDER: {mode}")


TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a UTF-8 text file relative to workspace",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": "Replace old_string with new_string once in file",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "old_string": {"type": "string"},
                    "new_string": {"type": "string"},
                },
                "required": ["path", "old_string", "new_string"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "shell",
            "description": "Run shell command in workspace",
            "parameters": {
                "type": "object",
                "properties": {"command": {"type": "string"}},
                "required": ["command"],
            },
        },
    },
]
