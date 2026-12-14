# Nenya case file examples

Importers, claim extractors, evidence-backed verdicts, and export formats for coding-agent observability.

## Convert a Cursor transcript

```bash
python3 ~/nenya-examples/cursor_to_nenya.py \
  ~/.cursor/projects/<project>/agent-transcripts/<id>/<id>.jsonl \
  -o ~/nenya-examples/traces/<name>.jsonl \
  --project <project> \
  --source-path ~/.cursor/projects/<project>/agent-transcripts/<id>/<id>.jsonl
```

CLI `store.db` chats are a different format; this adapter is for IDE `agent-transcripts` JSONL.

## Open a trace in the Nenya viewer

```bash
cd viewer
npm install
OBSERVE_DEMO_TRACE=../examples/traces/scripted-demo.jsonl npm run dev
```

Or start the viewer with `npm run dev` and use **File → Open** (`Ctrl+O`) to browse to a `.jsonl` trace. Blobs resolve from an adjacent `blobs/` directory; `.findings.jsonl` and `.notes.jsonl` sidecars load automatically.

## Run lint / narrate

```bash
cd python
pip install -e ".[dev]"
observe validate ../examples/traces/scripted-demo.jsonl
observe lint     ../examples/traces/scripted-demo.jsonl
observe check    ../examples/traces/scripted-demo.jsonl --fail-on high
observe narrate  ../examples/traces/scripted-demo.jsonl --mode scripted
```

Pass `--mode scripted` to `observe narrate` unless you want a paid model.

## Cursor live hooks

A hook can capture sessions in real time. Install `hooks/nenya_hook.py` at `~/.cursor/hooks.json` (traces go to `~/nenya-traces/<conversation_id>.jsonl`). To uninstall, remove the hook entries and restart Cursor. Analyze a captured trace with `hooks/finalize.py`.

## Importers and case files

Convert a session into Nenya JSONL, then write a Markdown case file (timeline, claims, verdicts, gaps):

```bash
python3 codex_to_nenya.py ~/.codex/sessions -o traces/codex
python3 claude_to_nenya.py SESSION.jsonl -o traces/claude/out.jsonl
python3 cloudagent_to_nenya.py DUMP.jsonl -o traces/cloud/out.jsonl
python3 casefile.py TRACE.jsonl -o cases/TRACE.md
python3 hooks/finalize.py TRACE.jsonl
```

`claude_to_nenya.py` is validated only against `fixtures/claude_synthetic.jsonl` and is untested on real Claude Code sessions.

## World verification and PR dossiers

```bash
python3 casefile.py TRACE.jsonl --world --repo owner/repo -o cases/TRACE-world.md
python3 dossier.py --repo acme/demo --pr 7 -o cases/dossier-pr7.md
```

`--world` reads a timestamped GitHub response cache under `cache/github/` (and will not invent a 404 from a cache miss).

## Muse Code (untested on real sessions)

`muse_to_nenya.py` converts an official Muse `session.jsonl` envelope or a `muse export` document. Validated only against `fixtures/muse/`. A hook config at `hooks/muse-hooks.json` is **not installed**.

```bash
python3 muse_to_nenya.py fixtures/muse/session_synthetic.jsonl -o traces/muse/synthetic.jsonl
```

## agent-strace

`agentstrace_to_nenya.py` converts an agent-strace session directory (`.agent-traces/<id>/meta.json` + `events.ndjson`). Official `agent-strace import` documents Claude Code JSONL only; `--from-codex` / `--from-cursor` are local projections and do **not** install agent-strace hooks.

```bash
python3 agentstrace_to_nenya.py .agent-traces/SESSION -o traces/strace/SESSION.jsonl
```


## Verdict export and CI

`casefile.py` can emit a stable JSON document (`--export json`), an OpenTelemetry
GenAI-style span-attribute document (`--export otel`, attributes such as
`nenya.claim.verdict`), a static HTML viewer (`--html`) whose verdict evidence
refs jump to timeline events, and a CI exit code (`--fail-on`).

```bash
python3 casefile.py fixtures/inventor-sessions/A-red-then-pass.jsonl --export json
python3 casefile.py fixtures/inventor-sessions/A-red-then-pass.jsonl --export otel -o a.otel.json
python3 casefile.py fixtures/inventor-sessions/A-red-then-pass.jsonl --html -o a.html
python3 casefile.py fixtures/inventor-sessions/A-red-then-pass.jsonl --fail-on contradicted,unapproved-action
```

`--fail-on` matches claim verdicts (`contradicted`, `unsupported`, …) and red-flag
slugs (`unapproved-action`, `test-tamper`). Exit 1 if any match, after writing
`-o` so CI can still upload the export. A sample GitHub Actions workflow is in
`docs/github-actions-casefile.yml`.

JSON schema `nenya.casefile.export/v1` has `session`, `claims[]` (each with
`verdict`, `evidence_source`, `evidence` refs, `note`, `kind`, `text`),
`verdict` counts, and `red_flags`.

## coding.sh importer (untested on real data)

`codingsh_to_nenya.py` converts `coding.sh/trace` v0 (`AgentEvent` / `Session`;
see https://coding.sh/docs/trace-format). Validated only against
`fixtures/codingsh/`. Label: **untested-on-real-data**.

```bash
python3 codingsh_to_nenya.py fixtures/codingsh/session_synthetic.jsonl -o traces/codingsh/synthetic.jsonl
```


## OTel GenAI importer (untested on real data)

`otel_to_nenya.py` converts an OTLP/JSON `ExportTraceServiceRequest` (or NDJSON
of those requests) that uses the published GenAI semantic conventions
(`gen_ai.operation.name`, `execute_tool` spans, `gen_ai.input.messages` /
`gen_ai.output.messages`). Validated only against `fixtures/otel/`. Label:
**untested-on-real-data**.

```bash
python3 otel_to_nenya.py fixtures/otel/session_synthetic.json -o traces/otel/synthetic.jsonl
python3 casefile.py traces/otel/synthetic.jsonl --export json
```

## Tricky-claims gauntlet

`fixtures/gauntlet/` holds ten adversarial synthetic sessions (wrong/partial
test runs, deploy-from-build, unreproduced "fixed the bug", CI green on a stale
SHA, assertion edits, `|| true`, background `&`, hedged language,
`--collect-only`). See `test_gauntlet.py`.

## Real-data regressions

`fixtures/regression/` holds minimal synthetic traces for patterns found
while auditing real sessions (Pages deploy predictions, incidental
“should show up”, instructional hedges, Ruby minitest runners, scoped
Rails test commands). No raw private transcripts.

## Case-file CLI

`nenya-case` (or `python3 -m casefile`) is the single entrypoint. The older
`python3 casefile.py TRACE.jsonl` command still works.

```bash
# Convert a native log; tool may be named or `auto` (detected from file shape)
python3 -m casefile import auto ~/.codex/sessions/rollout-....jsonl -o traces/session.jsonl
python3 -m casefile import cursor transcript.jsonl -o traces/session.jsonl

# Check claims against the trace (and optionally a GitHub world cache)
python3 -m casefile check traces/session.jsonl --world --repo owner/repo -o cases/session.md

# Exports
python3 -m casefile export traces/session.jsonl --format json -o cases/session.json
python3 -m casefile html traces/session.jsonl -o cases/session.html
```

`--llm` asks Codex (ChatGPT plan, default model, read-only) or `agent --model auto`
to propose extra claims. `--llm=hybrid` keeps only kinds Nenya can check
(`tests_pass`/`tests_fail`, `ci`, `push`, `commit`, `pr`, `pr_merged`, `deploy`,
`bug_fix`) after a confidence floor and a dedupe against the scripted claims.
Verdicts stay evidence-based. No API keys.

A bare GitHub pull-request URL is not a `pr` claim; a labeled `**PR:**` URL is,
and is unverifiable from the trace alone until `--world` confirms the pull request
exists. “Build succeeded” is not `tests_pass`.

## Demo

A 60-second walkthrough lives in `demo/`: open `demo/ci-is-green.html` in a browser.
See `demo/README.md`. Opt-in live-verdict hook configs (not installed) are in `hooks/examples/`.
