import { describe, expect, it } from "vitest";
import {
  findingGutterMarkers,
  healthScore,
  parseSidecarLines,
  type FindingRecord,
} from "./sidecars";

describe("healthScore", () => {
  it("matches sqrt-weighted formula band for typical demo", () => {
    const findings: FindingRecord[] = [
      {
        kind: "finding",
        seq: 0,
        detector: "rerun_without_changes",
        severity: "high",
        title: "loop",
        span_ids: ["a", "b", "c"],
        suggested_fix: "fix",
        attrs: { count: 3 },
      },
      {
        kind: "finding",
        seq: 1,
        detector: "blocked_net_retries",
        severity: "medium",
        title: "net",
        span_ids: ["n"],
        suggested_fix: "stop",
        attrs: { count: 1 },
      },
    ];
    const s = healthScore(findings);
    expect(s).toBeGreaterThanOrEqual(40);
    expect(s).toBeLessThanOrEqual(70);
  });

  it("honors attrs.weight so a contradicted claim lands in a failing band", () => {
    const findings: FindingRecord[] = [
      {
        kind: "finding",
        seq: 0,
        detector: "claim_contradicted",
        severity: "high",
        title: "Claim contradicted: all tests pass",
        span_ids: ["t1"],
        suggested_fix: "re-run",
        attrs: { weight: 55, integrity: true },
      },
    ];
    const s = healthScore(findings);
    expect(s).toBe(45);
    expect(s).toBeLessThanOrEqual(50);
  });
});

describe("findingGutterMarkers", () => {
  it("staggers markers that share similar topPx", () => {
    const spans = new Map([
      ["a", { startMs: 1000 }],
      ["b", { startMs: 1005 }],
    ]);
    const findings: FindingRecord[] = [
      {
        kind: "finding",
        seq: 0,
        detector: "d1",
        severity: "high",
        title: "t1",
        span_ids: ["a"],
        suggested_fix: "f",
      },
      {
        kind: "finding",
        seq: 1,
        detector: "d2",
        severity: "medium",
        title: "t2",
        span_ids: ["b"],
        suggested_fix: "f",
      },
    ];
    const m = findingGutterMarkers(findings, spans, 0, 0.1);
    expect(m[0].topPx).not.toBe(m[1].topPx);
  });
});
