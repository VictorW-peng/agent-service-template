import { useCallback, useEffect, useState } from "react";

export type NoticeTone = "info" | "success" | "error";

export async function writeClipboard(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fall through to execCommand fallback.
  }
  try {
    const area = document.createElement("textarea");
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    try {
      return document.execCommand("copy");
    } finally {
      area.remove();
    }
  } catch {
    return false;
  }
}

export function useCopy() {
  const [toast, setToast] = useState<{ message: string; tone: NoticeTone }>({
    message: "",
    tone: "info",
  });
  useEffect(() => {
    if (toast.message) {
      const duration = toast.tone === "error" ? 4500 : 3500;
      const timer = setTimeout(() => setToast({ message: "", tone: "info" }), duration);
      return () => clearTimeout(timer);
    }
  }, [toast]);

  const notify = useCallback((message: string, tone: NoticeTone = "info") => {
    setToast({ message, tone });
  }, []);

  const setNotice = useCallback((message: string) => {
    setToast({ message, tone: "info" });
  }, []);

  const copy = useCallback(async (text: string) => {
    const ok = await writeClipboard(text);
    setToast(ok ? { message: "已复制", tone: "info" } : { message: "复制失败", tone: "error" });
  }, []);

  return { notice: toast.message, tone: toast.tone, setNotice, notify, copy };
}
