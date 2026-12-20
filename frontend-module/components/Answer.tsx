import { memo, useLayoutEffect, useState } from "react";
import Markdown from "react-markdown";

const frameBudget = 1000 / 60;
const Formatted = memo(function Formatted({ text, hold }: {
  text: string;
  hold?: (prefix?: string) => void;
}) {
  const start = performance.now();
  useLayoutEffect(() => {
    if (!hold) return;
    const duration = performance.now() - start;
    if (duration < frameBudget) {
      hold(undefined);
      return;
    }
    // Anchor the next parse to this commit. Appending plain text cannot postpone it.
    hold(text);
    const timer = window.setTimeout(() => hold(undefined), Math.min(100, 2 * duration));
    return () => window.clearTimeout(timer);
  }, [text, hold]);
  return <Markdown>{text}</Markdown>;
});

export const Answer = memo(function Answer({ text, streaming }: { text: string; streaming: boolean }) {
  const [prefix, hold] = useState<string>();
  const formatted = streaming && prefix && text.startsWith(prefix) ? prefix : text;
  return (
    <div className="answer">
      <Formatted text={formatted} hold={streaming ? hold : undefined} />
      {formatted !== text && <p>{text.slice(formatted.length)}</p>}
    </div>
  );
});
