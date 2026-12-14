/**
 * Procedural Nenya ring logos → SVG, PNGs, comparison sheet.
 * Variants: hoop-a | hoop-b | hoop-c (default chosen: hoop-b).
 */
import { writeFileSync, mkdirSync, copyFileSync, readFileSync } from "fs";
import { join, dirname } from "path";
import { fileURLToPath } from "url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const outDir = join(__dirname, "../resources/nenya");
const docsAssets = join(__dirname, "../../docs/assets");
const docsShots = join(__dirname, "../../docs/screenshots");
const artifactsDir = "/opt/cursor/artifacts";

const PALETTE = {
  o: "#2a3340",
  H: "#E4EBF4",
  M: "#8B99A8",
  S: "#4a5564",
  P: "#9BA8B8",
  W: "#FFFFFF",
  F: "#E8F2FF",
  f: "#C8D8EC",
  d: "#A0B4CC",
  G: "#B8DCFF",
};

/** @typedef {'o'|'H'|'M'|'S'|'P'|'W'|'F'|'f'|'d'|'G'|'.'} Pixel */

/**
 * @param {object} p
 * @param {number} [p.cy]
 * @param {number} [p.orx]
 * @param {number} [p.ory]
 * @param {number} [p.irx]
 * @param {number} [p.iry]
 * @param {number} [p.frontBoost]
 */
function buildHoopGrid(p = {}) {
  const cx = 16;
  const cy = p.cy ?? 18;
  const orx = p.orx ?? 11;
  const ory = p.ory ?? 7;
  const irx = p.irx ?? 7.8;
  const iry = p.iry ?? 4.6;
  const frontBoost = p.frontBoost ?? 0.55;

  /** @type {Pixel[][]} */
  const grid = Array.from({ length: 32 }, () => Array(32).fill("."));

  const outer = (x, y, grow = 0) => {
    const dx = (x - cx) / (orx + grow);
    const dy = (y - cy) / (ory + grow * 0.35);
    return dx * dx + dy * dy <= 1;
  };

  const inner = (x, y) => {
    const tilt = y < cy ? 0.35 : -frontBoost;
    const icx = cx;
    const icy = cy + tilt;
    const rx = irx - (y > cy + 1 ? 0.9 : 0);
    const ry = iry - (y > cy + 1 ? 0.5 : y < cy - 2 ? 0.35 : 0);
    const dx = (x - icx) / rx;
    const dy = (y - icy) / ry;
    return dx * dx + dy * dy <= 1;
  };

  for (let y = 0; y < 32; y++) {
    for (let x = 0; x < 32; x++) {
      if (!outer(x, y) || inner(x, y)) continue;
      const onOuterEdge = outer(x, y) && !outer(x, y, -0.45);
      const topLeft = x <= cx - 1 && y <= cy - 1;
      const botRight = x >= cx && y >= cy;
      let ch = "M";
      if (onOuterEdge) ch = "o";
      else if (topLeft) ch = "H";
      else if (botRight) ch = "S";
      grid[y][x] = ch;
    }
  }

  // Faceted stone ~6×5 + prongs (raised above band)
  const stone = [
    " .G. ",
    "GWFWG",
    "WFFFW",
    "WfddW",
    " PWP ",
  ];
  const stoneY0 = 3;
  const stoneX0 = 13;
  for (let row = 0; row < stone.length; row++) {
    for (let col = 0; col < stone[row].length; col++) {
      const ch = stone[row][col];
      if (ch === " ") continue;
      const x = stoneX0 + col;
      const y = stoneY0 + row;
      if (x >= 0 && x < 32 && y >= 0 && y < 32) grid[y][x] = ch;
    }
  }

  // Sparkle cross (top-right of stone)
  const spark = [
    [21, 2, "G"],
    [20, 3, "G"],
    [22, 3, "G"],
    [21, 3, "W"],
    [21, 4, "G"],
  ];
  for (const [x, y, c] of spark) {
    if (grid[y][x] === ".") grid[y][x] = c;
  }

  return grid.map((row) => row.join(""));
}

const VARIANTS = {
  "hoop-a": buildHoopGrid({ irx: 8.1, iry: 4.8, frontBoost: 0.45 }),
  "hoop-b": buildHoopGrid({ irx: 7.8, iry: 4.6, frontBoost: 0.55 }),
  "hoop-c": buildHoopGrid({ cy: 19, orx: 11.2, ory: 7.2, irx: 7.5, iry: 4.4, frontBoost: 0.65 }),
};

function buildSvg(grid) {
  let rects = "";
  for (let y = 0; y < 32; y++) {
    for (let x = 0; x < 32; x++) {
      const ch = grid[y][x];
      if (ch === ".") continue;
      const fill = PALETTE[ch];
      if (!fill) throw new Error(`Unknown ${ch} at ${x},${y}`);
      rects += `<rect x="${x}" y="${y}" width="1" height="1" fill="${fill}"/>\n`;
    }
  }
  return `<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32" width="32" height="32" shape-rendering="crispEdges">
${rects}</svg>`;
}

async function pngFromSvg(sharp, svgBuf, size) {
  return sharp(svgBuf).resize(size, size, { kernel: sharp.kernel.nearest }).png().toBuffer();
}

async function assertNonBlank(sharp, pngBuf, label) {
  const { data, info } = await sharp(pngBuf).raw().toBuffer({ resolveWithObject: true });
  const channels = info.channels;
  let sum = 0;
  const n = info.width * info.height;
  for (let i = 0; i < data.length; i += channels) {
    sum += data[i] + data[i + 1] + data[i + 2];
  }
  const mean = sum / (n * 3);
  if (mean < 8) throw new Error(`${label}: PNG appears blank (mean rgb ${mean.toFixed(1)})`);
  return mean;
}

async function verifyLogoOnDark(sharp, svgBuf, size, label) {
  const composed = await sharp(svgBuf)
    .resize(size, size, { kernel: sharp.kernel.nearest })
    .flatten({ background: "#09090b" })
    .png()
    .toBuffer();
  if (composed.length < 80) {
    throw new Error(`${label}: PNG too small (${composed.length} bytes), SVG render may have failed`);
  }
  await assertNonBlank(sharp, composed, label);
  return composed;
}

async function main() {
  const sharp = (await import("sharp")).default;
  mkdirSync(outDir, { recursive: true });
  mkdirSync(docsAssets, { recursive: true });
  mkdirSync(docsShots, { recursive: true });

  const variantBuffers = {};
  for (const [name, rows] of Object.entries(VARIANTS)) {
    if (rows.length !== 32 || rows.some((r) => r.length !== 32)) {
      throw new Error(`${name}: invalid grid`);
    }
    const svg = buildSvg(rows);
    writeFileSync(join(outDir, `nenya-${name}-32.svg`), svg);
    variantBuffers[name] = Buffer.from(svg);
  }

  const chosen = process.env.NENYA_LOGO_VARIANT || "hoop-c";
  if (!variantBuffers[chosen]) throw new Error(`Unknown variant ${chosen}`);

  const sizes = [16, 32, 64, 128, 256, 512];
  const chosenSvg = variantBuffers[chosen];
  for (const size of sizes) {
    const buf = await pngFromSvg(sharp, chosenSvg, size);
    if (size === 16) {
      const composed = await verifyLogoOnDark(sharp, chosenSvg, 16, "nenya-16-on-dark");
      writeFileSync(join(outDir, "nenya-16-verify-on-dark.png"), composed);
      console.log("Verified nenya-16 reads on dark background");
    }
    writeFileSync(join(outDir, `nenya-${size}.png`), buf);
    if (size === 128) writeFileSync(join(docsAssets, "nenya-128.png"), buf);
    if (size === 32) writeFileSync(join(docsAssets, "nenya-32.png"), buf);
  }
  writeFileSync(join(outDir, "nenya-32.svg"), buildSvg(VARIANTS[chosen]));
  writeFileSync(join(docsAssets, "nenya-32.svg"), buildSvg(VARIANTS[chosen]));
  copyFileSync(join(outDir, "nenya-512.png"), join(outDir, "icon.png"));

  const bg = "#09090b";
  const pad = 24;
  const labelH = 20;
  const cols = [16, 32, 128];
  const rowW = pad + 16 + pad + 32 + pad + 128 + pad;
  const rowH = labelH + 128 + pad;
  const sheetW = pad + rowW + pad;
  const sheetH = pad + (rowH + pad) * 3;

  const composites = [];
  let yOff = pad;
  for (const svgBuf of Object.values(variantBuffers)) {
    let xOff = pad + 52;
    for (const size of cols) {
      const img = await pngFromSvg(sharp, svgBuf, size);
      const yImg = yOff + labelH + (128 - size) / 2;
      composites.push({ input: img, left: Math.round(xOff), top: Math.round(yImg) });
      xOff += size + pad;
    }
    yOff += rowH + pad;
  }

  const sheet = await sharp({
    create: { width: sheetW, height: sheetH, channels: 3, background: bg },
  })
    .composite(composites)
    .png()
    .toBuffer();

  await assertNonBlank(sharp, sheet, "comparison sheet");
  const sheetPath = join(docsShots, "nenya-logo-comparison.png");
  writeFileSync(sheetPath, sheet);
  try {
    copyFileSync(sheetPath, join(artifactsDir, "nenya-logo-comparison.png"));
  } catch {
    /* optional */
  }

  console.log(`Chosen variant: ${chosen}`);
  console.log("Wrote comparison", sheetPath);
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
