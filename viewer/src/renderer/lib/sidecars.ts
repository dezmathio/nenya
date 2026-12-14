export interface FindingRecord {
  kind: "finding";
  seq: number;
  detector: string;
  severity: "low" | "medium" | "high";
  title: string;
  span_ids: string[];
  suggested_fix: string;
  attrs?: Record<string, unknown>;
}

export interface ObserverNoteRecord {
  kind: "observer_note";
  seq: number;
  ts: string;
  text: string;
  span_ids: string[];
  severity: string;
}

export function parseSidecarLines<T>(text: string): T[] {
  const out: T[] = [];
  for (const line of text.split("\n")) {
    const t = line.trim();
    if (t) out.push(JSON.parse(t) as T);
  }
  return out;
}

export function findingsPath(tracePath: string): string {
  return `${tracePath}.findings.jsonl`;
}

export function notesPath(tracePath: string): string {
  return `${tracePath}.notes.jsonl`;
}

const SEVERITY_WEIGHT: Record<string, number> = { high: 18, medium: 12, low: 5 };

function findingWeight(f: FindingRecord): number {
  const raw = f.attrs?.weight;
  if (typeof raw === "number" && Number.isFinite(raw)) return raw;
  if (typeof raw === "string" && raw.trim() !== "" && Number.isFinite(Number(raw))) {
    return Number(raw);
  }
  return SEVERITY_WEIGHT[f.severity] ?? 10;
}

/** Mirrors python/observe/lint/HEALTH.md (honors attrs.weight for integrity hits). */
export function healthScore(findings: FindingRecord[]): number {
  let total = 0;
  for (const f of findings) {
    const count = Number(f.attrs?.count ?? f.span_ids.length ?? 1);
    const w = findingWeight(f);
    total += w * Math.sqrt(Math.max(1, count));
  }
  return Math.max(0, Math.min(100, Math.round(100 - total)));
}

export function loopCollapseFromFindings(
  findings: FindingRecord[],
  spans: Map<string, { startMs: number; endMs: number; label: string }>,
  originMs: number,
  pxPerMs: number
): { topPx: number; heightPx: number; label: string } | null {
  const rerun = findings.find((f) => f.detector === "rerun_without_changes");
  if (!rerun || !rerun.span_ids.length) return null;
  const times = rerun.span_ids
    .map((id) => spans.get(id))
    .filter(Boolean) as { startMs: number; endMs: number }[];
  if (!times.length) return null;
  const startMs = Math.min(...times.map((t) => t.startMs));
  const endMs = Math.max(...times.map((t) => t.endMs));
  const topPx = (startMs - originMs) * pxPerMs;
  const heightPx = Math.max((endMs - startMs) * pxPerMs, 28);
  const count = Number(rerun.attrs?.count ?? rerun.span_ids.length);
  return { topPx, heightPx, label: `pytest ×${count} · no file changes` };
}

export function findingGutterMarkers(
  findings: FindingRecord[],
  spans: Map<string, { startMs: number }>,
  originMs: number,
  pxPerMs: number
): { findingSeq: number; topPx: number; severity: string; lane: number }[] {
  const raw = findings.map((f) => {
    const first = f.span_ids.map((id) => spans.get(id)).find(Boolean);
    const topPx = first ? (first.startMs - originMs) * pxPerMs + 24 : 0;
    return { findingSeq: f.seq, topPx, severity: f.severity };
  });
  raw.sort((a, b) => a.topPx - b.topPx);
  const clusterGap = 14;
  let lane = 0;
  let lastTop = -999;
  return raw.map((m) => {
    if (m.topPx - lastTop < clusterGap) {
      lane = (lane + 1) % 3;
    } else {
      lane = 0;
    }
    lastTop = m.topPx;
    return { ...m, topPx: m.topPx + lane * 6, lane };
  });
}
