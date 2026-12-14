/**
 * Capture Nenya gallery screenshots with render waits + blank checks.
 */
import electron from "electron";
const { app, BrowserWindow } = electron;
import { join, dirname, resolve } from "path";
import { fileURLToPath } from "url";
import { mkdirSync, existsSync, readFileSync, copyFileSync } from "fs";
import { writeFile, readFile } from "fs/promises";

const __dirname = dirname(fileURLToPath(import.meta.url));
const root = resolve(__dirname, "..");
const docsDir = resolve(root, "../docs/screenshots");
const artifactsDir = "/opt/cursor/artifacts";
const iconPath = join(root, "resources/nenya/icon.png");

const demoTrace =
  process.env.OBSERVE_DEMO_TRACE ||
  resolve(root, "../examples/traces/scripted-demo.jsonl");

function loadTraceMeta() {
  const lines = readFileSync(demoTrace, "utf8").trim().split("\n");
  const events = lines.map((l) => JSON.parse(l));
  let shellPytest = "";
  let editFile = "";
  for (const e of events) {
    if (e.kind === "tool_call" && e.phase === "end") {
      const a = e.attrs || {};
      if (a["gen_ai.tool.name"] === "shell" && a.command === "pytest -q" && a.exit_code !== 0) {
        shellPytest = e.span_id;
      }
      if (a["gen_ai.tool.name"] === "edit_file" && !editFile) editFile = e.span_id;
    }
  }
  return { shellPytest, editFile };
}

async function wait(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

async function waitForAppReady(win) {
  await wait(3500);
  const ok = await win.webContents.executeJavaScript(`
    (() => {
      const root = document.querySelector("#root");
      return !!(root && root.children.length > 0 && typeof window.__observeShowWelcome === "function");
    })()
  `);
  if (!ok) throw new Error("App UI did not become ready");
}

async function waitForSelector(win, selector, timeoutMs = 15000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    const ok = await win.webContents.executeJavaScript(
      `(() => {
        const el = document.querySelector(${JSON.stringify(selector)});
        return !!(el && el.getBoundingClientRect().width > 8);
      })()`
    );
    if (ok) {
      await wait(250);
      return;
    }
    await wait(120);
  }
  throw new Error(`Timeout waiting for ${selector}`);
}

async function assertPngNotBlank(pngPath, minMean = 12) {
  const sharp = (await import("sharp")).default;
  const buf = await readFile(pngPath);
  const { data, info } = await sharp(buf).raw().toBuffer({ resolveWithObject: true });
  const channels = info.channels;
  let sum = 0;
  const n = info.width * info.height;
  for (let i = 0; i < data.length; i += channels) {
    sum += data[i] + data[i + 1] + data[i + 2];
  }
  const mean = sum / (n * 3);
  if (mean < minMean) {
    throw new Error(`${pngPath} looks blank (mean rgb ${mean.toFixed(1)})`);
  }
  console.log(`Verified ${pngPath} mean=${mean.toFixed(1)} size=${buf.length}`);
  return mean;
}

async function capturePageSafe(win, rect = null, timeoutMs = 12000) {
  await wait(250);
  const task = rect ? win.webContents.capturePage(rect) : win.webContents.capturePage();
  return Promise.race([
    task,
    new Promise((_, reject) => setTimeout(() => reject(new Error("capturePage timeout")), timeoutMs)),
  ]);
}

async function saveShot(win, name, rect = null) {
  const pngPath = join(docsDir, name);
  console.log("Capturing", name, rect ? "region" : "full");
  const image = await capturePageSafe(win, rect);
  const png = image.toPNG();
  await writeFile(pngPath, png);
  await assertPngNotBlank(pngPath);
  try {
    copyFileSync(pngPath, join(artifactsDir, name));
  } catch {
    /* optional */
  }
  console.log("Wrote", pngPath);
}

async function captureElement(win, selector, name) {
  const rect = await win.webContents.executeJavaScript(`
    (() => {
      const el = document.querySelector(${JSON.stringify(selector)});
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return {
        x: Math.max(0, Math.round(r.x - 24)),
        y: Math.max(0, Math.round(r.y - 24)),
        width: Math.round(r.width + 48),
        height: Math.round(r.height + 48),
      };
    })()
  `);
  if (!rect || rect.width < 50) throw new Error(`No rect for ${selector}`);
  await wait(200);
  await saveShot(win, name, rect);
}

async function main() {
  mkdirSync(docsDir, { recursive: true });
  mkdirSync(artifactsDir, { recursive: true });
  app.commandLine.appendSwitch("disable-gpu");
  if (!existsSync(demoTrace)) {
    console.error("Missing trace", demoTrace);
    process.exit(1);
  }

  const meta = loadTraceMeta();
  const traceText = readFileSync(demoTrace, "utf8");
  const findingsPath = `${demoTrace}.findings.jsonl`;
  const notesPath = `${demoTrace}.notes.jsonl`;
  const findingsText = existsSync(findingsPath) ? readFileSync(findingsPath, "utf8") : "";
  const notesText = existsSync(notesPath) ? readFileSync(notesPath, "utf8") : "";

  await app.whenReady();
  const win = new BrowserWindow({
    width: 1400,
    height: 900,
    show: true,
    backgroundColor: "#09090b",
    icon: existsSync(iconPath) ? iconPath : undefined,
    webPreferences: {
      preload: join(root, "out/preload/index.js"),
      contextIsolation: true,
      backgroundThrottling: false,
    },
  });

  win.webContents.setBackgroundThrottling(false);
  console.log("Loading renderer…");
  const loadDone = new Promise((r) => win.webContents.once("did-finish-load", r));
  await win.loadFile(join(root, "out/renderer/index.html"));
  await loadDone;
  console.log("Waiting for React…");
  await waitForAppReady(win);

  let hasWelcome = await win.webContents.executeJavaScript(`!!document.querySelector(".welcome-card")`);
  if (!hasWelcome) {
    await win.webContents.executeJavaScript(`window.__observeShowWelcome && window.__observeShowWelcome()`);
    await wait(800);
  }
  await waitForSelector(win, ".welcome-card", 20000);
  await win.webContents.executeJavaScript(`
    new Promise((resolve) => {
      const img = document.querySelector(".welcome-logo");
      if (!img) return resolve(true);
      if (img.complete && img.naturalWidth > 0) return resolve(true);
      img.onload = () => resolve(true);
      img.onerror = () => resolve(true);
      setTimeout(() => resolve(true), 3000);
    })
  `);
  await wait(500);
  await captureElement(win, ".welcome-card", "nenya-01-welcome-empty.png");

  win.webContents.send("trace:opened", {
    path: demoTrace,
    text: traceText,
    live: false,
    findingsText,
    notesText,
  });
  await waitForSelector(win, ".main-grid");
  await wait(800);

  const setTab = (tab) =>
    win.webContents.executeJavaScript(`window.__observeSetTab && window.__observeSetTab(${JSON.stringify(tab)})`);
  const selectSpan = (id) =>
    win.webContents.executeJavaScript(
      `window.__observeSelectSpan && window.__observeSelectSpan(${JSON.stringify(id)})`
    );

  await setTab("observer");
  await wait(500);
  await saveShot(win, "nenya-02-main-view.png");

  await win.webContents.executeJavaScript(`window.__observeOpenCommandPalette && window.__observeOpenCommandPalette()`);
  await waitForSelector(win, ".command-palette");
  await saveShot(win, "nenya-03-command-palette.png");
  await win.webContents.executeJavaScript(`document.querySelector('.modal-backdrop')?.click()`);
  await wait(300);

  const inspectId = meta.editFile || meta.shellPytest;
  await selectSpan(inspectId);
  await wait(700);
  await saveShot(win, "nenya-04-inspector-diff.png");

  await setTab("issues");
  await wait(500);
  await saveShot(win, "nenya-05-issues.png");

  await selectSpan(meta.shellPytest);
  await wait(300);
  const b64 = await win.webContents.executeJavaScript(
    `window.__nenyaItemCardPngBase64 && window.__nenyaItemCardPngBase64(${JSON.stringify(meta.shellPytest)})`
  );
  if (!b64) throw new Error("Item card PNG export failed");
  const cardPath = join(docsDir, "nenya-06-item-card.png");
  await writeFile(cardPath, Buffer.from(b64, "base64"));
  await assertPngNotBlank(cardPath, 8);
  try {
    copyFileSync(cardPath, join(artifactsDir, "nenya-06-item-card.png"));
  } catch {
    /* optional */
  }
  console.log("Wrote", cardPath);

  const comparisonPath = join(docsDir, "nenya-logo-comparison.png");
  if (existsSync(comparisonPath)) {
    await assertPngNotBlank(comparisonPath);
    try {
      copyFileSync(comparisonPath, join(artifactsDir, "nenya-logo-comparison.png"));
    } catch {
      /* optional */
    }
  }

  for (const name of [
    "nenya-01-welcome-empty.png",
    "nenya-02-main-view.png",
    "nenya-03-command-palette.png",
    "nenya-04-inspector-diff.png",
    "nenya-05-issues.png",
    "nenya-06-item-card.png",
    "nenya-logo-comparison.png",
  ]) {
    const p = join(docsDir, name);
    if (existsSync(p)) {
      try {
        copyFileSync(p, join(artifactsDir, name));
      } catch {
        /* optional */
      }
    }
  }

  await app.quit();
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
