import { useEffect, useMemo, useRef, useState } from "react";

export type CommandItem = {
  id: string;
  label: string;
  hint?: string;
  run: () => void;
};

export function CommandPalette({
  open,
  onClose,
  items,
}: {
  open: boolean;
  onClose: () => void;
  items: CommandItem[];
}) {
  const [q, setQ] = useState("");
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (open) {
      setQ("");
      setTimeout(() => inputRef.current?.focus(), 0);
    }
  }, [open]);

  const filtered = useMemo(() => {
    const s = q.trim().toLowerCase();
    if (!s) return items;
    return items.filter((i) => `${i.label} ${i.hint ?? ""}`.toLowerCase().includes(s));
  }, [items, q]);

  const [idx, setIdx] = useState(0);
  useEffect(() => setIdx(0), [q, open]);

  if (!open) return null;

  const run = (item: CommandItem) => {
    onClose();
    item.run();
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="command-palette" onClick={(e) => e.stopPropagation()} role="dialog" aria-label="Command palette">
        <input
          ref={inputRef}
          className="command-input"
          placeholder="Search commands…"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Escape") onClose();
            if (e.key === "ArrowDown") {
              e.preventDefault();
              setIdx((i) => Math.min(filtered.length - 1, i + 1));
            }
            if (e.key === "ArrowUp") {
              e.preventDefault();
              setIdx((i) => Math.max(0, i - 1));
            }
            if (e.key === "Enter" && filtered[idx]) run(filtered[idx]);
          }}
        />
        <ul className="command-list">
          {filtered.map((item, i) => (
            <li key={item.id}>
              <button
                type="button"
                className={`command-row ${i === idx ? "active" : ""}`}
                onMouseEnter={() => setIdx(i)}
                onClick={() => run(item)}
              >
                <span>{item.label}</span>
                {item.hint ? <span className="command-hint">{item.hint}</span> : null}
              </button>
            </li>
          ))}
          {filtered.length === 0 ? <li className="command-empty">No matches</li> : null}
        </ul>
      </div>
    </div>
  );
}
