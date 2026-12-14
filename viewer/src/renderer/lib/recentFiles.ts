const KEY = "nenya.recent";

export function loadRecent(): string[] {
  try {
    const raw = localStorage.getItem(KEY);
    return raw ? (JSON.parse(raw) as string[]) : [];
  } catch {
    return [];
  }
}

export function pushRecent(path: string, max = 8): string[] {
  const list = loadRecent().filter((p) => p !== path);
  list.unshift(path);
  const trimmed = list.slice(0, max);
  localStorage.setItem(KEY, JSON.stringify(trimmed));
  return trimmed;
}
