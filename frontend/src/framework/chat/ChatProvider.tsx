import { useState, type ReactNode } from "react";
import { Bindings, ToolRenderers, type Entries } from "./context";
import type { ChatOptions } from "./types";

export function ChatProvider({ children, renderers = [] }: Pick<ChatOptions, "renderers"> & { children: ReactNode }) {
  const entries = useState<Entries>(() => new Map());
  return (
    <ToolRenderers value={renderers}>
      <Bindings value={entries}>{children}</Bindings>
    </ToolRenderers>
  );
}
