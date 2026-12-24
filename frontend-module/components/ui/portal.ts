export function getFloatPortal(theme?: "light" | "dark"): HTMLElement {
  let root = document.querySelector<HTMLElement>(":scope > .ag-float-portal, body > .ag-float-portal");
  if (!root) {
    root = document.createElement("div");
    root.className = "ag-float-portal";
    document.body.append(root);
  }
  if (theme) root.setAttribute("data-ag-theme", theme);
  return root;
}

export function getFocusableElements(container: HTMLElement): HTMLElement[] {
  const selector = [
    'a[href]',
    'button:not([disabled])',
    'input:not([disabled]):not([type="hidden"])',
    'select:not([disabled])',
    'textarea:not([disabled])',
    '[tabindex]:not([tabindex="-1"])',
  ].join(",");
  return Array.from(container.querySelectorAll<HTMLElement>(selector)).filter(
    (el) => el.offsetParent !== null || el.getClientRects().length > 0,
  );
}
