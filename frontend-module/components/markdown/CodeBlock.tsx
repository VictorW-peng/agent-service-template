import { lazy, memo, Suspense, useEffect, useRef, useState } from "react";
import { Check, Copy } from "lucide-react";

const LazyMermaidView = lazy(() =>
  import("./MermaidView").then((mod) => ({ default: mod.MermaidView })),
);

type PrismModule = typeof import("prismjs");

const LANGUAGE_ALIASES: Record<string, string> = {
  js: "javascript",
  mjs: "javascript",
  cjs: "javascript",
  ts: "typescript",
  mts: "typescript",
  cts: "typescript",
  py: "python",
  sh: "bash",
  shell: "bash",
  zsh: "bash",
  yml: "yaml",
  md: "markdown",
  html: "markup",
  xml: "markup",
  svg: "markup",
  cs: "csharp",
  dotnet: "csharp",
  dockerfile: "docker",
  kt: "kotlin",
  kts: "kotlin",
  rb: "ruby",
  ps1: "powershell",
  pwsh: "powershell",
  "c++": "cpp",
  cxx: "cpp",
  cc: "cpp",
  h: "c",
  hpp: "cpp",
};

const BUILTIN_LANGUAGES = new Set(["markup", "css", "clike", "javascript"]);

const LANGUAGE_DEPS: Record<string, readonly string[]> = {
  jsx: ["markup", "javascript"],
  typescript: ["javascript"],
  tsx: ["jsx", "typescript"],
  cpp: ["c"],
  scss: ["css"],
  markdown: ["markup"],
  php: ["markup-templating"],
};

const GRAMMAR_LOADERS: Record<string, () => Promise<unknown>> = {
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  typescript: () => import("prismjs/components/prism-typescript.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  jsx: () => import("prismjs/components/prism-jsx.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  tsx: () => import("prismjs/components/prism-tsx.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  python: () => import("prismjs/components/prism-python.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  java: () => import("prismjs/components/prism-java.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  go: () => import("prismjs/components/prism-go.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  rust: () => import("prismjs/components/prism-rust.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  c: () => import("prismjs/components/prism-c.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  cpp: () => import("prismjs/components/prism-cpp.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  csharp: () => import("prismjs/components/prism-csharp.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  sql: () => import("prismjs/components/prism-sql.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  bash: () => import("prismjs/components/prism-bash.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  json: () => import("prismjs/components/prism-json.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  yaml: () => import("prismjs/components/prism-yaml.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  toml: () => import("prismjs/components/prism-toml.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  scss: () => import("prismjs/components/prism-scss.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  markdown: () => import("prismjs/components/prism-markdown.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  diff: () => import("prismjs/components/prism-diff.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  docker: () => import("prismjs/components/prism-docker.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  nginx: () => import("prismjs/components/prism-nginx.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  graphql: () => import("prismjs/components/prism-graphql.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  kotlin: () => import("prismjs/components/prism-kotlin.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  swift: () => import("prismjs/components/prism-swift.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  ruby: () => import("prismjs/components/prism-ruby.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  "markup-templating": () => import("prismjs/components/prism-markup-templating.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  php: () => import("prismjs/components/prism-php.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  powershell: () => import("prismjs/components/prism-powershell.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  ini: () => import("prismjs/components/prism-ini.js"),
  // @ts-expect-error Prism language modules do not ship individual .d.ts files.
  regex: () => import("prismjs/components/prism-regex.js"),
};

let prismPromise: Promise<PrismModule> | null = null;
const loadedGrammars = new Map<string, Promise<boolean>>();

function normalizeLanguage(lang?: string | null): string {
  const raw = (lang ?? "").trim().toLowerCase().split(/\s+/)[0] ?? "";
  if (!raw) return "";
  return LANGUAGE_ALIASES[raw] ?? raw;
}

function loadPrismCore(): Promise<PrismModule> {
  if (!prismPromise) {
    prismPromise = import("prismjs").then((mod) => {
      const prism = (mod.default ?? mod) as PrismModule;
      prism.manual = true;
      (globalThis as unknown as { Prism?: PrismModule }).Prism = prism;
      return prism;
    });
  }
  return prismPromise;
}

async function ensureGrammar(lang: string): Promise<{ prism: PrismModule; grammar: PrismModule["languages"][string] } | null> {
  if (!lang) return null;
  const prism = await loadPrismCore();
  if (BUILTIN_LANGUAGES.has(lang) || prism.languages[lang]) {
    return { prism, grammar: prism.languages[lang] };
  }
  const loader = GRAMMAR_LOADERS[lang];
  if (!loader) return null;

  let pending = loadedGrammars.get(lang);
  if (!pending) {
    pending = (async () => {
      const deps = LANGUAGE_DEPS[lang] ?? [];
      for (const dep of deps) {
        if (!BUILTIN_LANGUAGES.has(dep) && !prism.languages[dep]) {
          await ensureGrammar(dep);
        }
      }
      await loader();
      return Boolean(prism.languages[lang]);
    })().catch(() => {
      loadedGrammars.delete(lang);
      return false;
    });
    loadedGrammars.set(lang, pending);
  }

  const ready = await pending;
  if (!ready || !prism.languages[lang]) return null;
  return { prism, grammar: prism.languages[lang] };
}

async function writeClipboard(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fall through to execCommand fallback.
  }
  try {
    const area = document.createElement("textarea");
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand("copy");
    area.remove();
    return ok;
  } catch {
    return false;
  }
}

export interface CodeBlockProps {
  code: string;
  lang?: string | null;
  streaming: boolean;
}

export const CodeBlock = memo(function CodeBlock({ code, lang, streaming }: CodeBlockProps) {
  const displayLang = (lang ?? "").trim() || "text";
  const normalizedLang = normalizeLanguage(lang);
  const isMermaid = normalizedLang === "mermaid";
  const [view, setView] = useState<"chart" | "code">("chart");
  const [copied, setCopied] = useState(false);
  const [highlighted, setHighlighted] = useState<string | null>(null);
  const copyTimer = useRef<number | undefined>(undefined);

  useEffect(() => {
    return () => {
      if (copyTimer.current !== undefined) window.clearTimeout(copyTimer.current);
    };
  }, []);

  useEffect(() => {
    if (isMermaid && view === "chart") return;
    if (!normalizedLang || isMermaid) {
      setHighlighted(null);
      return;
    }
    let cancelled = false;
    void ensureGrammar(normalizedLang).then((loaded) => {
      if (cancelled || !loaded) return;
      try {
        const html = loaded.prism.highlight(code, loaded.grammar, normalizedLang);
        if (!cancelled) setHighlighted(html);
      } catch {
        if (!cancelled) setHighlighted(null);
      }
    });
    return () => {
      cancelled = true;
    };
  }, [code, normalizedLang, isMermaid, view]);

  const handleCopy = async () => {
    const ok = await writeClipboard(code);
    if (!ok) return;
    setCopied(true);
    if (copyTimer.current !== undefined) window.clearTimeout(copyTimer.current);
    copyTimer.current = window.setTimeout(() => setCopied(false), 1800);
  };

  const showCode = !isMermaid || view === "code";

  return (
    <div className="code-card" data-lang={normalizedLang || "text"}>
      <div className="code-banner">
        {isMermaid ? (
          <div className="seg-switch" role="group" aria-label="图表视图切换">
            <button
              type="button"
              aria-pressed={view === "chart"}
              onClick={() => setView("chart")}
            >
              图表
            </button>
            <button
              type="button"
              aria-pressed={view === "code"}
              onClick={() => setView("code")}
            >
              代码
            </button>
          </div>
        ) : (
          <span className="code-lang">{displayLang}</span>
        )}
        <button
          type="button"
          className="copy-mini"
          aria-label={copied ? "已复制代码" : "复制代码"}
          onClick={() => void handleCopy()}
        >
          {copied ? <Check size={13} aria-hidden="true" /> : <Copy size={13} aria-hidden="true" />}
          <span>{copied ? "已复制" : "复制代码"}</span>
        </button>
      </div>
      {showCode ? (
        <pre className="code-pre">
          {highlighted !== null ? (
            <code
              className={normalizedLang ? `language-${normalizedLang}` : undefined}
              dangerouslySetInnerHTML={{ __html: highlighted }}
            />
          ) : (
            <code className={normalizedLang ? `language-${normalizedLang}` : undefined}>{code}</code>
          )}
        </pre>
      ) : (
        <Suspense
          fallback={
            <div className="mermaid-stage">
              <span className="mermaid-loading">正在绘制流程图…</span>
            </div>
          }
        >
          <LazyMermaidView code={code} streaming={streaming} onSwitchToCode={() => setView("code")} />
        </Suspense>
      )}
    </div>
  );
});
