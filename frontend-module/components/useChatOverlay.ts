import { useCallback, useLayoutEffect, useRef, useState, type RefObject } from "react";

export function useChatOverlay(open: boolean, onClose: () => void, launcher?: RefObject<HTMLButtonElement | null>) {
  const asideRef = useRef<HTMLElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const transferFocus = useRef(false);
  const closing = useRef(false);
  // Mount ChatGate on first open, then keep the live binding even when hidden.
  const [mounted, setMounted] = useState(open);
  if (open && !mounted) setMounted(true);

  // ChatGate replaces the loading header. Transfer focus only if the user left it there.
  const closeButtonRef = useCallback((button: HTMLButtonElement | null) => {
    if (!button) transferFocus.current = document.activeElement === closeButton.current;
    else if (transferFocus.current) button.focus({ preventScroll: true });
    closeButton.current = button;
  }, []);

  useLayoutEffect(() => {
    if (!open) {
      if (mounted) launcher?.current?.focus({ preventScroll: true });
      return;
    }
    closing.current = false;
    const trigger = document.activeElement;
    closeButton.current?.focus({ preventScroll: true });
    return () => {
      if (!launcher && trigger instanceof HTMLElement && trigger.isConnected) {
        trigger.focus({ preventScroll: true });
      }
    };
  }, [open, mounted, launcher]);

  const close = useCallback(() => {
    if (!open || closing.current) return;
    closing.current = true;
    onClose();
  }, [open, onClose]);

  useLayoutEffect(() => {
    if (!open) return;
    // Let nested layers and host controls handle their own Escape first.
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented || event.isComposing || event.repeat) return;
      const target = event.target;
      if (target instanceof Element && target !== document.body && !asideRef.current?.contains(target)) return;
      event.preventDefault();
      close();
    };
    window.addEventListener("keydown", escape);
    return () => window.removeEventListener("keydown", escape);
  }, [open, close]);

  return { mounted, asideRef, closeButtonRef, close };
}
