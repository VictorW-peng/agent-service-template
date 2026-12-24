import { memo } from "react";
import { RichMarkdown, type RichMarkdownProps } from "./markdown/RichMarkdown";

export type AnswerProps = Omit<RichMarkdownProps, "className">;

export const Answer = memo(function Answer(props: AnswerProps) {
  if (!props.text) return null;
  return <RichMarkdown {...props} className="answer md-prose" />;
});
