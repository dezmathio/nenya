import { describe, expect, it } from "vitest";
import {
  buildSpans,
  buildTree,
  layoutTimeline,
  parseJsonl,
  assignRepeatCounts,
  findRootAgentId,
} from "./traceModel";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const DEMO = resolve(__dirname, "../../../../examples/traces/scripted-demo.jsonl");

describe("parseJsonl and tree", () => {
  it("loads demo trace and builds parent/child tree", () => {
    const text = readFileSync(DEMO, "utf8");
    const events = parseJsonl(text);
    expect(events.length).toBeGreaterThan(10);
    expect(events[0].seq).toBe(0);
    const spans = buildSpans(events);
    assignRepeatCounts(spans);
    const roots = buildTree(spans);
    expect(roots.length).toBeGreaterThan(0);
    const run = spans.get(roots[0].span.spanId);
    expect(run?.kind).toBe("run");
    const shellSpans = [...spans.values()].filter(
      (s) => s.attrs["gen_ai.tool.name"] === "shell"
    );
    expect(shellSpans.length).toBeGreaterThanOrEqual(3);
    const withBadge = shellSpans.filter((s) => (s.repeatCount ?? 0) >= 3);
    expect(withBadge.length).toBeGreaterThan(0);
  });
});

describe("layoutTimeline", () => {
  it("places tool spans in tools lane with positive height", () => {
    const text = readFileSync(DEMO, "utf8");
    const events = parseJsonl(text);
    const spans = buildSpans(events);
    const rootAgent = findRootAgentId(spans);
    const origin = Math.min(...[...spans.values()].map((s) => s.startMs));
    const blocks = layoutTimeline(spans, rootAgent, {
      pxPerMs: 0.05,
      minHeightPx: 8,
      originMs: origin,
    });
    expect(blocks.some((b) => b.lane === "tools")).toBe(true);
    expect(blocks.every((b) => b.heightPx >= 8)).toBe(true);
    const tools = blocks.filter((b) => b.lane === "tools");
    expect(tools[0].topPx).toBeLessThanOrEqual(tools[tools.length - 1].topPx);
  });
});
