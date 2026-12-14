import { ipcMain, app, BrowserWindow, Menu, dialog, shell, nativeImage } from "electron";
import { join } from "path";
import { readFile, writeFile, mkdir } from "fs/promises";
import { createReadStream, watch, statSync, existsSync } from "fs";

let mainWindow: BrowserWindow | null = null;

const iconPath = join(__dirname, "../../resources/nenya/icon.png");

function send(channel: string, payload: unknown) {
  mainWindow?.webContents.send(channel, payload);
}

function resolveDemoTracePath(): string | null {
  const env = process.env.OBSERVE_DEMO_TRACE;
  if (env && existsSync(env)) return env;
  const candidates = [
    join(app.getAppPath(), "../examples/traces/scripted-demo.jsonl"),
    join(process.cwd(), "../examples/traces/scripted-demo.jsonl"),
    join(__dirname, "../../../examples/traces/scripted-demo.jsonl"),
  ];
  for (const p of candidates) {
    if (existsSync(p)) return p;
  }
  return null;
}

async function readBlob(tracePath: string, ref: string): Promise<string> {
  const digest = ref.replace(/^sha256:/, "");
  const base = join(tracePath, "..", "blobs", digest);
  const buf = await readFile(base);
  return buf.toString("utf8");
}

const tailState = {
  path: "",
  watcher: null as ReturnType<typeof watch> | null,
  offset: 0,
};

function stopTail() {
  if (tailState.watcher) {
    tailState.watcher.close();
    tailState.watcher = null;
  }
  tailState.path = "";
  tailState.offset = 0;
}

async function readFromOffset(path: string, offset: number): Promise<{ text: string; newOffset: number }> {
  const st = statSync(path);
  if (st.size <= offset) return { text: "", newOffset: offset };
  const stream = createReadStream(path, { start: offset, end: st.size - 1 });
  const chunks: Buffer[] = [];
  for await (const chunk of stream) chunks.push(chunk as Buffer);
  return { text: Buffer.concat(chunks).toString("utf8"), newOffset: st.size };
}

async function readSidecars(tracePath: string) {
  const findingsPath = `${tracePath}.findings.jsonl`;
  const notesPath = `${tracePath}.notes.jsonl`;
  let findingsText = "";
  let notesText = "";
  if (existsSync(findingsPath)) findingsText = await readFile(findingsPath, "utf8");
  if (existsSync(notesPath)) notesText = await readFile(notesPath, "utf8");
  return { findingsText, notesText };
}

async function openTraceFile(path: string, live: boolean) {
  const text = await readFile(path, "utf8");
  const side = await readSidecars(path);
  send("trace:opened", { path, text, live, ...side });
}

async function startTail(path: string) {
  stopTail();
  tailState.path = path;
  tailState.offset = statSync(path).size;
  await openTraceFile(path, true);

  tailState.watcher = watch(path, async () => {
    try {
      const { text, newOffset } = await readFromOffset(path, tailState.offset);
      if (text) {
        tailState.offset = newOffset;
        send("trace:append", { text });
      }
    } catch {
      /* ignore race on truncate */
    }
  });
}

async function pickTraceFile(live: boolean) {
  const res = await dialog.showOpenDialog(mainWindow!, {
    filters: [{ name: "JSONL", extensions: ["jsonl"] }],
    properties: ["openFile"],
  });
  if (res.canceled || !res.filePaths[0]) return;
  if (live) await startTail(res.filePaths[0]);
  else {
    stopTail();
    await openTraceFile(res.filePaths[0], false);
  }
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1400,
    height: 900,
    minWidth: 960,
    minHeight: 600,
    title: "Nenya",
    backgroundColor: "#09090b",
    icon: existsSync(iconPath) ? iconPath : undefined,
    webPreferences: {
      preload: join(__dirname, "../preload/index.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });

  if (process.env.ELECTRON_RENDERER_URL) {
    mainWindow.loadURL(process.env.ELECTRON_RENDERER_URL);
  } else {
    mainWindow.loadFile(join(__dirname, "../renderer/index.html"));
  }

  const menu = Menu.buildFromTemplate([
    {
      label: "File",
      submenu: [
        {
          label: "Open trace…",
          accelerator: "CmdOrCtrl+O",
          click: () => pickTraceFile(false),
        },
        {
          label: "Open demo trace",
          click: async () => {
            const demo = resolveDemoTracePath();
            if (!demo) {
              dialog.showErrorBox("Nenya", "Demo trace not found. Set OBSERVE_DEMO_TRACE or run from repo root.");
              return;
            }
            stopTail();
            await openTraceFile(demo, false);
          },
        },
        {
          label: "Live tail…",
          accelerator: "CmdOrCtrl+Shift+O",
          click: () => pickTraceFile(true),
        },
        { type: "separator" },
        { role: "quit" },
      ],
    },
    { role: "editMenu" },
    { role: "viewMenu" },
  ]);
  Menu.setApplicationMenu(menu);
}

app.whenReady().then(() => {
  if (process.platform === "darwin" && existsSync(iconPath)) {
    app.dock?.setIcon?.(nativeImage.createFromPath(iconPath));
  }

  createWindow();
  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });

  ipcMain.handle("trace:read-blob", async (_e, tracePath: string, ref: string) => {
    return readBlob(tracePath, ref);
  });

  ipcMain.handle("trace:open-dialog", async (_e, live: boolean) => {
    await pickTraceFile(live);
  });

  ipcMain.handle("trace:open-path", async (_e, path: string, live: boolean) => {
    if (!existsSync(path)) return { ok: false };
    if (live) await startTail(path);
    else {
      stopTail();
      await openTraceFile(path, false);
    }
    return { ok: true };
  });

  ipcMain.handle("trace:open-demo", async () => {
    const demo = resolveDemoTracePath();
    if (!demo) return { ok: false };
    stopTail();
    await openTraceFile(demo, false);
    return { ok: true, path: demo };
  });

  ipcMain.handle("trace:demo-path", () => resolveDemoTracePath());

  ipcMain.handle("capture:region", async (_e, rect: Electron.Rectangle, meta: unknown) => {
    if (!mainWindow) return { ok: false };
    const image = await mainWindow.webContents.capturePage(rect);
    const png = image.toPNG();
    const dir = join(app.getPath("pictures"), "nenya-captures");
    await mkdir(dir, { recursive: true });
    const stamp = Date.now();
    const pngPath = join(dir, `capture-${stamp}.png`);
    const jsonPath = join(dir, `capture-${stamp}.json`);
    await writeFile(pngPath, png);
    await writeFile(jsonPath, JSON.stringify(meta, null, 2));
    shell.showItemInFolder(pngPath);
    return { ok: true, pngPath, jsonPath };
  });

  ipcMain.handle("capture:item-card", async (_e, png: Uint8Array, meta: unknown) => {
    const dir = join(app.getPath("pictures"), "nenya-captures");
    await mkdir(dir, { recursive: true });
    const stamp = Date.now();
    const pngPath = join(dir, `item-${stamp}.png`);
    const jsonPath = join(dir, `item-${stamp}.json`);
    await writeFile(pngPath, Buffer.from(png));
    await writeFile(jsonPath, JSON.stringify(meta, null, 2));
    return { ok: true, pngPath, jsonPath };
  });

  const demoPath = process.env.OBSERVE_DEMO_TRACE;
  if (demoPath && existsSync(demoPath)) {
    openTraceFile(demoPath, false);
  }
});

app.on("window-all-closed", () => {
  stopTail();
  if (process.platform !== "darwin") app.quit();
});
