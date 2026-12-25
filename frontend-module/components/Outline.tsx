import { memo, useEffect, useId, useRef, useState } from "react";
import type { TurnBranchGroup } from "../core";

interface Props {
  groups: readonly TurnBranchGroup[];
  current: string | undefined;
  jump: (id: string) => void;
}

function sameQuestions(previous: Props, next: Props) {
  return (
    previous.current === next.current &&
    previous.jump === next.jump &&
    previous.groups.length === next.groups.length &&
    previous.groups.every(
      (g, i) =>
        g.selectedRun.run_id === next.groups[i].selectedRun.run_id &&
        g.selectedRun.input === next.groups[i].selectedRun.input,
    )
  );
}

export const Outline = memo(function Outline({ groups, current, jump }: Props) {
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
  if (!groups.length) return null;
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
        type="button"
        aria-label="打开提问目录"
        aria-expanded={open}
        aria-controls={cardId}
        onClick={() => setOpen(true)}
      >
        {groups.map((g) => (
          <i
            key={g.original_run_id}
            className={g.selectedRun.run_id === current ? "tick current" : "tick"}
          />
        ))}
      </button>
      {open && (
        <div className="outline-card" id={cardId}>
          {groups.map((g, i) => {
            const r = g.selectedRun;
            return (
              <button
                key={g.original_run_id}
                type="button"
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
            );
          })}
        </div>
      )}
    </nav>
  );
}, sameQuestions);
