import { memo, useEffect, useRef, useState } from "react";

type KatexModule = typeof import("katex");

let katexLoaded: KatexModule | null = null;
let katexPromise: Promise<KatexModule> | null = null;

function loadKatex(): Promise<KatexModule> {
  if (katexLoaded) return Promise.resolve(katexLoaded);
  if (!katexPromise) {
    katexPromise = Promise.all([
      import("katex"),
      import("katex/dist/katex.min.css"),
    ])
      .then(([mod]) => {
        katexLoaded = ((mod as unknown as { default?: KatexModule }).default ?? mod) as KatexModule;
        return katexLoaded;
      })
      .catch((err) => {
        katexPromise = null;
        throw err;
      });
  }
  return katexPromise;
}

function renderKatexSync(katex: KatexModule, expr: string, display: boolean): string | null {
  try {
    return katex.renderToString(expr, {
      displayMode: display,
      throwOnError: true,
      strict: false,
      trust: false,
    });
  } catch {
    return null;
  }
}

export interface MathViewProps {
  value: string;
  display: boolean;
  streaming: boolean;
}

export const MathView = memo(function MathView({ value, display, streaming }: MathViewProps) {
  const [katex, setKatex] = useState<KatexModule | null>(() => katexLoaded);
  const lastValidHtml = useRef<string | null>(null);

  useEffect(() => {
    if (katex) return;
    let cancelled = false;
    void loadKatex()
      .then((mod) => {
        if (!cancelled) setKatex(() => mod);
      })
      .catch(() => {
        // Keep raw source fallback if KaTeX fails to load.
      });
    return () => {
      cancelled = true;
    };
  }, [katex]);

  let rendered: string | null = null;
  if (katex) {
    const html = renderKatexSync(katex, value, display);
    if (html !== null) {
      lastValidHtml.current = html;
      rendered = html;
    } else if (streaming && lastValidHtml.current !== null) {
      rendered = lastValidHtml.current;
    }
  }

  if (display) {
    return rendered !== null ? (
      <div className="math-display" dangerouslySetInnerHTML={{ __html: rendered }} />
    ) : (
      <div className="math-display">
        <code className="math-fallback" data-math-error={!streaming && katex ? "true" : undefined}>
          {value}
        </code>
      </div>
    );
  }

  return rendered !== null ? (
    <span className="math-inline" dangerouslySetInnerHTML={{ __html: rendered }} />
  ) : (
    <span className="math-inline">
      <code className="math-fallback" data-math-error={!streaming && katex ? "true" : undefined}>
        {value}
      </code>
    </span>
  );
});
