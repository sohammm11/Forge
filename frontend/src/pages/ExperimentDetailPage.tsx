import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, ChevronLeft, ChevronRight, Play } from "lucide-react";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, ApiError } from "../api/client";
import { EmptyState } from "../components/EmptyState";
import { ErrorBanner } from "../components/ErrorBanner";
import { StatusBadge } from "../components/StatusBadge";
import type { RunResponse } from "../types/api";

const PAGE_SIZE = 20;

export function ExperimentDetailPage() {
  const { experimentId = "" } = useParams<{ experimentId: string }>();
  const queryClient = useQueryClient();
  const [offset, setOffset] = useState(0);
  const [latestCreatedRun, setLatestCreatedRun] = useState<RunResponse | null>(
    null
  );

  const experiment = useQuery({
    queryKey: ["experiment", experimentId],
    queryFn: () => api.getExperiment(experimentId),
    enabled: Boolean(experimentId),
  });

  const runs = useQuery({
    queryKey: ["experiment-runs", experimentId, PAGE_SIZE, offset],
    queryFn: () => api.listExperimentRuns(experimentId, PAGE_SIZE, offset),
    enabled: Boolean(experimentId),
  });

  const startRunMutation = useMutation({
    mutationFn: () => api.startRun(experimentId),
    onSuccess: (run) => {
      setLatestCreatedRun(run);
      queryClient.invalidateQueries({
        queryKey: ["experiment-runs", experimentId],
      });
      queryClient.invalidateQueries({ queryKey: ["experiments"] });
      queryClient.invalidateQueries({ queryKey: ["runs"] });
    },
  });

  if (experiment.isLoading) {
    return (
      <div className="text-xs text-slate-400">Loading experiment details...</div>
    );
  }

  if (experiment.isError) {
    return <ErrorBanner message={(experiment.error as Error).message} />;
  }

  if (!experiment.data) {
    return (
      <EmptyState
        title="Experiment not found"
        description="The requested experiment could not be loaded."
      />
    );
  }

  const exp = experiment.data;
  const totalRuns = runs.data?.total ?? 0;
  const hasPrev = offset > 0;
  const hasNext = offset + PAGE_SIZE < totalRuns;

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between gap-4">
        <div>
          <Link
            to="/experiments"
            className="inline-flex items-center gap-1 text-xs text-slate-400 hover:text-slate-200 mb-2"
          >
            <ArrowLeft className="w-3.5 h-3.5" />
            Back to Experiments
          </Link>
          <h1 className="text-lg font-semibold text-slate-100">{exp.name}</h1>
          <div className="flex items-center gap-3 text-xs text-slate-400 mt-1 font-mono">
            <span>ID: {exp.id}</span>
            <span>•</span>
            <span>{exp.workload_type}</span>
            <span>•</span>
            <span>Created {new Date(exp.created_at).toLocaleString()}</span>
          </div>
        </div>

        <button
          type="button"
          disabled={startRunMutation.isPending}
          onClick={() => startRunMutation.mutate()}
          className="inline-flex items-center gap-1.5 px-3.5 py-2 text-xs font-medium rounded bg-amber-500 text-slate-950 hover:bg-amber-400 disabled:opacity-50 shrink-0"
        >
          <Play className="w-3.5 h-3.5" />
          {startRunMutation.isPending ? "Executing Run..." : "Start Run"}
        </button>
      </div>

      {startRunMutation.isError && (
        <ErrorBanner
          title={
            startRunMutation.error instanceof ApiError &&
            startRunMutation.error.status === 409
              ? "Another run is already in progress (HTTP 409)"
              : "Run execution failed"
          }
          message={
            startRunMutation.error instanceof ApiError
              ? startRunMutation.error.detail
              : (startRunMutation.error as Error).message
          }
        />
      )}

      {latestCreatedRun && (
        <div className="border border-emerald-800/60 bg-emerald-950/20 rounded p-3.5 flex items-center justify-between text-xs">
          <div className="space-y-0.5">
            <div className="text-emerald-200 font-medium">
              Run executed synchronously
            </div>
            <div className="font-mono text-slate-300">
              Run ID: {latestCreatedRun.id} • Status: {latestCreatedRun.status}
              {latestCreatedRun.passed !== null
                ? ` • ${latestCreatedRun.passed ? "PASSED" : "FAILED"}`
                : ""}
            </div>
          </div>
          <Link
            to={`/runs/${latestCreatedRun.id}`}
            className="px-2.5 py-1 rounded bg-[#14171d] border border-[#1e232c] text-amber-400 hover:underline font-mono"
          >
            Inspect Run →
          </Link>
        </div>
      )}

      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <div className="border border-[#1e232c] bg-[#14171d] rounded p-4">
          <div className="text-xs font-medium text-slate-300 mb-2">
            Workload Configuration
          </div>
          <pre className="text-[11px] font-mono text-slate-400 overflow-x-auto">
            {JSON.stringify(exp.workload_config, null, 2)}
          </pre>
        </div>
        <div className="border border-[#1e232c] bg-[#14171d] rounded p-4">
          <div className="text-xs font-medium text-slate-300 mb-2">
            Fault Configuration
          </div>
          <pre className="text-[11px] font-mono text-slate-400 overflow-x-auto">
            {JSON.stringify(exp.fault_config, null, 2)}
          </pre>
        </div>
        <div className="border border-[#1e232c] bg-[#14171d] rounded p-4">
          <div className="text-xs font-medium text-slate-300 mb-2">
            Assertions Configuration
          </div>
          <pre className="text-[11px] font-mono text-slate-400 overflow-x-auto">
            {JSON.stringify(exp.assertions_config, null, 2)}
          </pre>
        </div>
      </div>

      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-medium text-slate-200">Run History</h2>
          {runs.data && (
            <div className="flex items-center gap-3 text-xs font-mono text-slate-400">
              <span>Total: {runs.data.total}</span>
              <span className="text-emerald-400">
                Passed: {runs.data.passed_count}
              </span>
              <span className="text-rose-400">
                Failed: {runs.data.failed_count}
              </span>
            </div>
          )}
        </div>

        {runs.isError && <ErrorBanner message={(runs.error as Error).message} />}

        {runs.isLoading ? (
          <div className="border border-[#1e232c] bg-[#14171d] rounded p-6 text-xs text-slate-400">
            Loading run history...
          </div>
        ) : !runs.data?.items.length ? (
          <EmptyState
            title="No runs yet"
            description="Click Start Run above to execute this experiment against the simulator."
          />
        ) : (
          <>
            <div className="border border-[#1e232c] bg-[#14171d] rounded overflow-hidden">
              <table className="w-full text-left text-xs">
                <thead className="bg-[#101318] text-slate-400 border-b border-[#1e232c]">
                  <tr>
                    <th className="px-4 py-2.5 font-medium">Run ID</th>
                    <th className="px-4 py-2.5 font-medium">Status</th>
                    <th className="px-4 py-2.5 font-medium">Assertions</th>
                    <th className="px-4 py-2.5 font-medium">Started</th>
                    <th className="px-4 py-2.5 font-medium">Finished</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#1e232c]">
                  {runs.data.items.map((run) => (
                    <tr key={run.id} className="hover:bg-[#191d25]">
                      <td className="px-4 py-2.5 font-mono">
                        <Link
                          to={`/runs/${run.id}`}
                          className="text-amber-400 hover:underline"
                        >
                          {run.id}
                        </Link>
                      </td>
                      <td className="px-4 py-2.5">
                        <StatusBadge status={run.status} />
                      </td>
                      <td className="px-4 py-2.5">
                        {run.passed === null ? (
                          <span className="text-slate-500 font-mono">—</span>
                        ) : (
                          <StatusBadge status={run.passed ? "PASSED" : "FAILED"} />
                        )}
                      </td>
                      <td className="px-4 py-2.5 font-mono text-slate-400">
                        {new Date(run.started_at).toLocaleString()}
                      </td>
                      <td className="px-4 py-2.5 font-mono text-slate-400">
                        {run.finished_at
                          ? new Date(run.finished_at).toLocaleString()
                          : "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="flex items-center justify-between text-xs text-slate-400">
              <span className="font-mono">
                Showing {offset + 1}–{Math.min(offset + PAGE_SIZE, totalRuns)} of{" "}
                {totalRuns}
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  disabled={!hasPrev}
                  onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
                  className="inline-flex items-center gap-1 px-2.5 py-1 rounded border border-[#1e232c] bg-[#14171d] hover:bg-[#1c212b] disabled:opacity-40 disabled:pointer-events-none"
                >
                  <ChevronLeft className="w-3.5 h-3.5" />
                  Prev
                </button>
                <button
                  type="button"
                  disabled={!hasNext}
                  onClick={() => setOffset(offset + PAGE_SIZE)}
                  className="inline-flex items-center gap-1 px-2.5 py-1 rounded border border-[#1e232c] bg-[#14171d] hover:bg-[#1c212b] disabled:opacity-40 disabled:pointer-events-none"
                >
                  Next
                  <ChevronRight className="w-3.5 h-3.5" />
                </button>
              </div>
            </div>
          </>
        )}
      </section>
    </div>
  );
}
