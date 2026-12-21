import { useEffect, useState } from "react";

export function useCopy() {
  const [notice, setNotice] = useState("");
  useEffect(() => {
    if (notice) {
      const timer = setTimeout(() => setNotice(""), 2200);
      return () => clearTimeout(timer);
    }
  }, [notice]);
  async function copy(text: string) {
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
      setNotice("已复制");
    } catch {
      setNotice("复制失败");
    }
  }
  return { notice, setNotice, copy };
}
