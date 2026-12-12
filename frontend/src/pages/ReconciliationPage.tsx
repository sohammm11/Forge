import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { EmptyState } from "../components/EmptyState";
import { ErrorBanner } from "../components/ErrorBanner";
import type { ReconciliationClassification } from "../types/api";

const PAGE_SIZE = 25;

const CLASSIFICATIONS: Array<{ value: "" | ReconciliationClassification; label: string }> = [
  { value: "", label: "All classifications" },
  { value: "confirmed_applied", label: "confirmed_applied" },
  { value: "confirmed_not_applied", label: "confirmed_not_applied" },
  { value: "ambiguous", label: "ambiguous" },
  { value: "conflicting_evidence", label: "conflicting_evidence" },
  { value: "unable_to_inspect", label: "unable_to_inspect" },
];

export function ReconciliationPage() {
  const [classification, setClassification] = useState<string>("");
  const [offset, setOffset] = useState(0);

  const query = useQuery({
    queryKey: ["global-reconciliations", classification, PAGE_SIZE, offset],
    queryFn: () =>
      api.listGlobalReconciliations(classification || undefined, PAGE_SIZE, offset),
  });

  const data = query.data;
  const total = data?.total ?? 0;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#1b2029] pb-3">
        <div>
          <h1 className="text-base font-semibold text-slate-100">
            Reconciliation
          </h1>
          <p className="text-xs text-slate-400 mt-0.5">
            Global append-only external inspection history across all runs. Ambiguous and conflicting outcomes remain unresolved until inspected or decided.
          </p>
        </div>
        <select
          value={classification}
          onChange={(e) => {
            setClassification(e.target.value);
            setOffset(0);
          }}
          className="px-2.5 py-1.5 text-xs font-mono rounded bg-[#0e1116] border border-[#252c38] text-slate-200"
        >
          {CLASSIFICATIONS.map((c) => (
            <option key={c.label} value={c.value}>
              {c.label}
            </option>
          ))}
        </select>
      </div>

      {query.isError && (
        <ErrorBanner
          message={
            query.error instanceof Error
              ? query.error.message
              : "Failed to load reconciliations."
          }
        />
      )}

      {query.isLoading ? (
        <div className="border border-[#1b2029] bg-[#0e1116] rounded p-6 text-xs font-mono text-slate-400">
          Loading reconciliation records...
        </div>
      ) : !data || data.items.length === 0 ? (
        <EmptyState
          title="No reconciliation records"
          description="Trigger reconciliation from a Run Inspector to inspect uncertain effects."
        />
      ) : (
        <div className="border border-[#1b2029] bg-[#0e1116] rounded overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-xs">
              <thead>
                <tr className="border-b border-[#1b2029] bg-[#12161d] text-[11px] font-mono uppercase text-slate-400">
                  <th className="py-2 px-3">Run ID</th>
                  <th className="py-2 px-3">Effect ID</th>
                  <th className="py-2 px-3">Logical Op</th>
                  <th className="py-2 px-3">Classification</th>
                  <th className="py-2 px-3">Attempt</th>
                  <th className="py-2 px-3">Inspected At</th>
                  <th className="py-2 px-3">Reason</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#1b2029]">
                {data.items.map((rec) => (
                  <tr key={rec.id} className="hover:bg-[#141922] transition-colors">
                    <td className="py-2 px-3 font-mono">
                      <Link
                        to={`/runs/${rec.run_id}`}
                        className="text-blue-400 hover:underline"
                      >
                        {rec.run_id.slice(0, 8)}...
                      </Link>
                    </td>
                    <td className="py-2 px-3 font-mono text-slate-300">
                      {rec.effect_id.slice(0, 8)}...
                    </td>
                    <td className="py-2 px-3 font-mono text-slate-400">
                      {rec.logical_operation_id.slice(0, 8)}...
                    </td>
                    <td className="py-2 px-3 font-mono text-slate-200">
                      {rec.classification}
                    </td>
                    <td className="py-2 px-3 font-mono text-slate-400">
                      #{rec.attempt_num}
                    </td>
                    <td className="py-2 px-3 font-mono text-slate-400">
                      {new Date(rec.inspected_at).toLocaleString()}
                    </td>
                    <td className="py-2 px-3 text-slate-300 max-w-xs truncate">
                      {rec.reason}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="flex items-center justify-between px-3 py-2 border-t border-[#1b2029] bg-[#12161d] text-xs font-mono text-slate-400">
            <span>
              Showing {offset + 1}–{Math.min(offset + PAGE_SIZE, total)} of {total}
            </span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={offset === 0}
                onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
                className="px-2.5 py-1 rounded border border-[#252c38] bg-[#0e1116] text-slate-300 disabled:opacity-40"
              >
                Previous
              </button>
              <button
                type="button"
                disabled={offset + PAGE_SIZE >= total}
                onClick={() => setOffset(offset + PAGE_SIZE)}
                className="px-2.5 py-1 rounded border border-[#252c38] bg-[#0e1116] text-slate-300 disabled:opacity-40"
              >
                Next
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
