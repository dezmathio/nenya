/**
 * Capture viewer screenshots for docs + artifacts.
 * OBSERVE_DEMO_TRACE=... OBSERVE_SCREENSHOT_TAB=issues|observer xvfb-run -a node scripts/screenshot.mjs
 */
import { app, BrowserWindow } from "electron";
import { join, dirname, resolve } from "path";
import { fileURLToPath } from "url";
import { mkdirSync, existsSync, readFileSync, copyFileSync } from "fs";

const __dirname = dirname(fileURLToPath(import.meta.url));
const root = resolve(__dirname, "..");
const docsDir = resolve(root, "../docs/screenshots");
const artifactsDir = "/opt/cursor/artifacts";

const demoTrace =
  process.env.OBSERVE_DEMO_TRACE ||
  resolve(root, "../examples/traces/scripted-demo.jsonl");

const tab = process.env.OBSERVE_SCREENSHOT_TAB || "issues";
const outName =
  tab === "observer" ? "viewer-demo-observer.png" : "viewer-demo-issues.png";

async function main() {
  mkdirSync(docsDir, { recursive: true });
  mkdirSync(artifactsDir, { recursive: true });
  if (!existsSync(demoTrace)) {
    console.error("Demo trace not found:", demoTrace);
    process.exit(1);
  }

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
    webPreferences: {
      preload: join(root, "out/preload/index.js"),
      contextIsolation: true,
    },
  });

  await win.loadFile(join(root, "out/renderer/index.html"));
  win.webContents.send("trace:opened", {
    path: demoTrace,
    text: traceText,
    live: false,
    findingsText,
    notesText,
  });
  await new Promise((r) => setTimeout(r, 600));
  await win.webContents.executeJavaScript(
    `window.__observeSetTab && window.__observeSetTab(${JSON.stringify(tab === "observer" ? "observer" : "issues")})`
  );
  await new Promise((r) => setTimeout(r, 400));

  const pngPath = join(docsDir, outName);
  const image = await win.webContents.capturePage();
  const png = image.toPNG();
  await import("fs/promises").then((fs) => fs.writeFile(pngPath, png));
  copyFileSync(pngPath, join(artifactsDir, outName));
  console.log("Wrote", pngPath);
  await app.quit();
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
