import { useEffect, useRef, type ReactNode } from "react";
import { IconButton } from "./Icon";

export function Modal({ title, close, children }: { title: string; close: () => void; children: ReactNode }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    dialog.current?.showModal();
  }, []);
  return (
    <dialog ref={dialog} aria-label={title} onCancel={close}>
      <div className="section-head">
        <h2>{title}</h2>
        <IconButton label="关闭" name="close" onClick={close} />
      </div>
      {children}
    </dialog>
  );
}
