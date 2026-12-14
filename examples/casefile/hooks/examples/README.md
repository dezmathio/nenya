# Opt-in live-verdict hook configs

These files are **examples**. They are not installed on any machine. Copy and
merge them yourself only after you have read `hooks/live_verdict.py` and set
`NENYA_ENFORCE`. The capture hook (`hooks/nenya_hook.py`) is separate: it
records events and always allows the action.

`NENYA_ENFORCE=off|warn|block` (default `off`). `NENYA_LOOP_LIMIT` is `1` or
`2` (default `2`). A follow-up is sent only in `block` mode, only when the
agent status is a normal completion, and only while the loop count is below
the limit.

Official contracts:

- Cursor `stop` / `followup_message` / `loop_limit`: https://cursor.com/docs/hooks
- Codex `Stop` / `decision: "block"` / `reason`: https://learn.chatgpt.com/docs/hooks
- Muse `Stop` event: https://dev.meta.ai/docs/muse-code/extending
  (field-level Stop stdout is described more loosely in the 1.4.24 changelog:
  https://dev.meta.ai/docs/muse-code/changelog)
