export function ShortcutsOverlay({ open, onClose }: { open: boolean; onClose: () => void }) {
  if (!open) return null;
  const rows: [string, string][] = [
    ["⌘/Ctrl K", "Command palette"],
    ["⌘/Ctrl O", "Open trace"],
    ["⌘/Ctrl Shift O", "Live tail"],
    ["J / K", "Previous / next span"],
    ["/", "Filter spans in tree"],
    ["?", "This overlay"],
    ["S", "Save item card (hover span)"],
    ["Shift S", "Item card for parent span"],
    ["Ctrl + wheel", "Timeline zoom"],
    ["Space", "Play / pause timeline"],
  ];
  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="shortcuts-panel" onClick={(e) => e.stopPropagation()} role="dialog">
        <h2>Keyboard shortcuts</h2>
        <table>
          <tbody>
            {rows.map(([k, v]) => (
              <tr key={k}>
                <td>
                  <kbd>{k}</kbd>
                </td>
                <td>{v}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <button type="button" className="btn-secondary" onClick={onClose}>
          Close
        </button>
      </div>
    </div>
  );
}
