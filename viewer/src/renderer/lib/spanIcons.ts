import type { SpanKind } from "./traceModel";

const ICONS: Record<string, string> = {
  run: "◆",
  agent: "◎",
  llm_call: "✦",
  thinking: "…",
  tool_call: "⚙",
  fs_change: "▤",
  net: "⬡",
  error: "✕",
  policy: "⛨",
  observer_note: "◈",
  finding: "!",
};

export function spanIcon(kind: SpanKind | string): string {
  return ICONS[kind] ?? "•";
}
