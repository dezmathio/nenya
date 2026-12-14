# Observe event schema v0.1

Agent runs emit **append-only JSONL**: one JSON object per line, strictly ordered by `seq`.

## Identity and hierarchy

| Field | Meaning |
|-------|---------|
| `trace_id` | Whole run (one file = one trace). |
| `span_id` | Logical step; **start**, **update**, and **end** events share the same `span_id`. |
| `parent_id` | Parent span, or `null` for the root `run` span. |

If a process crashes mid-step, the last **start** (or **update**) still records what happened.

## Envelope

Every event includes:

- `ts` — RFC3339 timestamp
- `seq` — monotonic index starting at 0
- `trace_id`, `span_id`, `parent_id`
- `kind` — closed enum (below)
- `phase` — `start` | `update` | `end`
- `status` — optional on start; typically set on update/end (`ok`, `error`, `blocked`, `running`, `cancelled`)
- `agent` — optional logical agent name
- `attrs` — kind-specific map (see below)

The root **`run`** span **`start`** event must include `schema_version: "0.1"`.

## Kinds

| Kind | Role |
|------|------|
| `run` | Root span for the task |
| `agent` | Agent lifecycle |
| `llm_call` | Model request/response |
| `thinking` | Internal reasoning (if surfaced) |
| `tool_call` | Tool invocation (`read_file`, `edit_file`, `shell`, …) |
| `fs_change` | Workspace file diff summary |
| `net` | Egress attempt (allowed or blocked) |
| `error` | Structured error |
| `observer_note` | Reserved for future observer agent |
| `finding` | Reserved for detectors |
| `policy` | Budget / policy decisions |

## OpenTelemetry GenAI attrs

Use [GenAI semantic conventions](https://opentelemetry.io/docs/specs/semconv/gen-ai/) names in `attrs` where they apply:

- `gen_ai.system`, `gen_ai.request.model`, `gen_ai.response.model`
- `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`
- Tool calls: `gen_ai.tool.name`, `gen_ai.tool.call.id`, plus `tool.input` / `tool.output` as blob refs when large

## Blobs

Payloads larger than ~4 KiB inline should be stored under `blobs/<sha256>` and referenced as:

```json
{"blob": "sha256:abc123..."}
```

The validator checks that referenced blobs exist relative to the JSONL file.

## Example (abbreviated)

```json
{"ts":"2026-11-04T18:00:00.000Z","seq":0,"trace_id":"t1","span_id":"s_run","parent_id":null,"kind":"run","phase":"start","status":"running","schema_version":"0.1","attrs":{"task":"demo-checkout"}}
{"ts":"2026-11-04T18:00:00.100Z","seq":1,"trace_id":"t1","span_id":"s_run","parent_id":null,"kind":"run","phase":"end","status":"ok","attrs":{}}
```

Formal definition: [`observe-events-v0.1.json`](./observe-events-v0.1.json).
