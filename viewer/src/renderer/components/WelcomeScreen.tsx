import { BrandLogo } from "./BrandLogo";

type Props = {
  recent: string[];
  onOpenTrace: () => void;
  onOpenDemo: () => void;
  onOpenPath: (path: string) => void;
  dragOver: boolean;
  onDragOver: (v: boolean) => void;
  onDropPaths: (paths: string[]) => void;
};

export function WelcomeScreen({
  recent,
  onOpenTrace,
  onOpenDemo,
  onOpenPath,
  dragOver,
  onDragOver,
  onDropPaths,
}: Props) {
  return (
    <div
      className={`welcome ${dragOver ? "welcome-drag" : ""}`}
      onDragOver={(e) => {
        e.preventDefault();
        onDragOver(true);
      }}
      onDragLeave={() => onDragOver(false)}
      onDrop={(e) => {
        e.preventDefault();
        onDragOver(false);
        const paths = [...e.dataTransfer.files].map((f) => (f as File & { path?: string }).path).filter(Boolean) as string[];
        if (paths.length) onDropPaths(paths);
      }}
    >
      <div className="welcome-card">
        <BrandLogo size={64} className="welcome-logo" />
        <h1>Nenya</h1>
        <p className="welcome-tagline">Trace viewer for agent runs — timeline, issues, and observer notes.</p>
        <div className="welcome-actions">
          <button type="button" className="btn-primary" onClick={onOpenTrace}>
            Open trace…
          </button>
          <button type="button" className="btn-secondary" onClick={onOpenDemo}>
            Open demo
          </button>
        </div>
        <p className="welcome-drop">Drop a <code>.jsonl</code> file here</p>
        {recent.length > 0 ? (
          <div className="welcome-recent">
            <div className="welcome-recent-label">Recent</div>
            <ul>
              {recent.map((p) => (
                <li key={p}>
                  <button type="button" className="recent-link" onClick={() => onOpenPath(p)} title={p}>
                    {p.split(/[/\\]/).pop()}
                  </button>
                  <span className="recent-path">{p}</span>
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        <p className="welcome-hint">
          <kbd>⌘</kbd>/<kbd>Ctrl</kbd>+<kbd>K</kbd> command palette · <kbd>?</kbd> shortcuts
        </p>
      </div>
    </div>
  );
}
