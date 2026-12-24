import { useCallback, useMemo, useState } from "react";
import type { Run, TurnBranchGroup } from "./types";

interface BranchSelection {
  index: number;
  attemptCount: number;
}

export function groupTurnBranches(
  runs: readonly Run[],
  selections?: Readonly<Record<string, number | BranchSelection>>,
): TurnBranchGroup[] {
  const ordered: { original_run_id: string; attempts: Run[] }[] = [];
  const byOriginal = new Map<string, { original_run_id: string; attempts: Run[] }>();
  for (const run of runs) {
    const key = run.original_run_id || run.run_id;
    let group = byOriginal.get(key);
    if (!group) {
      group = { original_run_id: key, attempts: [] };
      byOriginal.set(key, group);
      ordered.push(group);
    }
    group.attempts.push(run);
  }
  return ordered.map(({ original_run_id, attempts }) => {
    const raw = selections?.[original_run_id];
    let selectedIndex = attempts.length - 1;
    if (typeof raw === "number") {
      selectedIndex = Math.max(0, Math.min(attempts.length - 1, raw));
    } else if (raw && raw.attemptCount === attempts.length) {
      selectedIndex = Math.max(0, Math.min(attempts.length - 1, raw.index));
    }
    return {
      original_run_id,
      attempts,
      selectedIndex,
      selectedRun: attempts[selectedIndex],
    };
  });
}

export function useTurnBranches(runs?: readonly Run[]) {
  const [selections, setSelections] = useState<Record<string, BranchSelection>>({});
  const groups = useMemo(() => (runs ? groupTurnBranches(runs, selections) : []), [runs, selections]);
  const selectBranch = useCallback((originalRunId: string, index: number, attemptCount: number) => {
    setSelections((prev) => ({
      ...prev,
      [originalRunId]: {
        index: Math.max(0, Math.min(attemptCount - 1, index)),
        attemptCount,
      },
    }));
  }, []);
  return { groups, selectBranch };
}
