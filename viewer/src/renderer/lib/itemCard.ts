import type { SpanRecord } from "./traceModel";

export type ItemRarity = "common" | "magic" | "rare" | "legendary" | "unique";

export function rarityForSpan(sp: SpanRecord): ItemRarity {
  if (sp.status === "error") return "unique";
  if (sp.status === "blocked") return "legendary";
  if (sp.kind === "llm_call") return "rare";
  if (sp.kind === "tool_call") return "magic";
  return "common";
}

const RARITY_COLORS: Record<ItemRarity, string> = {
  common: "#c8c8c8",
  magic: "#6969ff",
  rare: "#d4a017",
  legendary: "#cf9b44",
  unique: "#c97a7a",
};

const RARITY_LABEL: Record<ItemRarity, string> = {
  common: "Common",
  magic: "Magic",
  rare: "Rare",
  legendary: "Legendary",
  unique: "Unique",
};

function flavorForSpan(sp: SpanRecord): string {
  if (sp.kind === "tool_call" && sp.attrs.command) {
    return `"Executed in the sandbox — the trace remembers."`;
  }
  if (sp.kind === "llm_call") return `"Words spent; tokens counted."`;
  if (sp.status === "error") return `"Something broke on this step."`;
  return `"A moment from the agent run."`;
}

function statLines(sp: SpanRecord): string[] {
  const lines: string[] = [];
  lines.push(`${sp.kind.replace("_", " ")}`);
  lines.push(`Status: ${sp.status}`);
  const inT = sp.attrs["gen_ai.usage.input_tokens"];
  const outT = sp.attrs["gen_ai.usage.output_tokens"];
  const cost = sp.attrs["gen_ai.usage.cost"];
  if (inT != null) lines.push(`${inT} / ${outT ?? 0} tokens`);
  if (cost != null) lines.push(`$${Number(cost).toFixed(4)} estimated`);
  if (sp.attrs.command) lines.push(String(sp.attrs.command).slice(0, 42));
  if (sp.attrs.exit_code != null) lines.push(`Exit code: ${sp.attrs.exit_code}`);
  if (sp.attrs.path) lines.push(String(sp.attrs.path));
  return lines.slice(0, 6);
}

function drawOrnateBorder(ctx: CanvasRenderingContext2D, w: number, h: number, color: string) {
  ctx.strokeStyle = "#1a120c";
  ctx.lineWidth = 3;
  ctx.strokeRect(6, 6, w - 12, h - 12);
  ctx.strokeStyle = color;
  ctx.lineWidth = 2;
  ctx.strokeRect(10, 10, w - 20, h - 20);
  ctx.strokeStyle = "#3d2a18";
  ctx.lineWidth = 1;
  ctx.strokeRect(12, 12, w - 24, h - 24);
  const corners = [
    [12, 12],
    [w - 13, 12],
    [12, h - 13],
    [w - 13, h - 13],
  ];
  ctx.fillStyle = color;
  for (const [x, y] of corners) {
    ctx.fillRect(x, y, 3, 3);
  }
}

export function renderItemCardPng(sp: SpanRecord): Uint8Array {
  const rarity = rarityForSpan(sp);
  const color = RARITY_COLORS[rarity];
  const w = 360;
  const h = 260;
  const canvas = document.createElement("canvas");
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext("2d")!;

  const bg = ctx.createLinearGradient(0, 0, 0, h);
  bg.addColorStop(0, "#1c1510");
  bg.addColorStop(0.45, "#0f0c09");
  bg.addColorStop(1, "#050403");
  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, w, h);

  ctx.fillStyle = "rgba(0,0,0,0.35)";
  ctx.fillRect(14, 14, w - 28, h - 28);

  drawOrnateBorder(ctx, w, h, color);

  ctx.fillStyle = color;
  ctx.font = "italic 12px Georgia, serif";
  ctx.fillText(RARITY_LABEL[rarity], 22, 36);

  ctx.fillStyle = color;
  ctx.font = "bold 18px Georgia, serif";
  const title = sp.label.length > 32 ? sp.label.slice(0, 30) + "…" : sp.label;
  ctx.fillText(title, 22, 62);

  ctx.strokeStyle = "#4a3828";
  ctx.beginPath();
  ctx.moveTo(22, 72);
  ctx.lineTo(w - 22, 72);
  ctx.stroke();

  ctx.font = "13px Georgia, serif";
  ctx.fillStyle = "#c9b896";
  let y = 94;
  for (const line of statLines(sp)) {
    ctx.fillText(line, 22, y);
    y += 20;
  }

  ctx.fillStyle = "#6b5d48";
  ctx.font = "italic 11px Georgia, serif";
  const flavor = flavorForSpan(sp);
  ctx.fillText(flavor, 22, h - 28);

  ctx.fillStyle = "#4a4035";
  ctx.font = "9px sans-serif";
  ctx.fillText(`span ${sp.spanId.slice(0, 12)}…`, 22, h - 12);

  const data = canvas.toDataURL("image/png").split(",")[1];
  const bin = atob(data);
  const arr = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
  return arr;
}

export function showItemCardPreview(sp: SpanRecord): void {
  const png = renderItemCardPng(sp);
  const old = document.getElementById("gallery-item-card");
  old?.remove();
  const wrap = document.createElement("div");
  wrap.id = "gallery-item-card";
  wrap.style.cssText =
    "position:fixed;inset:0;display:flex;align-items:center;justify-content:center;background:rgba(0,0,0,0.75);z-index:300";
  const img = document.createElement("img");
  img.src = URL.createObjectURL(new Blob([png], { type: "image/png" }));
  img.alt = "Item card";
  wrap.appendChild(img);
  document.body.appendChild(wrap);
}
