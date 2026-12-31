import { Fragment, memo, useEffect, useLayoutEffect, useMemo, useState, type ReactNode } from "react";
import type { Citation } from "../../core";
import { CodeBlock } from "./CodeBlock";
import { MathView } from "./MathView";
import { hasMathSyntax, isMathSyntaxReady, loadMathSyntax, parseAst, sanitizeUrl, type MdNode } from "./parseAst";

export interface RichMarkdownProps {
  text: string;
  streaming: boolean;
  citations?: readonly Citation[];
  renderCitation?: (citationNumber: number, citation: Citation) => ReactNode;
  onInspectCitation?: (citation: Citation, anchor: HTMLElement) => void;
  onOpenOriginal?: (citationNumber: number) => void;
  className?: string;
}

interface RenderContext {
  streaming: boolean;
  citationMap: ReadonlyMap<number, Citation>;
  renderCitation?: (citationNumber: number, citation: Citation) => ReactNode;
  onInspectCitation?: (citation: Citation, anchor: HTMLElement) => void;
  onOpenOriginal?: (citationNumber: number) => void;
}

function renderNode(
  node: MdNode,
  key: string | number,
  ctx: RenderContext,
  align?: (string | null)[] | null,
  colIndex = 0,
): ReactNode {
  const children = node.children?.map((child, i) =>
    renderNode(child, `${child.type}-${i}`, ctx, node.type === "table" ? node.align : align, i),
  );

  switch (node.type) {
    case "root":
      return <Fragment key={key}>{children}</Fragment>;
    case "paragraph":
      return <p key={key}>{children}</p>;
    case "text":
      return <Fragment key={key}>{node.value ?? ""}</Fragment>;
    case "html":
      return <Fragment key={key}>{node.value ?? ""}</Fragment>;
    case "strong":
      return <strong key={key}>{children}</strong>;
    case "emphasis":
      return <em key={key}>{children}</em>;
    case "delete":
      return <del key={key}>{children}</del>;
    case "inlineCode":
      return (
        <code key={key} className="inline">
          {node.value ?? ""}
        </code>
      );
    case "code":
      return <CodeBlock key={key} code={node.value ?? ""} lang={node.lang} streaming={ctx.streaming} />;
    case "math":
      return <MathView key={key} value={node.value ?? ""} display streaming={ctx.streaming} />;
    case "inlineMath":
      return <MathView key={key} value={node.value ?? ""} display={false} streaming={ctx.streaming} />;
    case "citation": {
      const num = node.number;
      if (typeof num !== "number") return null;
      const citation = ctx.citationMap.get(num);
      if (!citation) return <Fragment key={key}>{`[${num}]`}</Fragment>;
      if (ctx.renderCitation) return <Fragment key={key}>{ctx.renderCitation(num, citation)}</Fragment>;
      return (
        <button
          key={key}
          type="button"
          className="cite-badge"
          data-citation={num}
          aria-label={`引用 ${num}：${citation.title}`}
          onClick={(e) => {
            if (ctx.onInspectCitation) ctx.onInspectCitation(citation, e.currentTarget);
            else ctx.onOpenOriginal?.(num);
          }}
        >
          {num}
        </button>
      );
    }
    case "heading": {
      const depth = node.depth ?? 2;
      if (depth === 1) return <h1 key={key}>{children}</h1>;
      if (depth === 2) return <h2 key={key}>{children}</h2>;
      if (depth === 3) return <h3 key={key}>{children}</h3>;
      if (depth === 4) return <h4 key={key}>{children}</h4>;
      if (depth === 5) return <h5 key={key}>{children}</h5>;
      return <h6 key={key}>{children}</h6>;
    }
    case "list":
      return node.ordered ? (
        <ol key={key} start={node.start ?? undefined}>
          {children}
        </ol>
      ) : (
        <ul key={key}>{children}</ul>
      );
    case "listItem": {
      const isTask = typeof node.checked === "boolean";
      return (
        <li key={key} className={isTask ? "task-list-item" : undefined}>
          {isTask && (
            <input
              type="checkbox"
              className="task-checkbox"
              checked={Boolean(node.checked)}
              readOnly
              disabled
            />
          )}
          {children}
        </li>
      );
    }
    case "blockquote":
      return <blockquote key={key}>{children}</blockquote>;
    case "thematicBreak":
      return <hr key={key} />;
    case "break":
      return <br key={key} />;
    case "link": {
      const href = sanitizeUrl(node.url);
      if (!href) return <span key={key}>{children}</span>;
      const external = /^https?:/i.test(href);
      return (
        <a
          key={key}
          href={href}
          title={node.title ?? undefined}
          target={external ? "_blank" : undefined}
          rel={external ? "noopener noreferrer" : undefined}
        >
          {children}
        </a>
      );
    }
    case "image": {
      const src = sanitizeUrl(node.url);
      return src ? (
        <img key={key} src={src} alt={node.alt ?? ""} title={node.title ?? undefined} />
      ) : null;
    }
    case "table": {
      const [head, ...rows] = node.children ?? [];
      return (
        <div key={key} className="table-wrap">
          <table>
            {head && (
              <thead>
                <tr>
                  {head.children?.map((cell, ci) => (
                    <th
                      key={ci}
                      style={
                        node.align?.[ci]
                          ? { textAlign: node.align[ci] as "left" | "center" | "right" }
                          : undefined
                      }
                    >
                      {cell.children?.map((c, j) => renderNode(c, `${c.type}-${j}`, ctx))}
                    </th>
                  ))}
                </tr>
              </thead>
            )}
            {rows.length > 0 && (
              <tbody>
                {rows.map((row, ri) => (
                  <tr key={ri}>
                    {row.children?.map((cell, ci) => (
                      <td
                        key={ci}
                        style={
                          node.align?.[ci]
                            ? { textAlign: node.align[ci] as "left" | "center" | "right" }
                            : undefined
                        }
                      >
                        {cell.children?.map((c, j) => renderNode(c, `${c.type}-${j}`, ctx))}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            )}
          </table>
        </div>
      );
    }
    case "tableRow":
      return <tr key={key}>{children}</tr>;
    case "tableCell":
      return (
        <td
          key={key}
          style={align?.[colIndex] ? { textAlign: align[colIndex] as "left" | "center" | "right" } : undefined}
        >
          {children}
        </td>
      );
    default:
      return children ? <Fragment key={key}>{children}</Fragment> : null;
  }
}

const FRAME_BUDGET_MS = 1000 / 60;
const STREAM_THROTTLE_MS = 48;

interface FormattedProps {
  text: string;
  streaming: boolean;
  citations?: readonly Citation[];
  renderCitation?: (citationNumber: number, citation: Citation) => ReactNode;
  onInspectCitation?: (citation: Citation, anchor: HTMLElement) => void;
  onOpenOriginal?: (citationNumber: number) => void;
  hold?: (prefix?: string) => void;
}

const Formatted = memo(function Formatted({
  text,
  streaming,
  citations,
  renderCitation,
  onInspectCitation,
  onOpenOriginal,
  hold,
}: FormattedProps) {
  const start = performance.now();
  const [mathReady, setMathReady] = useState(isMathSyntaxReady);

  useEffect(() => {
    if (mathReady || !hasMathSyntax(text)) return;
    let cancelled = false;
    void loadMathSyntax()
      .then(() => {
        if (!cancelled) setMathReady(true);
      })
      .catch(() => {
        // Leave plain text fallback if math syntax module fails to load.
      });
    return () => {
      cancelled = true;
    };
  }, [text, mathReady]);

  const citationMap = useMemo(() => {
    const map = new Map<number, Citation>();
    if (citations) {
      for (const item of citations) map.set(item.number, item);
    }
    return map;
  }, [citations]);

  const citationNumbers = useMemo(() => {
    if (citationMap.size === 0) return undefined;
    return new Set(citationMap.keys());
  }, [citationMap]);

  const tree = useMemo(
    () => parseAst(text, citationNumbers ? { citationNumbers } : undefined),
    [text, citationNumbers, mathReady],
  );

  useLayoutEffect(() => {
    if (!hold) return;
    const duration = performance.now() - start;
    const delay = duration >= FRAME_BUDGET_MS ? Math.min(100, 2 * duration) : STREAM_THROTTLE_MS;
    // Anchor the next parse to this commit so rapid chunks coalesce cleanly.
    hold(text);
    const timer = window.setTimeout(() => hold(undefined), delay);
    return () => window.clearTimeout(timer);
  }, [text, hold]);

  const ctx: RenderContext = {
    streaming,
    citationMap,
    renderCitation,
    onInspectCitation,
    onOpenOriginal,
  };

  return <>{renderNode(tree, "root", ctx)}</>;
});

export const RichMarkdown = memo(function RichMarkdown({
  text,
  streaming,
  citations,
  renderCitation,
  onInspectCitation,
  onOpenOriginal,
  className = "answer md-prose",
}: RichMarkdownProps) {
  const [prefix, hold] = useState<string>();
  const formatted = streaming && prefix && text.startsWith(prefix) ? prefix : text;
  if (!text) return null;

  return (
    <div className={className}>
      <Formatted
        text={formatted}
        streaming={streaming}
        citations={citations}
        renderCitation={renderCitation}
        onInspectCitation={onInspectCitation}
        onOpenOriginal={onOpenOriginal}
        hold={streaming ? hold : undefined}
      />
      {formatted !== text && <p className="md-streaming-tail">{text.slice(formatted.length)}</p>}
    </div>
  );
});
