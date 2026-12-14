import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  assignRepeatCounts,
  buildSpans,
  buildTree,
  findParentSpanId,
  findRootAgentId,
  formatElapsed,
  layoutTimeline,
  parseJsonl,
  securityEvents,
  spansActiveAt,
  summarizeRun,
  type ObserveEvent,
  type SpanRecord,
  type TreeNode,
  type TimelineBlock,
} from "./lib/traceModel";
import {
  findingGutterMarkers,
  healthScore,
  loopCollapseFromFindings,
  parseSidecarLines,
  type FindingRecord,
  type ObserverNoteRecord,
} from "./lib/sidecars";
import { flattenTree, filterSpans, stepSpan } from "./lib/spanNav";
import { spanIcon } from "./lib/spanIcons";
import { loadRecent, pushRecent } from "./lib/recentFiles";
import { loadLayout, saveLayout } from "./lib/layoutStore";
import { renderItemCardPng, showItemCardPreview } from "./lib/itemCard";
import { BrandLogo } from "./components/BrandLogo";
import { WelcomeScreen } from "./components/WelcomeScreen";
import { CommandPalette, type CommandItem } from "./components/CommandPalette";
import { ShortcutsOverlay } from "./components/ShortcutsOverlay";
import { InspectorPanel } from "./components/InspectorPanel";

type TabId = "observer" | "issues" | "security";

function statusClass(status: string): string {
  if (status === "ok") return "status-ok";
  if (status === "error") return "status-error";
  if (status === "blocked") return "status-blocked";
  return "status-running";
}

function TreeRow({
  node,
  depth,
  selectedId,
  playheadActive,
  visibleIds,
  onSelect,
  onToggle,
}: {
  node: TreeNode;
  depth: number;
  selectedId: string | null;
  playheadActive: Set<string>;
  visibleIds: Set<string> | null;
  onSelect: (id: string) => void;
  onToggle: (id: string) => void;
}) {
  const sp = node.span;
  if (visibleIds && !visibleIds.has(sp.spanId)) return null;
  const hasChildren = node.children.length > 0;
  return (
    <>
      <div
        className={`tree-item ${selectedId === sp.spanId ? "selected" : ""} ${
          playheadActive.has(sp.spanId) ? "playhead-active" : ""
        }`}
        style={{ paddingLeft: 8 + depth * 12 }}
        data-span-id={sp.spanId}
        onClick={() => onSelect(sp.spanId)}
      >
        {hasChildren ? (
          <button
            className="collapse-btn"
            onClick={(e) => {
              e.stopPropagation();
              onToggle(sp.spanId);
            }}
          >
            {node.collapsed ? "▸" : "▾"}
          </button>
        ) : (
          <span className="collapse-spacer" />
        )}
        <span className="span-kind-icon" title={sp.kind}>
          {spanIcon(sp.kind)}
        </span>
        <span className={`status-dot ${statusClass(sp.status)}`} />
        <span className="tree-label" title={sp.label}>
          {sp.label}
        </span>
        {sp.repeatCount && sp.repeatCount > 1 ? (
          <span className="badge">×{sp.repeatCount}</span>
        ) : null}
      </div>
      {!node.collapsed &&
        node.children.map((c) => (
          <TreeRow
            key={c.span.spanId}
            node={c}
            depth={depth + 1}
            selectedId={selectedId}
            playheadActive={playheadActive}
            visibleIds={visibleIds}
            onSelect={onSelect}
            onToggle={onToggle}
          />
        ))}
    </>
  );
}

export default function App() {
  const [tracePath, setTracePath] = useState<string | null>(null);
  const [events, setEvents] = useState<ObserveEvent[]>([]);
  const [live, setLive] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [tab, setTab] = useState<TabId>("observer");
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});
  const [pxPerMs, setPxPerMs] = useState(0.022);
  const [playheadMs, setPlayheadMs] = useState<number | null>(null);
  const [playing, setPlaying] = useState(false);
  const [playSpeed, setPlaySpeed] = useState(1);
  const [toast, setToast] = useState<string | null>(null);
  const hoverRef = useRef<{ el: HTMLElement; spanId: string | null } | null>(null);
  const [findings, setFindings] = useState<FindingRecord[]>([]);
  const [notes, setNotes] = useState<ObserverNoteRecord[]>([]);
  const timelineRef = useRef<HTMLDivElement>(null);
  const treeRef = useRef<HTMLDivElement>(null);
  const [recent, setRecent] = useState<string[]>(() => loadRecent());
  const [layout, setLayout] = useState(loadLayout);
  const [filterQuery, setFilterQuery] = useState("");
  const [filterMode, setFilterMode] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const [welcomeDrag, setWelcomeDrag] = useState(false);

  const ingest = useCallback((text: string, append = false) => {
    setEvents((prev) => {
      const merged = append ? prev.concat(parseJsonl(text)) : parseJsonl(text);
      const bySeq = new Map<number, ObserveEvent>();
      for (const e of merged) bySeq.set(e.seq, e);
      return [...bySeq.values()].sort((a, b) => a.seq - b.seq);
    });
  }, []);

  const scrollToSpan = useCallback((id: string) => {
    requestAnimationFrame(() => {
      document.querySelector(`[data-timeline-span="${id}"]`)?.scrollIntoView({ block: "center", behavior: "smooth" });
      treeRef.current?.querySelector(`[data-span-id="${id}"]`)?.scrollIntoView({ block: "nearest", behavior: "smooth" });
    });
  }, []);

  const selectSpan = useCallback(
    (id: string) => {
      setSelectedId(id);
      scrollToSpan(id);
    },
    [scrollToSpan]
  );

  useEffect(() => {
    window.observe?.onTraceOpened(({ path, text, live: isLive, findingsText, notesText }) => {
      setTracePath(path);
      setLive(isLive);
      ingest(text);
      setFindings(findingsText ? parseSidecarLines<FindingRecord>(findingsText) : []);
      setNotes(notesText ? parseSidecarLines<ObserverNoteRecord>(notesText) : []);
      setRecent(pushRecent(path));
      setPlayheadMs(null);
      setPlaying(false);
    });
    window.observe?.onTraceAppend(({ text }) => ingest(text, true));
  }, [ingest]);

  const spans = useMemo(() => {
    const m = buildSpans(events);
    assignRepeatCounts(m);
    return m;
  }, [events]);

  useEffect(() => {
    const w = window as unknown as {
      __observeSetTab?: (t: TabId) => void;
      __observeSelectSpan?: (id: string) => void;
      __observeSetPlayheadMs?: (ms: number) => void;
      __observeOpenCommandPalette?: () => void;
      __observeShowWelcome?: () => void;
      __nenyaItemCardPreview?: (spanId: string) => void;
      __nenyaItemCardPngBase64?: (spanId: string) => string | null;
    };
    w.__observeSetTab = setTab;
    w.__observeSelectSpan = selectSpan;
    w.__observeSetPlayheadMs = setPlayheadMs;
    w.__observeOpenCommandPalette = () => setPaletteOpen(true);
    w.__observeShowWelcome = () => {
      setTracePath(null);
      setEvents([]);
    };
    w.__nenyaItemCardPreview = (spanId: string) => {
      const sp = spans.get(spanId);
      if (sp) showItemCardPreview(sp);
    };
    w.__nenyaItemCardPngBase64 = (spanId: string) => {
      const sp = spans.get(spanId);
      if (!sp) return null;
      const png = renderItemCardPng(sp);
      let bin = "";
      for (let i = 0; i < png.length; i++) bin += String.fromCharCode(png[i]);
      return btoa(bin);
    };
  }, [selectSpan, spans]);

  const summary = useMemo(() => summarizeRun(events, spans, live), [events, spans, live]);
  const rootAgentId = useMemo(() => findRootAgentId(spans), [spans]);

  const tree = useMemo(() => {
    const roots = buildTree(spans);
    const apply = (n: TreeNode): TreeNode => ({
      ...n,
      collapsed: collapsed[n.span.spanId] ?? false,
      children: n.children.map(apply),
    });
    return roots.map(apply);
  }, [spans, collapsed]);

  const flatSpans = useMemo(() => flattenTree(tree), [tree]);
  const visibleIds = useMemo(() => {
    if (!filterMode || !filterQuery.trim()) return null;
    const match = filterSpans(flatSpans, filterQuery);
    const withAncestors = new Set(match);
    for (const id of match) {
      let p = findParentSpanId(id, spans);
      while (p) {
        withAncestors.add(p);
        p = findParentSpanId(p, spans);
      }
    }
    return withAncestors;
  }, [flatSpans, filterMode, filterQuery, spans]);

  const originMs = summary.startMs;
  const endMs = summary.endMs;
  const playhead = playheadMs ?? endMs;

  useEffect(() => {
    const dur = Math.max(endMs - originMs, 1);
    setPxPerMs(Math.min(0.12, Math.max(0.028, 680 / dur)));
  }, [originMs, endMs, tracePath]);

  const blocks = useMemo(
    () =>
      layoutTimeline(spans, rootAgentId, {
        pxPerMs,
        minHeightPx: 16,
        originMs,
      }),
    [spans, rootAgentId, pxPerMs, originMs]
  );

  const totalHeight = Math.max(400, (endMs - originMs) * pxPerMs + 40);
  const playheadTop = (playhead - originMs) * pxPerMs;
  const minimapHeight = 72;

  const playheadActive = useMemo(() => spansActiveAt(spans, playhead), [spans, playhead]);
  const selected = selectedId ? spans.get(selectedId) : null;

  const secEvents = useMemo(() => securityEvents(spans), [spans]);
  const health = useMemo(() => healthScore(findings), [findings]);
  const spanTimes = useMemo(() => {
    const m = new Map<string, { startMs: number; endMs: number; label: string }>();
    for (const s of spans.values()) {
      m.set(s.spanId, { startMs: s.startMs, endMs: s.endMs, label: s.label });
    }
    return m;
  }, [spans]);
  const loopBox = useMemo(
    () => loopCollapseFromFindings(findings, spanTimes, originMs, pxPerMs),
    [findings, spanTimes, originMs, pxPerMs]
  );
  const gutter = useMemo(
    () => findingGutterMarkers(findings, spanTimes, originMs, pxPerMs),
    [findings, spanTimes, originMs, pxPerMs]
  );

  useEffect(() => {
    if (!selectedId && spans.size) {
      const runSpan = [...spans.values()].find((s) => s.kind === "run");
      if (runSpan) setSelectedId(runSpan.spanId);
    }
  }, [spans, selectedId]);

  useEffect(() => {
    if (!playing || !tracePath) return;
    const tick = window.setInterval(() => {
      setPlayheadMs((p) => {
        const cur = p ?? originMs;
        const next = cur + 250 * playSpeed;
        if (next >= endMs) {
          setPlaying(false);
          return endMs;
        }
        return next;
      });
    }, 250);
    return () => clearInterval(tick);
  }, [playing, playSpeed, endMs, originMs, tracePath]);

  const onWheel = (e: React.WheelEvent) => {
    if (!e.ctrlKey && !e.metaKey) return;
    e.preventDefault();
    setPxPerMs((p) => Math.min(0.5, Math.max(0.02, p * (e.deltaY > 0 ? 0.9 : 1.1))));
  };

  const onMouseMove = (e: React.MouseEvent) => {
    const t = (e.target as HTMLElement).closest("[data-span-id]") as HTMLElement | null;
    hoverRef.current = t ? { el: t, spanId: t.dataset.spanId ?? null } : null;
  };

  useEffect(() => {
    const onKey = async (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement).tagName;
      const typing = tag === "INPUT" || tag === "TEXTAREA";

      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPaletteOpen(true);
        return;
      }
      if (e.key === "?" && !typing) {
        e.preventDefault();
        setShortcutsOpen(true);
        return;
      }
      if (e.key === "/" && !typing && tracePath) {
        e.preventDefault();
        setFilterMode(true);
        return;
      }
      if (filterMode && e.key === "Escape") {
        setFilterMode(false);
        setFilterQuery("");
        return;
      }
      if (filterMode && e.key.length === 1 && !e.metaKey && !e.ctrlKey) {
        setFilterQuery((q) => q + e.key);
        return;
      }
      if (filterMode && e.key === "Backspace") {
        setFilterQuery((q) => q.slice(0, -1));
        return;
      }
      if (!typing && tracePath && (e.key === "j" || e.key === "k")) {
        e.preventDefault();
        const next = stepSpan(flatSpans, selectedId, e.key === "j" ? 1 : -1);
        if (next) selectSpan(next);
        return;
      }
      if (e.code === "Space" && !typing && tracePath) {
        e.preventDefault();
        setPlaying((p) => !p);
        return;
      }
      if (e.key.toLowerCase() !== "s" || e.altKey || e.ctrlKey || e.metaKey) return;
      const hover = hoverRef.current;
      if (!hover?.spanId) return;
      e.preventDefault();
      let spanId = hover.spanId;
      if (e.shiftKey) {
        const parent = findParentSpanId(spanId, spans);
        if (parent) spanId = parent;
      }
      const span = spans.get(spanId);
      if (!span) return;
      const png = renderItemCardPng(span);
      const meta = { spanId, kind: span.kind, label: span.label, tracePath, capturedAt: new Date().toISOString() };
      const res = await window.observe.captureItemCard(png, meta);
      if (res.ok) setToast(`Item card saved → ${res.pngPath}`);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [spans, tracePath, flatSpans, selectedId, selectSpan, filterMode]);

  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(null), 4500);
    return () => clearTimeout(t);
  }, [toast]);

  const displaySpan = selected;

  const [blobText, setBlobText] = useState<string | null>(null);
  useEffect(() => {
    let cancelled = false;
    setBlobText(null);
    if (!displaySpan || !tracePath) return;
    const out = displaySpan.attrs["tool.output"];
    if (typeof out === "object" && out && "blob" in out) {
      window.observe
        .readBlob(tracePath, (out as { blob: string }).blob)
        .then((t) => {
          if (!cancelled) setBlobText(t);
        })
        .catch(() => {});
    }
    return () => {
      cancelled = true;
    };
  }, [displaySpan, tracePath]);

  const laneBlocks = (lane: TimelineBlock["lane"]) => blocks.filter((b) => b.lane === lane);

  const openPath = async (path: string) => {
    await window.observe.openTracePath(path, false);
  };

  const commands: CommandItem[] = useMemo(
    () => [
      { id: "open", label: "Open trace…", hint: "⌘O", run: () => window.observe.openTraceDialog(false) },
      { id: "demo", label: "Open demo trace", run: () => window.observe.openDemoTrace() },
      { id: "tail", label: "Live tail…", hint: "⌘⇧O", run: () => window.observe.openTraceDialog(true) },
      { id: "issues", label: "Show Issues tab", run: () => setTab("issues") },
      { id: "observer", label: "Show Observer tab", run: () => setTab("observer") },
      { id: "shortcuts", label: "Keyboard shortcuts", hint: "?", run: () => setShortcutsOpen(true) },
    ],
    []
  );

  const startResize = (which: "tree" | "right", e: React.PointerEvent) => {
    e.preventDefault();
    const startX = e.clientX;
    const start = which === "tree" ? layout.treeWidth : layout.rightWidth;
    const move = (ev: PointerEvent) => {
      const dx = ev.clientX - startX;
    const next =
        which === "tree"
          ? { ...layout, treeWidth: Math.min(480, Math.max(200, start + dx)) }
          : { ...layout, rightWidth: Math.min(560, Math.max(280, start - dx)) };
      setLayout(next);
      saveLayout(next);
    };
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  };

  const dur = Math.max(endMs - originMs, 1);

  return (
    <div className="app" onMouseMove={onMouseMove}>
      <header className="topbar">
        <div className="brand">
          <BrandLogo size={28} />
          <span className="brand-name">Nenya</span>
          {tracePath ? <span className="run-title">{summary.runName}</span> : null}
        </div>
        {live ? <span className="live-pill">● LIVE</span> : null}
        {filterMode ? (
          <span className="filter-bar">
            Filter <code>/</code>{" "}
            <input
              className="filter-input"
              value={filterQuery}
              onChange={(e) => setFilterQuery(e.target.value)}
              placeholder="kind or label…"
              autoFocus
            />
            <button type="button" className="link-btn" onClick={() => { setFilterMode(false); setFilterQuery(""); }}>
              Esc
            </button>
          </span>
        ) : null}
        {tracePath ? (
          <span className="metrics">
            <span>{formatElapsed(originMs, playhead)}</span>
            <span>
              tokens {(summary.inputTokens + summary.outputTokens).toLocaleString()} ({summary.inputTokens}/
              {summary.outputTokens})
            </span>
            <span>${summary.costUsd.toFixed(2)}</span>
            <span className="health-pill">health {health}</span>
            <span className={`status-dot ${statusClass(summary.status)}`} title={summary.status} />
          </span>
        ) : null}
      </header>

      {!tracePath ? (
        <WelcomeScreen
          recent={recent}
          onOpenTrace={() => window.observe.openTraceDialog(false)}
          onOpenDemo={() => window.observe.openDemoTrace()}
          onOpenPath={openPath}
          dragOver={welcomeDrag}
          onDragOver={setWelcomeDrag}
          onDropPaths={(paths) => {
            const jsonl = paths.find((p) => p.endsWith(".jsonl"));
            if (jsonl) void openPath(jsonl);
          }}
        />
      ) : (
        <div
          className="main-grid"
          style={{ gridTemplateColumns: `${layout.treeWidth}px 6px 1fr 6px ${layout.rightWidth}px` }}
        >
          <aside className="panel tree-panel" ref={treeRef}>
            <div className="panel-head">Process tree</div>
            {tree.map((n) => (
              <TreeRow
                key={n.span.spanId}
                node={n}
                depth={0}
                selectedId={selectedId}
                playheadActive={playheadActive}
                visibleIds={visibleIds}
                onSelect={selectSpan}
                onToggle={(id) => setCollapsed((c) => ({ ...c, [id]: !c[id] }))}
              />
            ))}
          </aside>
          <div className="resize-handle" onPointerDown={(e) => startResize("tree", e)} />
          <section className="panel timeline-wrap">
            <div className="timeline-toolbar">
              <div className="playback">
                <button type="button" className="icon-btn" onClick={() => setPlaying(!playing)} title="Space">
                  {playing ? "⏸" : "▶"}
                </button>
                <select
                  className="speed-select"
                  value={playSpeed}
                  onChange={(e) => setPlaySpeed(Number(e.target.value))}
                  title="Playback speed"
                >
                  <option value={0.5}>0.5×</option>
                  <option value={1}>1×</option>
                  <option value={2}>2×</option>
                  <option value={4}>4×</option>
                </select>
              </div>
              <span className="toolbar-muted">Ctrl+wheel zoom · drag playhead</span>
              <span>{formatElapsed(originMs, endMs)} total</span>
            </div>
            <div className="minimap" style={{ height: minimapHeight }}>
              {blocks.map((b) => (
                <div
                  key={`mm-${b.spanId}`}
                  className={`minimap-block ${statusClass(b.status)} ${selectedId === b.spanId ? "selected" : ""}`}
                  style={{
                    left: `${((b.startMs - originMs) / dur) * 100}%`,
                    width: `${Math.max(0.4, ((b.endMs - b.startMs) / dur) * 100)}%`,
                    top: b.lane === "agent" ? 4 : b.lane === "llm" ? 20 : b.lane === "tools" ? 36 : 52,
                  }}
                  onClick={() => selectSpan(b.spanId)}
                  title={b.label}
                />
              ))}
              <div className="minimap-playhead" style={{ left: `${((playhead - originMs) / dur) * 100}%` }} />
            </div>
            <div className="timeline-scroll" ref={timelineRef} onWheel={onWheel}>
              <div
                style={{
                  height: totalHeight,
                  position: "relative",
                  minWidth: 540,
                  display: "grid",
                  gridTemplateColumns: "28px 1fr",
                }}
              >
                <div className="issues-gutter" style={{ position: "relative", height: totalHeight }}>
                  {gutter.map((g) => (
                    <div
                      key={g.findingSeq}
                      className={`gutter-marker sev-${g.severity}`}
                      style={{ top: g.topPx, left: 4 + g.lane * 5 }}
                      title={`Finding #${g.findingSeq}`}
                    />
                  ))}
                </div>
                <div style={{ position: "relative", height: totalHeight }}>
                  <div
                    style={{
                      display: "grid",
                      gridTemplateColumns: "repeat(4, 1fr)",
                      gap: 4,
                      position: "absolute",
                      inset: 0,
                    }}
                  >
                    {(["agent", "llm", "tools", "sub"] as const).map((lane) => (
                      <div key={lane} style={{ position: "relative", minHeight: totalHeight }}>
                        <div className="lane-header">{lane}</div>
                        <div className={`lane-col lane-${lane}`} style={{ minHeight: totalHeight - 24 }}>
                          {laneBlocks(lane).map((b) => {
                            const kind = spans.get(b.spanId)?.kind ?? "tool_call";
                            return (
                            <div
                              key={b.spanId}
                              className={`span-block span-label ${statusClass(b.status)} ${
                                selectedId === b.spanId ? "selected" : ""
                              } ${playheadActive.has(b.spanId) ? "playhead-active" : ""}`}
                              style={{ top: b.topPx + 24, height: b.heightPx }}
                              data-span-id={b.spanId}
                              data-timeline-span={b.spanId}
                              onClick={() => selectSpan(b.spanId)}
                              title={b.label}
                            >
                              <span className="block-icon">{spanIcon(kind)}</span>
                              <span className="block-text">{b.label}</span>
                            </div>
                            );
                          })}
                        </div>
                      </div>
                    ))}
                  </div>
                  {loopBox ? (
                    <div className="loop-collapse" style={{ top: loopBox.topPx + 24, height: loopBox.heightPx }}>
                      <span className="loop-badge">{loopBox.label}</span>
                    </div>
                  ) : null}
                  <div
                    className="playhead-handle"
                    style={{ top: playheadTop }}
                    onPointerDown={(e) => {
                      const startY = e.clientY;
                      const startPlay = playhead;
                      const move = (ev: PointerEvent) => {
                        const dy = ev.clientY - startY;
                        setPlayheadMs(Math.min(endMs, Math.max(originMs, startPlay + dy / pxPerMs)));
                      };
                      const up = () => {
                        window.removeEventListener("pointermove", move);
                        window.removeEventListener("pointerup", up);
                      };
                      window.addEventListener("pointermove", move);
                      window.addEventListener("pointerup", up);
                    }}
                  />
                  <div className="playhead" style={{ top: playheadTop }} />
                </div>
              </div>
            </div>
          </section>
          <div className="resize-handle" onPointerDown={(e) => startResize("right", e)} />
          <aside className="panel right-panel">
            <div className="inspector">
              <h3>Inspector</h3>
              <InspectorPanel span={displaySpan} blobText={blobText} tracePath={tracePath} />
            </div>
            <div className="tabs">
              {(
                [
                  ["observer", "Observer"],
                  ["issues", "Issues"],
                  ["security", "Security"],
                ] as const
              ).map(([id, label]) => (
                <button key={id} className={`tab ${tab === id ? "active" : ""}`} onClick={() => setTab(id)}>
                  {label}
                </button>
              ))}
            </div>
            {tab === "security" ? (
              <div className="tab-panel">
                {secEvents.length === 0 ? (
                  <p>No blocked network or policy events.</p>
                ) : (
                  secEvents.map((s) => (
                    <div key={s.spanId} className="issue-card security-card">
                      <div className="issue-head">
                        <span className={`sev-label ${s.status === "blocked" ? "high" : "medium"}`}>{s.status}</span>
                        <strong>{s.label}</strong>
                      </div>
                      <button type="button" className="jump-btn" onClick={() => selectSpan(s.spanId)}>
                        Jump to span
                      </button>
                    </div>
                  ))
                )}
              </div>
            ) : tab === "observer" ? (
              <div className="tab-panel observer-feed">
                {notes.length === 0 ? (
                  <p>No observer notes (run `observe narrate` on this trace).</p>
                ) : (
                  notes.map((n) => (
                    <div key={n.seq} className={`issue-card observer-card sev-${n.severity}`}>
                      <div className="note-ts">{n.ts?.slice(11, 19) ?? "—"}</div>
                      <div className="note-text">{n.text}</div>
                      <button
                        type="button"
                        className="jump-btn"
                        onClick={() => n.span_ids[0] && selectSpan(n.span_ids[0])}
                      >
                        Jump to citation
                      </button>
                    </div>
                  ))
                )}
              </div>
            ) : (
              <div className="tab-panel issues-list">
                {findings.length === 0 ? (
                  <p>No findings (run `observe lint` on this trace).</p>
                ) : (
                  findings.map((f) => (
                    <div key={f.seq} className={`issue-card sev-${f.severity}`}>
                      <div className="issue-head">
                        <span className={`sev-label ${f.severity}`}>{f.severity}</span>
                        <strong>{f.title}</strong>
                      </div>
                      <div className="fix-text">{f.suggested_fix}</div>
                      <button
                        type="button"
                        className="jump-btn"
                        onClick={() => f.span_ids[0] && selectSpan(f.span_ids[0])}
                      >
                        Jump to span
                      </button>
                    </div>
                  ))
                )}
              </div>
            )}
          </aside>
        </div>
      )}

      <footer className="bottom-bar">
        <span className="path-truncate" title={tracePath ?? undefined}>
          {tracePath ?? "No trace loaded"}
        </span>
        {selected ? <span className="mono-inline">selected {selected.spanId.slice(0, 16)}…</span> : null}
        <span className="bottom-hint">S item card · ⌘K commands</span>
      </footer>

      <CommandPalette open={paletteOpen} onClose={() => setPaletteOpen(false)} items={commands} />
      <ShortcutsOverlay open={shortcutsOpen} onClose={() => setShortcutsOpen(false)} />
      {toast ? <div className="toast">{toast}</div> : null}
    </div>
  );
}
