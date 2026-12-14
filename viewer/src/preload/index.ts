import { contextBridge, ipcRenderer } from "electron";

export type TraceOpenedPayload = {
  path: string;
  text: string;
  live: boolean;
  findingsText?: string;
  notesText?: string;
};

contextBridge.exposeInMainWorld("observe", {
  onTraceOpened: (cb: (payload: TraceOpenedPayload) => void) => {
    ipcRenderer.on("trace:opened", (_e, payload) => cb(payload));
  },
  onTraceAppend: (cb: (payload: { text: string }) => void) => {
    ipcRenderer.on("trace:append", (_e, payload) => cb(payload));
  },
  readBlob: (tracePath: string, ref: string) => ipcRenderer.invoke("trace:read-blob", tracePath, ref),
  openTraceDialog: (live = false) => ipcRenderer.invoke("trace:open-dialog", live),
  openTracePath: (path: string, live = false) => ipcRenderer.invoke("trace:open-path", path, live),
  openDemoTrace: () => ipcRenderer.invoke("trace:open-demo"),
  getDemoPath: () => ipcRenderer.invoke("trace:demo-path") as Promise<string | null>,
  captureRegion: (rect: Electron.Rectangle, meta: unknown) =>
    ipcRenderer.invoke("capture:region", rect, meta),
  captureItemCard: (png: Uint8Array, meta: unknown) =>
    ipcRenderer.invoke("capture:item-card", png, meta),
});

export {};
