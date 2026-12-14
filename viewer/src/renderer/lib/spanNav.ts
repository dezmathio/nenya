import type { SpanRecord } from "./traceModel";
import type { TreeNode } from "./traceModel";

export function flattenTree(nodes: TreeNode[]): SpanRecord[] {
  const out: SpanRecord[] = [];
  const walk = (n: TreeNode) => {
    out.push(n.span);
    if (!n.collapsed) n.children.forEach(walk);
  };
  nodes.forEach(walk);
  return out;
}

export function filterSpans(spans: SpanRecord[], query: string): Set<string> {
  const q = query.trim().toLowerCase();
  if (!q) return new Set(spans.map((s) => s.spanId));
  const ids = new Set<string>();
  for (const s of spans) {
    const hay = `${s.kind} ${s.label} ${s.spanId} ${JSON.stringify(s.attrs)}`.toLowerCase();
    if (hay.includes(q)) ids.add(s.spanId);
  }
  return ids;
}

export function stepSpan(flat: SpanRecord[], currentId: string | null, dir: 1 | -1): string | null {
  if (!flat.length) return null;
  if (!currentId) return flat[0].spanId;
  const i = flat.findIndex((s) => s.spanId === currentId);
  const next = flat[Math.min(flat.length - 1, Math.max(0, i + dir))];
  return next?.spanId ?? currentId;
}
