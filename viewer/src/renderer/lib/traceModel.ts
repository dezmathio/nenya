export type SpanKind =
  | "run"
  | "agent"
  | "llm_call"
  | "thinking"
  | "tool_call"
  | "fs_change"
  | "net"
  | "error"
  | "observer_note"
  | "finding"
  | "policy";

export type SpanPhase = "start" | "update" | "end";
export type SpanStatus = "ok" | "error" | "blocked" | "running" | "cancelled";

export interface ObserveEvent {
  ts: string;
  seq: number;
  trace_id: string;
  span_id: string;
  parent_id: string | null;
  kind: SpanKind;
  phase: SpanPhase;
  status?: SpanStatus;
  agent?: string;
  schema_version?: string;
  attrs?: Record<string, unknown>;
}

export interface SpanRecord {
  spanId: string;
  parentId: string | null;
  kind: SpanKind;
  agent?: string;
  status: SpanStatus;
  startMs: number;
  endMs: number;
  attrs: Record<string, unknown>;
  label: string;
  repeatKey?: string;
  repeatCount?: number;
}

export interface TreeNode {
  span: SpanRecord;
  children: TreeNode[];
  collapsed: boolean;
}

export type TimelineLane = "agent" | "llm" | "tools" | "sub";

export interface TimelineBlock {
  spanId: string;
  lane: TimelineLane;
  topPx: number;
  heightPx: number;
  label: string;
  status: SpanStatus;
  startMs: number;
  endMs: number;
}

export interface RunSummary {
  traceId: string;
  runName: string;
  task?: string;
  live: boolean;
  startMs: number;
  endMs: number;
  inputTokens: number;
  outputTokens: number;
  costUsd: number;
  status: SpanStatus;
}

export function parseJsonl(text: string): ObserveEvent[] {
  const events: ObserveEvent[] = [];
  for (const line of text.split("\n")) {
    const t = line.trim();
    if (!t) continue;
    events.push(JSON.parse(t) as ObserveEvent);
  }
  events.sort((a, b) => a.seq - b.seq);
  return events;
}

function tsMs(ts: string): number {
  return Date.parse(ts);
}

function spanLabel(kind: SpanKind, attrs: Record<string, unknown>, agent?: string): string {
  if (kind === "tool_call") {
    const tool = attrs["gen_ai.tool.name"] as string | undefined;
    const cmd = attrs.command as string | undefined;
    const path = attrs.path as string | undefined;
    if (tool === "shell" && cmd) return `shell '${cmd.length > 24 ? cmd.slice(0, 24) + "…" : cmd}'`;
    if (tool === "read_file" && path) return `read_file ${path}`;
    if (tool === "edit_file" && path) return `edit_file ${path}`;
    return tool ?? "tool_call";
  }
  if (kind === "agent") {
    return `agent '${agent ?? "agent"}'`;
  }
  if (kind === "llm_call") {
    const step = attrs.step;
    return step !== undefined ? `llm_call #${step}` : "llm_call";
  }
  if (kind === "run") return attrs.task ? `run: ${attrs.task}` : "run";
  if (kind === "thinking") return "thinking…";
  if (kind === "net") return `net ${attrs.host ?? attrs.url ?? ""}`.trim();
  if (kind === "policy") return "policy";
  if (kind === "fs_change") return "fs_change";
  return kind;
}

function toolRepeatKey(attrs: Record<string, unknown>): string | undefined {
  const tool = attrs["gen_ai.tool.name"];
  if (!tool) return undefined;
  const input = attrs["tool.input"] ?? attrs.command ?? attrs.path;
  return `${tool}|${typeof input === "string" ? input : JSON.stringify(input)}`;
}

export function buildSpans(events: ObserveEvent[]): Map<string, SpanRecord> {
  const map = new Map<string, SpanRecord>();
  for (const ev of events) {
    let rec = map.get(ev.span_id);
    if (!rec) {
      rec = {
        spanId: ev.span_id,
        parentId: ev.parent_id,
        kind: ev.kind,
        agent: ev.agent,
        status: ev.status ?? "running",
        startMs: tsMs(ev.ts),
        endMs: tsMs(ev.ts),
        attrs: { ...(ev.attrs ?? {}) },
        label: spanLabel(ev.kind, ev.attrs ?? {}, ev.agent),
      };
      map.set(ev.span_id, rec);
    } else {
      if (ev.parent_id !== undefined) rec.parentId = ev.parent_id;
      if (ev.agent) rec.agent = ev.agent;
      if (ev.attrs) rec.attrs = { ...rec.attrs, ...ev.attrs };
      if (ev.phase === "end" && ev.status) rec.status = ev.status;
      else if (ev.status && ev.status !== "running") rec.status = ev.status;
      rec.endMs = Math.max(rec.endMs, tsMs(ev.ts));
      if (ev.phase === "start") rec.startMs = Math.min(rec.startMs, tsMs(ev.ts));
      rec.label = spanLabel(rec.kind, rec.attrs, rec.agent);
    }
  }
  return map;
}

export function assignRepeatCounts(spans: Map<string, SpanRecord>): void {
  const groups = new Map<string, SpanRecord[]>();
  for (const sp of spans.values()) {
    if (sp.kind !== "tool_call") continue;
    const key = toolRepeatKey(sp.attrs);
    if (!key) continue;
    sp.repeatKey = key;
    const list = groups.get(key) ?? [];
    list.push(sp);
    groups.set(key, list);
  }
  for (const list of groups.values()) {
    const n = list.length;
    if (n > 1) {
      for (const sp of list) {
        sp.repeatCount = n;
      }
    }
  }
}

export function buildTree(spans: Map<string, SpanRecord>): TreeNode[] {
  const nodes = new Map<string, TreeNode>();
  for (const sp of spans.values()) {
    nodes.set(sp.spanId, { span: sp, children: [], collapsed: false });
  }
  const roots: TreeNode[] = [];
  for (const node of nodes.values()) {
    const pid = node.span.parentId;
    if (pid && nodes.has(pid)) {
      nodes.get(pid)!.children.push(node);
    } else {
      roots.push(node);
    }
  }
  const sortRec = (n: TreeNode) => {
    n.children.sort((a, b) => a.span.startMs - b.span.startMs);
    n.children.forEach(sortRec);
  };
  roots.sort((a, b) => a.span.startMs - b.span.startMs);
  roots.forEach(sortRec);
  return roots;
}

export function laneForSpan(sp: SpanRecord, rootAgentId: string | null): TimelineLane | null {
  if (sp.kind === "run" || sp.kind === "net" || sp.kind === "policy") return null;
  if (sp.kind === "agent") {
    return sp.spanId === rootAgentId ? "agent" : "sub";
  }
  if (sp.kind === "llm_call" || sp.kind === "thinking") return "llm";
  if (sp.kind === "tool_call" || sp.kind === "fs_change") return "tools";
  if (sp.kind === "error") return "tools";
  return "tools";
}

export function findRootAgentId(spans: Map<string, SpanRecord>): string | null {
  for (const sp of spans.values()) {
    if (sp.kind === "agent") return sp.spanId;
  }
  return null;
}

export function layoutTimeline(
  spans: Map<string, SpanRecord>,
  rootAgentId: string | null,
  opts: { pxPerMs: number; minHeightPx: number; originMs: number }
): TimelineBlock[] {
  const blocks: TimelineBlock[] = [];
  for (const sp of spans.values()) {
    const lane = laneForSpan(sp, rootAgentId);
    if (!lane) continue;
    const dur = Math.max(sp.endMs - sp.startMs, 1);
    const heightPx = Math.max(dur * opts.pxPerMs, opts.minHeightPx);
    const topPx = (sp.startMs - opts.originMs) * opts.pxPerMs;
    blocks.push({
      spanId: sp.spanId,
      lane,
      topPx,
      heightPx,
      label: sp.label,
      status: sp.status,
      startMs: sp.startMs,
      endMs: sp.endMs,
    });
  }
  return blocks.sort((a, b) => a.topPx - b.topPx);
}

export function summarizeRun(events: ObserveEvent[], spans: Map<string, SpanRecord>, live: boolean): RunSummary {
  const traceId = events[0]?.trace_id ?? "unknown";
  let task: string | undefined;
  let status: SpanStatus = "running";
  let inputTokens = 0;
  let outputTokens = 0;
  let costUsd = 0;
  for (const ev of events) {
    if (ev.kind === "run" && ev.phase === "start") {
      task = (ev.attrs?.task as string) ?? (ev.attrs?.["agent.default"] as string);
    }
    if (ev.kind === "agent" && ev.phase === "start" && ev.attrs?.task) {
      task = ev.attrs.task as string;
    }
    if (ev.kind === "run" && ev.phase === "end" && ev.status) status = ev.status;
    if (ev.kind === "llm_call" && ev.phase === "end") {
      const attrs = ev.attrs ?? {};
      const inT = attrs["gen_ai.usage.input_tokens"] as number | undefined;
      const outT = attrs["gen_ai.usage.output_tokens"] as number | undefined;
      if (typeof inT === "number") inputTokens += inT;
      if (typeof outT === "number") outputTokens += outT;
      const cost = attrs["gen_ai.usage.cost"] as number | undefined;
      if (typeof cost === "number") costUsd += cost;
    }
  }
  const startMs = events.length ? Math.min(...[...spans.values()].map((s) => s.startMs)) : 0;
  const endMs = events.length ? Math.max(...[...spans.values()].map((s) => s.endMs)) : startMs;
  const runName = task ? `run: ${task}` : traceId.slice(0, 12);
  return {
    traceId,
    runName,
    task,
    live,
    startMs,
    endMs,
    inputTokens,
    outputTokens,
    costUsd,
    status: live ? "running" : status,
  };
}

export function spansActiveAt(spans: Map<string, SpanRecord>, tMs: number): Set<string> {
  const active = new Set<string>();
  for (const sp of spans.values()) {
    if (sp.startMs <= tMs && tMs <= sp.endMs) active.add(sp.spanId);
  }
  return active;
}

export function formatDuration(ms: number): string {
  const sec = Math.floor(ms / 1000);
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

export function formatElapsed(fromMs: number, toMs: number): string {
  return formatDuration(Math.max(0, toMs - fromMs));
}

export function findParentSpanId(spanId: string, spans: Map<string, SpanRecord>): string | null {
  return spans.get(spanId)?.parentId ?? null;
}

export function securityEvents(spans: Map<string, SpanRecord>): SpanRecord[] {
  return [...spans.values()].filter(
    (s) => (s.kind === "net" && s.status === "blocked") || s.kind === "policy"
  );
}
