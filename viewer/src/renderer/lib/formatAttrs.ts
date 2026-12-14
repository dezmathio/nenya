/** Pretty-print span attrs for inspector (parse embedded JSON strings). */

function tryParseJsonString(s: string): unknown {
  try {
    return JSON.parse(s);
  } catch {
    return s.replace(/\\n/g, "\n").replace(/\\t/g, "\t").replace(/\\"/g, '"');
  }
}

export function attrsForDisplay(attrs: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(attrs)) {
    if (typeof v === "string" && (k === "tool.input" || k === "tool.output" || k.endsWith(".input") || k.endsWith(".output"))) {
      out[k] = tryParseJsonString(v);
      continue;
    }
    if (typeof v === "string" && (v.startsWith("{") || v.startsWith("["))) {
      out[k] = tryParseJsonString(v);
      continue;
    }
    out[k] = v;
  }
  return out;
}

export function formatAttrsJson(attrs: Record<string, unknown>): string {
  return JSON.stringify(attrsForDisplay(attrs), null, 2);
}
