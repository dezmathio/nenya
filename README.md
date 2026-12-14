# Nenya

<p align="center">
  <img src="docs/assets/nenya-128.png" width="128" height="128" alt="Nenya logo (pixel art ring)" style="image-rendering: pixelated;" />
</p>

Agent observability and forensic claim verification for coding agents. Nenya checks what an agent said it did against the evidence in its trace.

An agent says "tests pass" or "pushed to GitHub"—Nenya finds the corresponding shell command in the trace and checks whether the exit code, output, or external state actually support that claim. Verdicts are **supported**, **contradicted**, **unverifiable**, or **unsupported**, with citations to specific events.

## What it does

- **Claim extraction**: Parses agent messages for testable statements (test results, pushes, commits, CI status, deploys, bug fixes)
- **Evidence matching**: Correlates claims against tool calls, shell output, and exit codes in the trace
- **Verdicts**: Returns supported/contradicted/unverifiable for each claim, with event references
- **World verification**: Optionally cross-checks against a GitHub response cache for PR, commit, and CI state
- **Exports**: Markdown case files, JSON, OpenTelemetry spans, static HTML reports
- **Health scoring**: Aggregates findings into a 0–100 score based on severity and frequency

## Quick start

```bash
# Install the Python SDK
cd python
pip install -e ".[dev]"

# Validate a trace against the schema
observe validate ../examples/traces/scripted-demo.jsonl

# Run the linter (detects thrash, retries, edit-without-read, etc.)
observe lint ../examples/traces/scripted-demo.jsonl

# Generate a case file with claims and verdicts
cd ../examples/casefile
python3 casefile.py fixtures/inventor-sessions/A-red-then-pass.jsonl
```

## Example output

```
## Claims

| Claim | Verdict | Evidence | Note |
| --- | --- | --- | --- |
| All tests pass | contradicted | seq:3 | pytest exited 0 but output shows 1 failed, 2 passed |

## Red flags

- test-tamper: @pytest.mark.skip added before the green run (seq:1)
```

## Viewer

An Electron app for exploring traces—timeline, inspector, issue cards, and keyboard-first navigation.

```bash
cd viewer
npm install
npm run dev
```

![Nenya main view](docs/screenshots/nenya-02-main-view.png)

## Supported importers

Nenya converts native logs from various agent frameworks into its trace format:

| Source | Importer | Status |
| --- | --- | --- |
| Cursor IDE transcripts | `cursor_to_nenya.py` | Tested |
| Cursor Cloud Agent dumps | `cloudagent_to_nenya.py` | Tested |
| OpenAI Codex sessions | `codex_to_nenya.py` | Tested |
| Claude Code sessions | `claude_to_nenya.py` | Synthetic only |
| Muse Code sessions | `muse_to_nenya.py` | Synthetic only |
| OTel GenAI spans | `otel_to_nenya.py` | Synthetic only |
| coding.sh traces | `codingsh_to_nenya.py` | Synthetic only |
| agent-strace | `agentstrace_to_nenya.py` | Tested |

## CLI reference

```bash
# Validate trace schema
observe validate TRACE.jsonl

# Lint for anti-patterns
observe lint TRACE.jsonl
observe check TRACE.jsonl --fail-on high

# Case file generation
python3 -m casefile check TRACE.jsonl -o case.md
python3 -m casefile check TRACE.jsonl --world --repo owner/repo -o case.md

# Exports
python3 -m casefile export TRACE.jsonl --format json -o case.json
python3 -m casefile html TRACE.jsonl -o case.html

# CI integration (exit 1 on match)
python3 casefile.py TRACE.jsonl --fail-on contradicted,unapproved-action
```

## Project layout

```
schema/           Event schema v0.1
python/observe/   SDK, CLI, sandbox, linter
viewer/           Electron + Vite + React viewer
examples/         Demo traces, casefile importers, fixtures
tests/            Python pytest suite
```

## Running tests

```bash
cd python && pytest ../tests -q
cd viewer && npm test
```

Docker-based sandbox tests (`-m docker`) run on GitHub Actions when Docker is available.

## Project status

This is a personal project I built to audit my own coding agent sessions. It works for my use cases but comes with no support guarantees. Contributions and issues are welcome, but I may not respond quickly.

## License

MIT
