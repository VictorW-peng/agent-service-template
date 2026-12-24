import type { ResolvedTheme } from "../../core";

export function getAnchorTheme(
  el: HTMLElement | null,
  explicit?: ResolvedTheme,
): ResolvedTheme {
  if (explicit) return explicit;
  const attr = el?.closest<HTMLElement>("[data-ag-theme]")?.getAttribute("data-ag-theme");
  return attr === "dark" ? "dark" : "light";
}
