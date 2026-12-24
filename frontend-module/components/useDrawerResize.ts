import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type MouseEvent,
  type RefObject,
} from "react";

export const MIN_DRAWER_WIDTH = 360;
export const MAX_DRAWER_WIDTH = 720;
const DEFAULT_DRAWER_WIDTH = 460;

export function useDrawerResize(containerRef: RefObject<HTMLElement | null>) {
  const [customWidth, setCustomWidth] = useState<number | null>(null);
  const dragging = useRef(false);

  const clampWidth = useCallback((raw: number) => {
    const max = Math.min(MAX_DRAWER_WIDTH, Math.max(MIN_DRAWER_WIDTH, window.innerWidth - 28));
    return Math.round(Math.min(max, Math.max(MIN_DRAWER_WIDTH, raw)));
  }, []);

  useEffect(() => {
    const onMouseMove = (e: globalThis.MouseEvent) => {
      if (!dragging.current) return;
      setCustomWidth(clampWidth(window.innerWidth - e.clientX - 14));
    };
    const onMouseUp = () => {
      if (!dragging.current) return;
      dragging.current = false;
      document.body.style.userSelect = "";
    };
    window.addEventListener("mousemove", onMouseMove);
    window.addEventListener("mouseup", onMouseUp);
    return () => {
      dragging.current = false;
      document.body.style.userSelect = "";
      window.removeEventListener("mousemove", onMouseMove);
      window.removeEventListener("mouseup", onMouseUp);
    };
  }, [clampWidth]);

  const startResize = useCallback((e: MouseEvent<HTMLDivElement>) => {
    e.preventDefault();
    dragging.current = true;
    document.body.style.userSelect = "none";
  }, []);

  const resetWidth = useCallback(() => {
    setCustomWidth(null);
  }, []);

  const resizeByKey = useCallback(
    (e: KeyboardEvent<HTMLDivElement>) => {
      if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
      e.preventDefault();
      const current = customWidth ?? containerRef.current?.getBoundingClientRect().width ?? DEFAULT_DRAWER_WIDTH;
      const delta = e.key === "ArrowLeft" ? 24 : -24;
      setCustomWidth(clampWidth(current + delta));
    },
    [customWidth, containerRef, clampWidth],
  );

  return { customWidth, startResize, resetWidth, resizeByKey };
}
