import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { EmptyState } from "../components/EmptyState";
import { ErrorBanner } from "../components/ErrorBanner";

export function SimulatorPage() {
  const [selectedRunId, setSelectedRunId] = useState<string>("");

  const runsQuery = useQuery({
    queryKey: ["runs", 50, 0],
    queryFn: () => api.listRuns(50, 0),
  });

  const activeRunId = selectedRunId || runsQuery.data?.items[0]?.id || "";

  const simQuery = useQuery({
    queryKey: ["simulator-state", activeRunId],
    queryFn: () => api.getRunSimulatorState(activeRunId),
    enabled: Boolean(activeRunId),
    retry: false,
  });

  const runs = runsQuery.data?.items ?? [];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#1b2029] pb-3">
        <div>
          <h1 className="text-base font-semibold text-slate-100">
            Simulator State (Read-Only)
          </h1>
          <p className="text-xs text-slate-400 mt-0.5">
            Run-scoped external simulator inspection via backend proxy. Missing simulator data never proves an operation failed.
          </p>
        </div>

        {runs.length > 0 && (
          <select
            value={activeRunId}
            onChange={(e) => setSelectedRunId(e.target.value)}
            className="px-2.5 py-1.5 text-xs font-mono rounded bg-[#0e1116] border border-[#252c38] text-slate-200"
          >
            {runs.map((r) => (
              <option key={r.id} value={r.id}>
                {r.id.slice(0, 8)}... ({r.status})
              </option>
            ))}
          </select>
        )}
      </div>

      {runsQuery.isLoading ? (
        <div className="border border-[#1b2029] bg-[#0e1116] rounded p-6 text-xs font-mono text-slate-400">
          Loading runs...
        </div>
      ) : runs.length === 0 ? (
        <EmptyState
          title="No runs available"
          description="Create and run an experiment to inspect its run-scoped simulator state."
        />
      ) : simQuery.isError ? (
        <ErrorBanner
          message={
            simQuery.error instanceof Error
              ? simQuery.error.message
              : "Simulator unavailable."
          }
        />
      ) : simQuery.isLoading ? (
        <div className="border border-[#1b2029] bg-[#0e1116] rounded p-6 text-xs font-mono text-slate-400">
          Inspecting simulator state for run {activeRunId.slice(0, 8)}...
        </div>
      ) : simQuery.data ? (
        <div className="space-y-4">
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3 text-xs font-mono">
            <div className="border border-[#1b2029] bg-[#0e1116] rounded p-3">
              <div className="text-slate-500">RUN ID</div>
              <div className="text-slate-200 mt-1">{simQuery.data.run_id}</div>
            </div>
            <div className="border border-[#1b2029] bg-[#0e1116] rounded p-3">
              <div className="text-slate-500">MAX FENCE GENERATION</div>
              <div className="text-slate-200 mt-1">
                {simQuery.data.max_fence_generation ?? "none"}
              </div>
            </div>
            <div className="border border-[#1b2029] bg-[#0e1116] rounded p-3">
              <div className="text-slate-500">RESOURCES / IDEMPOTENCY</div>
              <div className="text-slate-200 mt-1">
                {simQuery.data.resources.length} resources /{" "}
                {simQuery.data.idempotency_records.length} keys
              </div>
            </div>
          </div>

          <div className="border border-[#1b2029] bg-[#0e1116] rounded overflow-hidden">
            <div className="px-4 py-2.5 border-b border-[#1b2029] bg-[#12161d] text-xs font-mono uppercase text-slate-300">
              Resources ({simQuery.data.resources.length})
            </div>
            <pre className="p-3 text-[11px] font-mono text-slate-300 overflow-x-auto">
              {JSON.stringify(simQuery.data.resources, null, 2)}
            </pre>
          </div>

          <div className="border border-[#1b2029] bg-[#0e1116] rounded overflow-hidden">
            <div className="px-4 py-2.5 border-b border-[#1b2029] bg-[#12161d] text-xs font-mono uppercase text-slate-300">
              Idempotency Records ({simQuery.data.idempotency_records.length})
            </div>
            <pre className="p-3 text-[11px] font-mono text-slate-300 overflow-x-auto">
              {JSON.stringify(simQuery.data.idempotency_records, null, 2)}
            </pre>
          </div>
        </div>
      ) : null}
    </div>
  );
}
