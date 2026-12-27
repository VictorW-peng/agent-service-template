import { createContext, type Dispatch, type RefObject, type SetStateAction } from "react";
import type { ChatOptions, OutputRenderer, ThemeMode, ToolRenderer } from "./types";

export type Entries = Map<
  string,
  {
    sid?: string;
    pending?: symbol;
    deleted?: boolean;
    generation?: number;
    includeContext?: boolean;
    outputType?: string;
  }
>;

export const Bindings = createContext<[Entries, Dispatch<SetStateAction<Entries>>] | null>(null);
export const ToolRenderers = createContext<readonly ToolRenderer[]>([]);
export const OutputRenderers = createContext<readonly OutputRenderer[]>([]);

export type StandaloneTheme = "light" | "dark" | "auto";
export type ResolvedTheme = "light" | "dark";

export interface ChatConfigValue {
  theme?: ThemeMode;
  debug: boolean;
  standaloneTheme: StandaloneTheme;
  setStandaloneTheme: (next: StandaloneTheme) => void;
  systemTheme: ResolvedTheme;
  resolveTheme: (entry: "page" | "embedded", hostDark?: boolean) => ResolvedTheme;
}

export const ChatConfig = createContext<ChatConfigValue>({
  theme: undefined,
  debug: false,
  standaloneTheme: "auto",
  setStandaloneTheme: () => {},
  systemTheme: "light",
  resolveTheme: (_entry, hostDark) => (hostDark ? "dark" : "light"),
});

export type Viewer = ReturnType<typeof import("./api").chatApi>;
export const Identity = createContext<{
  viewer?: Viewer;
  error: string;
  open: () => void;
  pageHandler: RefObject<ChatOptions["onIdentityInvalidated"]>;
} | null>(null);
