const KEY = "nenya.layout";

export type LayoutState = {
  treeWidth: number;
  rightWidth: number;
};

const DEFAULT: LayoutState = { treeWidth: 280, rightWidth: 380 };

export function loadLayout(): LayoutState {
  try {
    const raw = localStorage.getItem(KEY);
    if (!raw) return DEFAULT;
    const parsed = JSON.parse(raw) as LayoutState;
    return {
      treeWidth: clamp(parsed.treeWidth ?? DEFAULT.treeWidth, 200, 480),
      rightWidth: clamp(parsed.rightWidth ?? DEFAULT.rightWidth, 280, 560),
    };
  } catch {
    return DEFAULT;
  }
}

export function saveLayout(state: LayoutState) {
  localStorage.setItem(KEY, JSON.stringify(state));
}

function clamp(n: number, min: number, max: number) {
  return Math.min(max, Math.max(min, n));
}
