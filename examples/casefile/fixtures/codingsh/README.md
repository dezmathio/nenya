# coding.sh synthetic fixture

This directory holds a **synthetic** `coding.sh/trace` v0 session, built from the
public event format at https://coding.sh/docs/trace-format and
https://coding.sh/schema.json (repo: https://github.com/jackulau/coding.sh).

- `session_synthetic.jsonl` — one `AgentEvent` per line (`v: 0`, `sessionId`, `kind`, `payload`, `ts` in ms).
- `session_synthetic.json` — the same events wrapped with a `Session` object (`{session, events}`).

It is **untested-on-real-data**. No live coding.sh SQLite index or exported session
from a real agent run was available when the importer was written. Re-validate
`codingsh_to_nenya.py` against a real export before treating the mapping as complete.
