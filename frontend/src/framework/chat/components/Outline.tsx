import { useEffect, useId, useRef, useState } from "react";
import type { Run } from "../types";

export function Outline({
  runs,
  current,
  jump,
}: {
  runs: Run[];
  current: string | undefined;
  jump: (id: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const cardId = useId();
  const toggle = useRef<HTMLButtonElement>(null);
  const nav = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!open) return;
    function dismiss(event: PointerEvent) {
      if (event.target instanceof Node && !nav.current?.contains(event.target)) setOpen(false);
    }
    document.addEventListener("pointerdown", dismiss);
    return () => document.removeEventListener("pointerdown", dismiss);
  }, [open]);
  if (!runs.length) return null;
  return (
    <nav
      ref={nav}
      className="outline"
      aria-label="本会话的提问目录"
      onPointerEnter={(e) => {
        if (e.pointerType === "mouse") setOpen(true);
      }}
      onPointerLeave={(e) => {
        if (e.pointerType === "mouse") setOpen(false);
      }}
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget)) setOpen(false);
      }}
      onKeyDown={(e) => {
        if (e.key === "Escape") {
          e.preventDefault();
          setOpen(false);
          toggle.current?.focus({ preventScroll: true });
        }
      }}
    >
      <button
        ref={toggle}
        aria-label="打开提问目录"
        aria-expanded={open}
        aria-controls={cardId}
        onClick={() => setOpen(true)}
      >
        {runs.map((r) => (
          <i key={r.run_id} className={r.run_id === current ? "tick current" : "tick"} />
        ))}
      </button>
      {open && (
        <div className="outline-card" id={cardId}>
          {runs.map((r, i) => (
            <button
              key={r.run_id}
              aria-current={r.run_id === current}
              aria-label={"第 " + (i + 1) + " 轮：" + r.input}
              onClick={() => {
                jump(r.run_id);
                setOpen(false);
                toggle.current?.focus({ preventScroll: true });
              }}
            >
              <span>{r.input}</span>
              <i className={r.run_id === current ? "tick current" : "tick"} />
            </button>
          ))}
        </div>
      )}
    </nav>
  );
}
