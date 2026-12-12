import type { EffectStatus, RunStatus } from "../types/api";

const STYLES: Record<string, string> = {
  // Effect states
  PROPOSED: "bg-slate-800 text-slate-300 border-slate-700",
  SUBMITTED: "bg-sky-950/70 text-sky-300 border-sky-800/80",
  UNKNOWN: "bg-amber-950/70 text-amber-300 border-amber-700/80",
  CONFIRMED: "bg-emerald-950/70 text-emerald-300 border-emerald-800/80",
  FAILED: "bg-rose-950/70 text-rose-300 border-rose-800/80",
  // Run states
  PENDING: "bg-slate-800 text-slate-300 border-slate-700",
  RUNNING: "bg-sky-950/70 text-sky-300 border-sky-800/80",
  COMPLETED: "bg-emerald-950/70 text-emerald-300 border-emerald-800/80",
  ERROR: "bg-rose-950/70 text-rose-300 border-rose-800/80",
  // Assertion outcomes
  PASSED: "bg-emerald-950/70 text-emerald-300 border-emerald-800/80",
};

interface StatusBadgeProps {
  status: EffectStatus | RunStatus | "PASSED" | "FAILED" | string;
}

export function StatusBadge({ status }: StatusBadgeProps) {
  const cls = STYLES[status] ?? "bg-slate-800 text-slate-300 border-slate-700";
  return (
    <span
      className={`inline-flex items-center px-2 py-0.5 text-xs font-mono font-medium border rounded ${cls}`}
    >
      {status}
    </span>
  );
}
