declare module "*.png" {
  const src: string;
  export default src;
}

export interface TraceOpenedPayload {
  path: string;
  text: string;
  live: boolean;
  findingsText?: string;
  notesText?: string;
}

export interface ObserveAPI {
  onTraceOpened: (cb: (payload: TraceOpenedPayload) => void) => void;
  onTraceAppend: (cb: (payload: { text: string }) => void) => void;
  readBlob: (tracePath: string, ref: string) => Promise<string>;
  openTraceDialog: (live?: boolean) => Promise<void>;
  openTracePath: (path: string, live?: boolean) => Promise<{ ok: boolean }>;
  openDemoTrace: () => Promise<{ ok: boolean; path?: string }>;
  getDemoPath: () => Promise<string | null>;
  captureRegion: (
    rect: { x: number; y: number; width: number; height: number },
    meta: unknown
  ) => Promise<{ ok: boolean; pngPath?: string; jsonPath?: string }>;
  captureItemCard: (
    png: Uint8Array,
    meta: unknown
  ) => Promise<{ ok: boolean; pngPath?: string; jsonPath?: string }>;
}

declare global {
  interface Window {
    observe: ObserveAPI;
  }
}

export {};
