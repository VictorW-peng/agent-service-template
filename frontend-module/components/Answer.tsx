import { Fragment, memo, useLayoutEffect, useMemo, useState, type ReactNode } from "react";
import { fromMarkdown } from "mdast-util-from-markdown";
import { gfmFromMarkdown } from "mdast-util-gfm";
import { gfm } from "micromark-extension-gfm";

interface MdNode {
  type: string;
  value?: string;
  depth?: number;
  ordered?: boolean | null;
  start?: number | null;
  checked?: boolean | null;
  url?: string;
  title?: string | null;
  alt?: string | null;
  lang?: string | null;
  align?: (string | null)[] | null;
  children?: MdNode[];
}

function isSafeUrl(url?: string): boolean {
  if (!url) return false;
  const trimmed = url.trim();
  if (!trimmed) return false;
  if (trimmed.startsWith("/") || trimmed.startsWith("#")) return true;
  return /^https?:|^mailto:/i.test(trimmed);
}

function renderNode(node: MdNode, key: string | number, align?: (string | null)[] | null, colIndex = 0): ReactNode {
  const children = node.children?.map((child, i) => renderNode(child, i, node.type === "table" ? node.align : align, i));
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
      return (
        <pre key={key}>
          <code className={node.lang ? `language-${node.lang}` : undefined}>{node.value ?? ""}</code>
        </pre>
      );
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
    case "listItem":
      return (
        <li key={key}>
          {typeof node.checked === "boolean" && (
            <input type="checkbox" checked={node.checked} readOnly disabled />
          )}
          {children}
        </li>
      );
    case "blockquote":
      return <blockquote key={key}>{children}</blockquote>;
    case "thematicBreak":
      return <hr key={key} />;
    case "break":
      return <br key={key} />;
    case "link": {
      const href = isSafeUrl(node.url) ? node.url : undefined;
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
    case "image":
      return isSafeUrl(node.url) ? (
        <img key={key} src={node.url} alt={node.alt ?? ""} title={node.title ?? undefined} />
      ) : null;
    case "table": {
      const [head, ...rows] = node.children ?? [];
      return (
        <div key={key} className="table-wrap">
          <table>
            {head && (
              <thead>
                <tr>
                  {head.children?.map((cell, ci) => (
                    <th key={ci} style={node.align?.[ci] ? { textAlign: node.align[ci] as "left" | "center" | "right" } : undefined}>
                      {cell.children?.map((c, j) => renderNode(c, j))}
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
                      <td key={ci} style={node.align?.[ci] ? { textAlign: node.align[ci] as "left" | "center" | "right" } : undefined}>
                        {cell.children?.map((c, j) => renderNode(c, j))}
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
        <td key={key} style={align?.[colIndex] ? { textAlign: align[colIndex] as "left" | "center" | "right" } : undefined}>
          {children}
        </td>
      );
    default:
      return children ? <Fragment key={key}>{children}</Fragment> : null;
  }
}

const frameBudget = 1000 / 60;

const Formatted = memo(function Formatted({
  text,
  hold,
}: {
  text: string;
  hold?: (prefix?: string) => void;
}) {
  const start = performance.now();
  const tree = useMemo(
    () =>
      fromMarkdown(text, {
        extensions: [gfm()],
        mdastExtensions: [gfmFromMarkdown()],
      }) as unknown as MdNode,
    [text],
  );
  useLayoutEffect(() => {
    if (!hold) return;
    const duration = performance.now() - start;
    if (duration < frameBudget) {
      hold(undefined);
      return;
    }
    // Anchor the next parse to this commit. Appending plain text cannot postpone it.
    hold(text);
    const timer = window.setTimeout(() => hold(undefined), Math.min(100, 2 * duration));
    return () => window.clearTimeout(timer);
  }, [text, hold]);
  return <>{renderNode(tree, "root")}</>;
});

export const Answer = memo(function Answer({ text, streaming }: { text: string; streaming: boolean }) {
  const [prefix, hold] = useState<string>();
  const formatted = streaming && prefix && text.startsWith(prefix) ? prefix : text;
  if (!text) return null;
  return (
    <div className="answer md-prose">
      <Formatted text={formatted} hold={streaming ? hold : undefined} />
      {formatted !== text && <p>{text.slice(formatted.length)}</p>}
    </div>
  );
});
