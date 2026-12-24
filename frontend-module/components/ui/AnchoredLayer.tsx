import { createPortal } from "react-dom";
import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import clsx from "clsx";
import { getFloatPortal } from "./portal";

export interface AnchoredLayerProps {
  anchor: HTMLElement | null;
  open: boolean;
  placement?: "top" | "bottom" | "left" | "right";
  align?: "start" | "center" | "end";
  offset?: number;
  theme?: "light" | "dark";
  onClose?: () => void;
  className?: string;
  role?: string;
  ariaLabel?: string;
  children: ReactNode;
}

const VIEWPORT_PADDING = 12;

export function AnchoredLayer({
  anchor,
  open,
  placement = "bottom",
  align = "start",
  offset = 8,
  theme,
  onClose,
  className,
  role,
  ariaLabel,
  children,
}: AnchoredLayerProps) {
  const layerRef = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState<{ left: number; top: number; ready: boolean }>({
    left: 0,
    top: 0,
    ready: false,
  });

  useLayoutEffect(() => {
    if (!open || !anchor || !layerRef.current) return;
    const updatePosition = () => {
      const el = layerRef.current;
      if (!el || !anchor) return;
      const a = anchor.getBoundingClientRect();
      const l = el.getBoundingClientRect();
      const vw = window.innerWidth;
      const vh = window.innerHeight;

      let chosen = placement;
      if (placement === "bottom" && a.bottom + offset + l.height > vh - VIEWPORT_PADDING && a.top - offset - l.height >= VIEWPORT_PADDING) {
        chosen = "top";
      } else if (placement === "top" && a.top - offset - l.height < VIEWPORT_PADDING && a.bottom + offset + l.height <= vh - VIEWPORT_PADDING) {
        chosen = "bottom";
      } else if (placement === "right" && a.right + offset + l.width > vw - VIEWPORT_PADDING && a.left - offset - l.width >= VIEWPORT_PADDING) {
        chosen = "left";
      } else if (placement === "left" && a.left - offset - l.width < VIEWPORT_PADDING && a.right + offset + l.width <= vw - VIEWPORT_PADDING) {
        chosen = "right";
      }

      let left = a.left;
      let top = a.bottom + offset;

      if (chosen === "top" || chosen === "bottom") {
        top = chosen === "top" ? a.top - offset - l.height : a.bottom + offset;
        if (align === "center") left = a.left + (a.width - l.width) / 2;
        else if (align === "end") left = a.right - l.width;
        else left = a.left;
      } else {
        left = chosen === "left" ? a.left - offset - l.width : a.right + offset;
        if (align === "center") top = a.top + (a.height - l.height) / 2;
        else if (align === "end") top = a.bottom - l.height;
        else top = a.top;
      }

      left = Math.max(VIEWPORT_PADDING, Math.min(vw - VIEWPORT_PADDING - l.width, left));
      top = Math.max(VIEWPORT_PADDING, Math.min(vh - VIEWPORT_PADDING - l.height, top));
      setPos({ left, top, ready: true });
    };

    updatePosition();
    const ro = new ResizeObserver(updatePosition);
    ro.observe(layerRef.current);
    window.addEventListener("resize", updatePosition);
    window.addEventListener("scroll", updatePosition, true);
    return () => {
      ro.disconnect();
      window.removeEventListener("resize", updatePosition);
      window.removeEventListener("scroll", updatePosition, true);
    };
  }, [open, anchor, placement, align, offset]);

  useEffect(() => {
    if (!open || !onClose) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
      }
    };
    const onPointerDown = (e: PointerEvent) => {
      const target = e.target;
      if (!(target instanceof Node)) return;
      if (layerRef.current?.contains(target) || anchor?.contains(target)) return;
      onClose();
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("pointerdown", onPointerDown);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("pointerdown", onPointerDown);
    };
  }, [open, onClose, anchor]);

  if (!open || !anchor) return null;

  const style: CSSProperties = {
    position: "fixed",
    left: pos.left,
    top: pos.top,
    visibility: pos.ready ? "visible" : "hidden",
  };

  return createPortal(
    <div
      ref={layerRef}
      className={clsx("ag-anchored-layer", className)}
      data-ag-theme={theme}
      role={role}
      aria-label={ariaLabel}
      style={style}
    >
      {children}
    </div>,
    getFloatPortal(theme),
  );
}
