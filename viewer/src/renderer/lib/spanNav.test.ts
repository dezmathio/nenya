import { describe, expect, it } from "vitest";
import { filterSpans, flattenTree, stepSpan } from "./spanNav";
import { buildSpans, buildTree, parseJsonl, type SpanRecord } from "./traceModel";

const sample = parseJsonl(`
{"seq":0,"ts":"2026-01-01T00:00:00Z","trace_id":"x","kind":"run","phase":"start","span_id":"r","parent_id":null,"status":"running","attrs":{}}
{"seq":1,"ts":"2026-01-01T00:00:01Z","trace_id":"x","kind":"tool_call","phase":"start","span_id":"t","parent_id":"r","status":"running","attrs":{"gen_ai.tool.name":"shell"}}
{"seq":2,"ts":"2026-01-01T00:00:02Z","trace_id":"x","kind":"tool_call","phase":"end","span_id":"t","parent_id":"r","status":"ok","attrs":{"gen_ai.tool.name":"shell"}}
`);

describe("spanNav", () => {
  it("flattens tree in order", () => {
    const spans = buildSpans(sample);
    const tree = buildTree(spans);
    const flat = flattenTree(tree);
    expect(flat.map((s) => s.spanId)).toEqual(["r", "t"]);
  });

  it("steps with j/k directions", () => {
    const spans = buildSpans(sample);
    const flat = [...spans.values()];
    expect(stepSpan(flat, null, 1)).toBe("r");
    expect(stepSpan(flat, "r", 1)).toBe("t");
    expect(stepSpan(flat, "t", -1)).toBe("r");
  });

  it("filters by query", () => {
    const spans = buildSpans(sample);
    const flat = [...spans.values()] as SpanRecord[];
    const ids = filterSpans(flat, "shell");
    expect(ids.has("t")).toBe(true);
    expect(ids.has("r")).toBe(false);
  });
});
