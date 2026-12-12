import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { EmptyState } from "../components/EmptyState";
import { ErrorBanner } from "../components/ErrorBanner";
import { StatusBadge } from "../components/StatusBadge";

const PAGE_SIZE = 25;

export function RunsPage() {
  const [offset, setOffset] = useState(0);

  const runsQuery = useQuery({
    queryKey: ["runs", PAGE_SIZE, offset],
    queryFn: () => api.listRuns(PAGE_SIZE, offset),
  });

  const data = runsQuery.data;
  const total = data?.total ?? 0;
  const canPrev = offset > 0;
  const canNext = offset + PAGE_SIZE < total;

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between border-b border-[#1b2029] pb-3">
        <div>
          <h1 className="text-base font-semibold text-slate-100">Runs</h1>
          <p className="text-xs text-slate-400 mt-0.5">
            Global execution history across all experiments. Select a run to open the Run Inspector.
          </p>
        </div>
        {data && (
          <div className="flex items-center gap-4 text-xs font-mono">
            <span className="text-slate-400">
              Total: <span className="text-slate-200">{data.total}</span>
            </span>
            <span className="text-emerald-400">
              Passed: {data.passed_count}
            </span>
            <span className="text-rose-400">
              Failed: {data.failed_count}
            </span>
          </div>
        )}
      </div>

      {runsQuery.isError && (
        <ErrorBanner
          message={
            runsQuery.error instanceof Error
              ? runsQuery.error.message
              : "Failed to load runs."
          }
        />
      )}

      {runsQuery.isLoading ? (
        <div className="border border-[#1b2029] bg-[#0e1116] rounded p-6 text-xs font-mono text-slate-400">
          Loading runs...
        </div>
      ) : !data || data.items.length === 0 ? (
        <EmptyState
          title="No runs recorded"
          description="Start a run from an experiment detail page to inspect execution journals."
        />
      ) : (
        <div className="border border-[#1b2029] bg-[#0e1116] rounded overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-xs">
              <thead>
                <tr className="border-b border-[#1b2029] bg-[#12161d] text-[11px] font-mono uppercase text-slate-400">
                  <th className="py-2 px-3">Run ID</th>
                  <th className="py-2 px-3">Experiment ID</th>
                  <th className="py-2 px-3">Status</th>
                  <th className="py-2 px-3">Assertion</th>
                  <th className="py-2 px-3">Started</th>
                  <th className="py-2 px-3">Finished</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#1b2029]">
                {data.items.map((run) => (
                  <tr
                    key={run.id}
                    className="hover:bg-[#141922] transition-colors"
                  >
                    <td className="py-2 px-3 font-mono">
                      <Link
                        to={`/runs/${run.id}`}
                        className="text-blue-400 hover:text-blue-300 hover:underline"
                      >
                        {run.id.slice(0, 8)}...
                      </Link>
                    </td>
                    <td className="py-2 px-3 font-mono">
                      <Link
                        to={`/experiments/${run.experiment_id}`}
                        className="text-slate-300 hover:text-slate-100 hover:underline"
                      >
                        {run.experiment_id.slice(0, 8)}...
                      </Link>
                    </td>
                    <td className="py-2 px-3">
                      <StatusBadge status={run.status} />
                    </td>
                    <td className="py-2 px-3 font-mono">
                      {run.passed === null ? (
                        <span className="text-slate-500">—</span>
                      ) : run.passed ? (
                        <span className="text-emerald-400">PASS</span>
                      ) : (
                        <span className="text-rose-400">FAIL</span>
                      )}
                    </td>
                    <td className="py-2 px-3 font-mono text-slate-400">
                      {new Date(run.started_at).toLocaleString()}
                    </td>
                    <td className="py-2 px-3 font-mono text-slate-400">
                      {run.finished_at
                        ? new Date(run.finished_at).toLocaleString()
                        : "—"}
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
                disabled={!canPrev}
                onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
                className="px-2.5 py-1 rounded border border-[#252c38] bg-[#0e1116] text-slate-300 disabled:opacity-40 hover:bg-[#181d26]"
              >
                Previous
              </button>
              <button
                type="button"
                disabled={!canNext}
                onClick={() => setOffset(offset + PAGE_SIZE)}
                className="px-2.5 py-1 rounded border border-[#252c38] bg-[#0e1116] text-slate-300 disabled:opacity-40 hover:bg-[#181d26]"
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
