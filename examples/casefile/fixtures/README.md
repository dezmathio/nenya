# Fixtures

`claude_synthetic.jsonl` is a small, hand-written Claude Code transcript built from the published format notes (user/assistant records, `message.content` blocks of type `text`, `thinking`, `tool_use`, and `tool_result`, plus optional `toolUseResult` and `message.usage`).

It is **not** a real `~/.claude/projects` session. `claude_to_nenya.py` has not been tested on real Claude Code data.

`codex_exec_js.jsonl` is a synthetic Codex 0.171 custom_tool_call / CommandExecution fixture (not a real session).

- `codingsh/` — synthetic coding.sh/trace v0 session (untested-on-real-data).

- `gauntlet/` — ten adversarial synthetic sessions for casefile claim judgment.
- `otel/` — synthetic OTLP/JSON GenAI export (untested-on-real-data).
- `regression/` — synthetic traces for real-data audit fixes (no private content).
