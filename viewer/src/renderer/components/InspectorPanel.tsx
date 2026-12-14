import { useState } from "react";
import type { SpanRecord } from "../lib/traceModel";
import { formatAttrsJson } from "../lib/formatAttrs";

function copyText(text: string) {
  void navigator.clipboard.writeText(text);
}

function JsonBlock({ label, data }: { label: string; data: unknown }) {
  const [open, setOpen] = useState(true);
  const text =
    typeof data === "object" && data !== null && !Array.isArray(data)
      ? formatAttrsJson(data as Record<string, unknown>)
      : JSON.stringify(data, null, 2);
  return (
    <div className="json-block">
      <div className="json-block-head">
        <button type="button" className="json-toggle" onClick={() => setOpen(!open)}>
          {open ? "▾" : "▸"} {label}
        </button>
        <button type="button" className="copy-btn" onClick={() => copyText(text)}>
          Copy
        </button>
      </div>
      {open ? <pre className="mono json-pre">{text}</pre> : null}
    </div>
  );
}

function FsChangeDiff({ span }: { span: SpanRecord }) {
  const a = span.attrs;
  const path = String(a.path ?? a["fs.path"] ?? "—");
  const before = a.before ?? a["fs.before"];
  const after = a.after ?? a["fs.after"];
  if (before == null && after == null) {
    return (
      <div className="diff-view">
        <div className="diff-path">{path}</div>
        <pre className="mono">{JSON.stringify(a, null, 2)}</pre>
      </div>
    );
  }
  return (
    <div className="diff-view">
      <div className="diff-path">{path}</div>
      <div className="diff-columns">
        <div className="diff-col diff-removed">
          <div className="diff-label">Before</div>
          <pre>{String(before ?? "")}</pre>
        </div>
        <div className="diff-col diff-added">
          <div className="diff-label">After</div>
          <pre>{String(after ?? "")}</pre>
        </div>
      </div>
    </div>
  );
}

function ShellOutput({ text, exitCode }: { text: string; exitCode?: number }) {
  const lines = text.split("\n");
  return (
    <div className="shell-output">
      {exitCode != null ? (
        <div className={`shell-exit ${exitCode === 0 ? "ok" : "fail"}`}>exit {exitCode}</div>
      ) : null}
      <pre className="mono">
        {lines.map((line, i) => (
          <span
            key={i}
            className={
              /FAILED|ERROR|Error|Traceback|AssertionError/i.test(line)
                ? "shell-line-err"
                : /PASSED|passed|OK/i.test(line)
                  ? "shell-line-ok"
                  : undefined
            }
          >
            {line}
            {"\n"}
          </span>
        ))}
      </pre>
    </div>
  );
}

export function InspectorPanel({
  span,
  blobText,
  tracePath,
}: {
  span: SpanRecord | null;
  blobText: string | null;
  tracePath: string | null;
}) {
  if (!span) {
    return <div className="tab-panel inspector-empty">Select a span on the timeline or tree.</div>;
  }

  const exitCode = span.attrs.exit_code as number | undefined;
  const isShell =
    span.kind === "tool_call" &&
    (span.attrs["gen_ai.tool.name"] === "shell" || span.attrs.command != null);
  const isFs = span.kind === "fs_change";
  const isEdit =
    span.kind === "tool_call" && span.attrs["gen_ai.tool.name"] === "edit_file";

  let editDiff: { path: string; before: string; after: string } | null = null;
  if (isEdit && typeof span.attrs["tool.input"] === "string") {
    try {
      const parsed = JSON.parse(span.attrs["tool.input"] as string) as {
        path?: string;
        old_string?: string;
        new_string?: string;
      };
      if (parsed.old_string != null || parsed.new_string != null) {
        editDiff = {
          path: parsed.path ?? String(span.attrs.path ?? "—"),
          before: String(parsed.old_string ?? ""),
          after: String(parsed.new_string ?? ""),
        };
      }
    } catch {
      /* ignore */
    }
  }

  return (
    <div className="inspector-body" data-span-id={span.spanId}>
      <div className="inspector-title-row">
        <span className="inspector-kind">{span.kind}</span>
        <span className={`status-pill ${span.status}`}>{span.status}</span>
      </div>
      <div className="inspector-label" title={span.label}>
        {span.label}
      </div>
      <div className="kv">
        <span className="k">span id</span>
        <span className="mono-inline">{span.spanId}</span>
      </div>
      {isFs ? <FsChangeDiff span={span} /> : null}
      {editDiff ? (
        <div className="diff-view">
          <div className="diff-path">{editDiff.path}</div>
          <div className="diff-columns">
            <div className="diff-col diff-removed">
              <div className="diff-label">Before</div>
              <pre>{editDiff.before}</pre>
            </div>
            <div className="diff-col diff-added">
              <div className="diff-label">After</div>
              <pre>{editDiff.after}</pre>
            </div>
          </div>
        </div>
      ) : null}
      {isShell && blobText ? <ShellOutput text={blobText} exitCode={exitCode} /> : null}
      <JsonBlock label="Attributes" data={span.attrs} />
      {tracePath ? (
        <div className="kv muted-small">
          <span className="k">trace</span>
          <span title={tracePath}>{tracePath.split(/[/\\]/).pop()}</span>
        </div>
      ) : null}
    </div>
  );
}
