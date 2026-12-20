import { createContext, type Dispatch, type SetStateAction } from "react";
import type { ToolRenderer } from "./types";

export type Entries = Map<string, { sid?: string; pending?: symbol; deleted?: boolean; generation?: number }>;

export const Bindings = createContext<[Entries, Dispatch<SetStateAction<Entries>>] | null>(null);
export const ToolRenderers = createContext<readonly ToolRenderer[]>([]);

export type Viewer = ReturnType<typeof import("./api").chatApi>;
export const Identity = createContext<{
  viewer?: Viewer;
  error: string;
  open: () => void;
} | null>(null);
