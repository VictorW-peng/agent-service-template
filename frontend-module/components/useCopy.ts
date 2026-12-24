import { useCallback, useEffect, useState } from "react";

export type NoticeTone = "info" | "success" | "error";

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
    try {
      if (navigator.clipboard) await navigator.clipboard.writeText(text);
      else {
        const field = document.createElement("textarea");
        field.value = text;
        document.body.append(field);
        field.select();
        try {
          if (!document.execCommand("copy")) throw new Error();
        } finally {
          field.remove();
        }
      }
      setToast({ message: "已复制", tone: "info" });
    } catch {
      setToast({ message: "复制失败", tone: "error" });
    }
  }, []);

  return { notice: toast.message, tone: toast.tone, setNotice, notify, copy };
}
