import { useQuery } from "@tanstack/react-query";
import { ArrowRight, PlusCircle } from "lucide-react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { EmptyState } from "../components/EmptyState";
import { ErrorBanner } from "../components/ErrorBanner";
import { StatusBadge } from "../components/StatusBadge";

export function OverviewPage() {
  const experiments = useQuery({
    queryKey: ["experiments", 5, 0],
    queryFn: () => api.listExperiments(5, 0),
  });

  const runs = useQuery({
    queryKey: ["runs", 5, 0],
    queryFn: () => api.listRuns(5, 0),
  });

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-lg font-semibold text-slate-100">Overview</h1>
          <p className="text-xs text-slate-400 mt-0.5">
            Execution summary across persisted FORGE experiments and runs.
          </p>
        </div>
        <Link
          to="/experiments/new"
          className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded bg-amber-500 text-slate-950 hover:bg-amber-400 transition-colors"
        >
          <PlusCircle className="w-3.5 h-3.5" />
          New Experiment
        </Link>
      </div>

      {experiments.isError && (
        <ErrorBanner message={(experiments.error as Error).message} />
      )}
      {runs.isError && <ErrorBanner message={(runs.error as Error).message} />}

      <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
        <div className="border border-[#1e232c] bg-[#14171d] rounded p-4">
          <div className="text-xs text-slate-400">Total Experiments</div>
          <div className="text-2xl font-mono font-semibold text-slate-100 mt-1">
            {experiments.isLoading ? "—" : experiments.data?.total ?? 0}
          </div>
        </div>
        <div className="border border-[#1e232c] bg-[#14171d] rounded p-4">
          <div className="text-xs text-slate-400">Total Runs</div>
          <div className="text-2xl font-mono font-semibold text-slate-100 mt-1">
            {runs.isLoading ? "—" : runs.data?.total ?? 0}
          </div>
        </div>
        <div className="border border-[#1e232c] bg-[#14171d] rounded p-4">
          <div className="text-xs text-slate-400">Passed Runs</div>
          <div className="text-2xl font-mono font-semibold text-emerald-400 mt-1">
            {runs.isLoading ? "—" : runs.data?.passed_count ?? 0}
          </div>
        </div>
        <div className="border border-[#1e232c] bg-[#14171d] rounded p-4">
          <div className="text-xs text-slate-400">Failed Runs</div>
          <div className="text-2xl font-mono font-semibold text-rose-400 mt-1">
            {runs.isLoading ? "—" : runs.data?.failed_count ?? 0}
          </div>
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <section className="space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-medium text-slate-200">Recent Runs</h2>
            <span className="text-xs text-slate-500 font-mono">
              Showing {runs.data?.items.length ?? 0} of {runs.data?.total ?? 0}
            </span>
          </div>

          {runs.isLoading ? (
            <div className="border border-[#1e232c] bg-[#14171d] rounded p-6 text-xs text-slate-400">
              Loading recent runs...
            </div>
          ) : !runs.data?.items.length ? (
            <EmptyState
              title="No runs executed yet"
              description="Create an experiment and start a run to inspect execution events and external effects."
            />
          ) : (
            <div className="border border-[#1e232c] bg-[#14171d] rounded overflow-hidden">
              <table className="w-full text-left text-xs">
                <thead className="bg-[#101318] text-slate-400 border-b border-[#1e232c]">
                  <tr>
                    <th className="px-3 py-2 font-medium">Run ID</th>
                    <th className="px-3 py-2 font-medium">Status</th>
                    <th className="px-3 py-2 font-medium">Result</th>
                    <th className="px-3 py-2 font-medium">Started</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#1e232c]">
                  {runs.data.items.map((run) => (
                    <tr key={run.id} className="hover:bg-[#191d25]">
                      <td className="px-3 py-2 font-mono text-slate-200">
                        <Link
                          to={`/runs/${run.id}`}
                          className="text-amber-400 hover:underline"
                        >
                          {run.id.slice(0, 8)}
                        </Link>
                      </td>
                      <td className="px-3 py-2">
                        <StatusBadge status={run.status} />
                      </td>
                      <td className="px-3 py-2">
                        {run.passed === null ? (
                          <span className="text-slate-500 font-mono">—</span>
                        ) : (
                          <StatusBadge status={run.passed ? "PASSED" : "FAILED"} />
                        )}
                      </td>
                      <td className="px-3 py-2 text-slate-400 font-mono">
                        {new Date(run.started_at).toLocaleString()}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        <section className="space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-medium text-slate-200">
              Recent Experiments
            </h2>
            <Link
              to="/experiments"
              className="inline-flex items-center gap-1 text-xs text-amber-400 hover:underline"
            >
              View all
              <ArrowRight className="w-3 h-3" />
            </Link>
          </div>

          {experiments.isLoading ? (
            <div className="border border-[#1e232c] bg-[#14171d] rounded p-6 text-xs text-slate-400">
              Loading experiments...
            </div>
          ) : !experiments.data?.items.length ? (
            <EmptyState
              title="No experiments yet"
              description="Define a scripted or LLM agent experiment to test side-effect correctness."
              action={
                <Link
                  to="/experiments/new"
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded bg-amber-500 text-slate-950 hover:bg-amber-400"
                >
                  Create Experiment
                </Link>
              }
            />
          ) : (
            <div className="border border-[#1e232c] bg-[#14171d] rounded overflow-hidden">
              <table className="w-full text-left text-xs">
                <thead className="bg-[#101318] text-slate-400 border-b border-[#1e232c]">
                  <tr>
                    <th className="px-3 py-2 font-medium">Name</th>
                    <th className="px-3 py-2 font-medium">Workload</th>
                    <th className="px-3 py-2 font-medium">Runs</th>
                    <th className="px-3 py-2 font-medium">Latest</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#1e232c]">
                  {experiments.data.items.map((exp) => (
                    <tr key={exp.id} className="hover:bg-[#191d25]">
                      <td className="px-3 py-2">
                        <Link
                          to={`/experiments/${exp.id}`}
                          className="text-slate-100 font-medium hover:text-amber-400"
                        >
                          {exp.name}
                        </Link>
                      </td>
                      <td className="px-3 py-2 font-mono text-slate-400">
                        {exp.workload_type}
                      </td>
                      <td className="px-3 py-2 font-mono text-slate-300">
                        {exp.run_count}
                      </td>
                      <td className="px-3 py-2">
                        {exp.latest_run_status ? (
                          <StatusBadge status={exp.latest_run_status} />
                        ) : (
                          <span className="text-slate-500 font-mono">—</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
