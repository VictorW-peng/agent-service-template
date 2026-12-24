import { memo, useEffect, useRef, useState } from "react";
import type { ResolvedTheme } from "../../core";

type MermaidApi = typeof import("mermaid")["default"];

let mermaidPromise: Promise<MermaidApi> | null = null;
let renderQueue: Promise<void> = Promise.resolve();
let renderCounter = 0;

function loadMermaid(): Promise<MermaidApi> {
  if (!mermaidPromise) {
    mermaidPromise = import("mermaid")
      .then((mod) => mod.default)
      .catch((err) => {
        mermaidPromise = null;
        throw err;
      });
  }
  return mermaidPromise;
}

function enqueueRender<T>(task: () => Promise<T>): Promise<T> {
  const result = renderQueue.then(task, task);
  renderQueue = result.then(
    () => undefined,
    () => undefined,
  );
  return result;
}

const DANGEROUS_TAG_RE =
  /<(\/?(?:script|img|image|iframe|object|embed|svg|link|style|meta|base|form|input|button|textarea|select|applet|audio|video|source|track|details|marquee|math|foreignobject)\b)/gi;

function sanitizeMermaidSource(raw: string): string {
  return raw
    .replace(DANGEROUS_TAG_RE, "&lt;$1")
    .replace(/\b(javascript|vbscript):/gi, "blocked:");
}

function dropTrailingLine(source: string): string | null {
  const trimmed = source.replace(/\s+$/, "");
  const lines = trimmed.split(/\r?\n/);
  if (lines.length <= 1) return null;
  const prefix = lines.slice(0, -1).join("\n").trim();
  return prefix || null;
}

async function renderOnce(mermaid: MermaidApi, source: string, theme: ResolvedTheme): Promise<string> {
  const id = `ag-mermaid-${++renderCounter}`;
  try {
    mermaid.initialize({
      startOnLoad: false,
      securityLevel: "strict",
      suppressErrorRendering: true,
      theme: theme === "dark" ? "dark" : "default",
    });
    const { svg } = await mermaid.render(id, source);
    return svg;
  } finally {
    if (typeof document !== "undefined") {
      document.getElementById(`d${id}`)?.remove();
      document.getElementById(id)?.remove();
    }
  }
}

function readAncestorTheme(el: HTMLElement | null): ResolvedTheme {
  const root = el?.closest<HTMLElement>("[data-ag-theme]");
  return root?.getAttribute("data-ag-theme") === "dark" ? "dark" : "light";
}

export interface MermaidViewProps {
  code: string;
  streaming: boolean;
  onSwitchToCode: () => void;
}

export const MermaidView = memo(function MermaidView({ code, streaming, onSwitchToCode }: MermaidViewProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const [theme, setTheme] = useState<ResolvedTheme>("light");
  const [svg, setSvg] = useState<string | null>(null);
  const [renderedTheme, setRenderedTheme] = useState<ResolvedTheme | null>(null);
  const [failed, setFailed] = useState(false);

  // Sync with nearest .agent-chat-root[data-ag-theme] changes (standalone toggle or embedded host sync).
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const root = el.closest<HTMLElement>("[data-ag-theme]");
    setTheme(readAncestorTheme(el));
    if (!root || typeof MutationObserver === "undefined") return;
    const observer = new MutationObserver(() => {
      setTheme(root.getAttribute("data-ag-theme") === "dark" ? "dark" : "light");
    });
    observer.observe(root, { attributes: true, attributeFilter: ["data-ag-theme"] });
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const trimmed = code.trim();
    if (!trimmed) {
      if (!streaming) {
        setSvg(null);
        setFailed(true);
      }
      return;
    }

    let cancelled = false;

    const run = async () => {
      const mermaid = await loadMermaid();
      if (cancelled) return;

      const sanitized = sanitizeMermaidSource(trimmed);
      let nextSvg: string | null = null;

      try {
        nextSvg = await enqueueRender(() => renderOnce(mermaid, sanitized, theme));
      } catch {
        if (streaming) {
          const prefix = dropTrailingLine(sanitized);
          if (prefix) {
            try {
              nextSvg = await enqueueRender(() => renderOnce(mermaid, prefix, theme));
            } catch {
              nextSvg = null;
            }
          }
        }
      }

      if (cancelled) return;

      if (nextSvg !== null) {
        setSvg(nextSvg);
        setRenderedTheme(theme);
        setFailed(false);
      } else if (!streaming) {
        setSvg(null);
        setRenderedTheme(null);
        setFailed(true);
      }
      // While streaming with no parseable prefix yet, keep any previous valid SVG frame without showing an error.
    };

    void run().catch(() => {
      if (!cancelled && !streaming) {
        setSvg(null);
        setRenderedTheme(null);
        setFailed(true);
      }
    });

    return () => {
      cancelled = true;
    };
  }, [code, streaming, theme]);

  return (
    <div ref={containerRef} className="mermaid-wrap">
      {failed && !streaming ? (
        <div className="mermaid-error" role="status">
          <span>流程图语法无法解析，暂无法渲染图表</span>
          <button type="button" className="mermaid-error-btn" onClick={onSwitchToCode}>
            查看代码
          </button>
        </div>
      ) : (
        <div
          className="mermaid-stage"
          data-mermaid-theme={renderedTheme ?? theme}
        >
          {svg ? (
            <div className="mermaid-svg" dangerouslySetInnerHTML={{ __html: svg }} />
          ) : (
            <span className="mermaid-loading">正在绘制流程图…</span>
          )}
        </div>
      )}
    </div>
  );
});
