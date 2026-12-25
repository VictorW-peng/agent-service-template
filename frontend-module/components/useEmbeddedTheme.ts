import { useLayoutEffect, useState, type RefObject } from "react";
import { useChatConfig, type ResolvedTheme } from "../core";

function parseColorLuminance(color: string): number | null {
  const match = color.match(/rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)(?:\s*,\s*([\d.]+))?\s*\)/i);
  if (!match) return null;
  const alpha = match[4] === undefined ? 1 : Number(match[4]);
  if (!Number.isFinite(alpha) || alpha <= 0.1) return null;
  const r = Number(match[1]);
  const g = Number(match[2]);
  const b = Number(match[3]);
  return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255;
}

function readExplicitTheme(el: HTMLElement): boolean | null {
  const attrs = ["data-theme", "data-host-theme", "data-color-mode", "data-bs-theme"];
  for (const attr of attrs) {
    const val = el.getAttribute(attr)?.trim().toLowerCase();
    if (val === "dark") return true;
    if (val === "light") return false;
  }
  if (el.hasAttribute("data-ds-dark-theme")) {
    const val = el.getAttribute("data-ds-dark-theme")?.trim().toLowerCase();
    if (val === "false" || val === "0" || val === "light") return false;
    return true;
  }
  if (el.classList.contains("dark") || el.classList.contains("theme-dark")) return true;
  if (el.classList.contains("light") || el.classList.contains("theme-light")) return false;
  return null;
}

export function detectHostDark(anchor: HTMLElement | null): boolean {
  if (typeof window === "undefined" || typeof document === "undefined") return false;

  const ancestors: HTMLElement[] = [];
  let cur: HTMLElement | null = anchor?.parentElement ?? document.body;
  while (cur) {
    if (!cur.classList.contains("agent-chat-root") && !cur.classList.contains("ag-launcher-fab")) {
      ancestors.push(cur);
    }
    cur = cur.parentElement;
  }
  if (document.body && !ancestors.includes(document.body)) ancestors.push(document.body);
  if (document.documentElement && !ancestors.includes(document.documentElement)) {
    ancestors.push(document.documentElement);
  }

  for (const el of ancestors) {
    const explicit = readExplicitTheme(el);
    if (explicit !== null) return explicit;
  }

  for (const el of ancestors) {
    const bg = window.getComputedStyle(el).backgroundColor;
    const lum = parseColorLuminance(bg);
    if (lum !== null) return lum < 0.45;
  }

  const scheme = window.getComputedStyle(document.documentElement).colorScheme.trim().toLowerCase();
  if (scheme === "dark") return true;
  if (scheme === "light") return false;
  return window.matchMedia?.("(prefers-color-scheme: dark)").matches ?? false;
}

export function useEmbeddedTheme(
  anchorRef: RefObject<HTMLElement | null>,
  refreshKey?: unknown,
): ResolvedTheme {
  const { resolveTheme } = useChatConfig();
  const [hostDark, setHostDark] = useState<boolean>(() => detectHostDark(null));

  useLayoutEffect(() => {
    const update = () => setHostDark(detectHostDark(anchorRef.current));
    update();

    const targets = new Set<Node>([document.documentElement]);
    if (document.body) targets.add(document.body);
    let cur = anchorRef.current?.parentElement ?? null;
    while (cur && cur !== document.body && cur !== document.documentElement) {
      targets.add(cur);
      cur = cur.parentElement;
    }

    const observer = new MutationObserver(update);
    const filter = [
      "class",
      "style",
      "data-theme",
      "data-host-theme",
      "data-ds-dark-theme",
      "data-color-mode",
      "data-bs-theme",
    ];
    for (const node of targets) {
      observer.observe(node, { attributes: true, attributeFilter: filter });
    }

    const mq = window.matchMedia?.("(prefers-color-scheme: dark)");
    mq?.addEventListener("change", update);
    return () => {
      observer.disconnect();
      mq?.removeEventListener("change", update);
    };
  }, [anchorRef, refreshKey]);

  return resolveTheme("embedded", hostDark);
}
