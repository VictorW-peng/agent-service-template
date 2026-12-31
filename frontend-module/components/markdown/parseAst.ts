import { findAndReplace, type FindAndReplaceList } from "mdast-util-find-and-replace";
import { fromMarkdown, type Extension as FromMarkdownExtension } from "mdast-util-from-markdown";
import { gfmFromMarkdown } from "mdast-util-gfm";
import { gfm } from "micromark-extension-gfm";

type SyntaxExtension = ReturnType<typeof gfm>;

export interface CitationNode {
  type: "citation";
  number: number;
}

export interface MdNode {
  type: string;
  value?: string;
  number?: number;
  depth?: number;
  ordered?: boolean | null;
  start?: number | null;
  checked?: boolean | null;
  url?: string;
  title?: string | null;
  alt?: string | null;
  lang?: string | null;
  meta?: string | null;
  align?: (string | null)[] | null;
  children?: MdNode[];
}

export interface ParseAstOptions {
  /** Verified 1-based citation numbers delivered by the backend for this run. */
  citationNumbers?: ReadonlySet<number>;
  /** Optional custom post-processing replacements applied only to plain `text` nodes. */
  textReplacements?: FindAndReplaceList;
}

interface MathExtensions {
  syntax: () => SyntaxExtension;
  fromMarkdown: () => FromMarkdownExtension;
}

let mathExtLoaded: MathExtensions | null = null;
let mathExtPromise: Promise<MathExtensions> | null = null;

// Matches display math fences ($$, \[), inline LaTeX (\(), or balanced single-dollar inline math ($...$).
const MATH_HINT_RE = /\$\$|\\\[|\\\(|(?<!\\)\$[^\s$][^$\n]*(?<!\\)\$/;

export function hasMathSyntax(text: string): boolean {
  return MATH_HINT_RE.test(text);
}

export function isMathSyntaxReady(): boolean {
  return mathExtLoaded !== null;
}

export function loadMathSyntax(): Promise<MathExtensions> {
  if (mathExtLoaded) return Promise.resolve(mathExtLoaded);
  if (!mathExtPromise) {
    mathExtPromise = Promise.all([
      import("micromark-extension-llm-math"),
      import("mdast-util-math"),
    ])
      .then(([micromarkMath, mdastMath]) => {
        mathExtLoaded = {
          syntax: micromarkMath.math,
          fromMarkdown: mdastMath.mathFromMarkdown,
        };
        return mathExtLoaded;
      })
      .catch((err) => {
        mathExtPromise = null;
        throw err;
      });
  }
  return mathExtPromise;
}

const IGNORED_TEXT_CONTAINERS = ["code", "inlineCode", "math", "inlineMath"];
const CONTROL_CHARS = /[\u0000-\u001f\u007f]+/g;

export function sanitizeUrl(url?: string): string | undefined {
  if (!url) return undefined;
  const trimmed = url.replace(CONTROL_CHARS, "").trim();
  if (!trimmed) return undefined;
  if (trimmed.startsWith("#")) {
    return trimmed.includes("\\") ? undefined : trimmed;
  }
  if (trimmed.startsWith("/")) {
    if (!/^\/(?![/\\])/.test(trimmed)) return undefined;
    if (trimmed.includes("\\") || /^\/%5c/i.test(trimmed)) return undefined;
    return trimmed;
  }
  if (!/^(https?:|mailto:)/i.test(trimmed)) return undefined;
  if (/^https?:/i.test(trimmed)) {
    if (!/^https?:\/\/(?![/\\])/i.test(trimmed)) return undefined;
    if (/^https?:\/\/[^/?#]*\\/i.test(trimmed)) return undefined;
  }
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol === "http:" || parsed.protocol === "https:") {
      return parsed.hostname ? trimmed : undefined;
    }
    if (parsed.protocol === "mailto:") {
      return trimmed;
    }
  } catch {
    return undefined;
  }
  return undefined;
}

export function isSafeUrl(url?: string): boolean {
  return sanitizeUrl(url) !== undefined;
}

/**
 * Parse Markdown (GFM + lazy LLM Math) into an mdast tree and optionally run
 * text-node-only post-processing (such as verified `[n]` citation injection)
 * while automatically skipping `code`, `inlineCode`, `math`, and `inlineMath`.
 */
export function parseAst(text: string, options?: ParseAstOptions): MdNode {
  const extensions: SyntaxExtension[] = [gfm()];
  const mdastExtensions: (FromMarkdownExtension | FromMarkdownExtension[])[] = [gfmFromMarkdown()];
  if (mathExtLoaded) {
    extensions.push(mathExtLoaded.syntax());
    mdastExtensions.push(mathExtLoaded.fromMarkdown());
  }

  const tree = fromMarkdown(text, { extensions, mdastExtensions });

  const replacements: FindAndReplaceList = [];
  const citationNumbers = options?.citationNumbers;
  if (citationNumbers && citationNumbers.size > 0) {
    replacements.push([
      /\[(\d+)\]/g,
      (_match: string, rawNum: string) => {
        const num = Number(rawNum);
        if (!Number.isInteger(num) || !citationNumbers.has(num)) return false;
        return { type: "citation", number: num } as unknown as never;
      },
    ]);
  }
  if (options?.textReplacements?.length) {
    replacements.push(...options.textReplacements);
  }

  if (replacements.length > 0) {
    findAndReplace(tree, replacements, { ignore: IGNORED_TEXT_CONTAINERS });
  }

  return tree as unknown as MdNode;
}
