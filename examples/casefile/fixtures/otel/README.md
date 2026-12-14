# OTel GenAI synthetic fixture

Synthetic OTLP/JSON (`ExportTraceServiceRequest`) built from the published
OpenTelemetry GenAI semantic conventions (v1.41.0, Development status):
https://github.com/open-telemetry/semantic-conventions/tree/v1.41.0/docs/gen-ai

- `invoke_agent` and `chat` spans with `gen_ai.*` attributes
- `execute_tool` spans (`gen_ai.operation.name=execute_tool`, `gen_ai.tool.name`,
  `gen_ai.tool.call.arguments` / `result` as kvlist AnyValues)
- schemaUrl `https://opentelemetry.io/schemas/1.41.0`

`session_synthetic.json` is a single request object;
`session_synthetic.jsonl` is the same request as one NDJSON line.

**untested-on-real-data.** No live Langfuse, Phoenix, or Codex `[otel]` export
was converted when the importer was written.
