import { useQuery } from "@tanstack/react-query";
import { ChevronLeft, ChevronRight, PlusCircle, Search } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { EmptyState } from "../components/EmptyState";
import { ErrorBanner } from "../components/ErrorBanner";
import { StatusBadge } from "../components/StatusBadge";

const PAGE_SIZE = 20;

export function ExperimentsPage() {
  const [offset, setOffset] = useState(0);
  const [search, setSearch] = useState("");

  const { data, isLoading, isError, error } = useQuery({
    queryKey: ["experiments", PAGE_SIZE, offset],
    queryFn: () => api.listExperiments(PAGE_SIZE, offset),
  });

  const filteredItems = (data?.items ?? []).filter((exp) => {
    const q = search.trim().toLowerCase();
    if (!q) return true;
    return (
      exp.name.toLowerCase().includes(q) ||
      exp.workload_type.toLowerCase().includes(q)
    );
  });

  const total = data?.total ?? 0;
  const hasPrev = offset > 0;
  const hasNext = offset + PAGE_SIZE < total;

  return (
    <div className="space-y-5">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-lg font-semibold text-slate-100">Experiments</h1>
          <p className="text-xs text-slate-400 mt-0.5">
            Persisted experiment configurations and execution summaries.
          </p>
        </div>
        <Link
          to="/experiments/new"
          className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded bg-amber-500 text-slate-950 hover:bg-amber-400 transition-colors"
        >
          <PlusCircle className="w-3.5 h-3.5" />
          Create Experiment
        </Link>
      </div>

      <div className="flex items-center justify-between gap-4">
        <div className="relative flex-1 max-w-sm">
          <Search className="w-3.5 h-3.5 text-slate-500 absolute left-3 top-1/2 -translate-y-1/2" />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Filter current page by name or workload..."
            className="w-full pl-8 pr-3 py-1.5 text-xs bg-[#14171d] border border-[#1e232c] rounded text-slate-200 placeholder:text-slate-500 focus:outline-none focus:border-amber-500/60"
          />
        </div>
        <div className="text-xs text-slate-400 font-mono">
          Total: {total}
        </div>
      </div>

      {isError && <ErrorBanner message={(error as Error).message} />}

      {isLoading ? (
        <div className="border border-[#1e232c] bg-[#14171d] rounded p-6 text-xs text-slate-400">
          Loading experiments...
        </div>
      ) : !data?.items.length ? (
        <EmptyState
          title="No experiments found"
          description="Create your first experiment to test scripted or LLM agent side-effect correctness."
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
        <>
          <div className="border border-[#1e232c] bg-[#14171d] rounded overflow-hidden">
            <table className="w-full text-left text-xs">
              <thead className="bg-[#101318] text-slate-400 border-b border-[#1e232c]">
                <tr>
                  <th className="px-4 py-2.5 font-medium">Name</th>
                  <th className="px-4 py-2.5 font-medium">Workload Type</th>
                  <th className="px-4 py-2.5 font-medium">Created</th>
                  <th className="px-4 py-2.5 font-medium">Runs</th>
                  <th className="px-4 py-2.5 font-medium">Latest Status</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#1e232c]">
                {filteredItems.map((exp) => (
                  <tr key={exp.id} className="hover:bg-[#191d25]">
                    <td className="px-4 py-2.5">
                      <Link
                        to={`/experiments/${exp.id}`}
                        className="text-slate-100 font-medium hover:text-amber-400"
                      >
                        {exp.name}
                      </Link>
                    </td>
                    <td className="px-4 py-2.5 font-mono text-slate-300">
                      {exp.workload_type}
                    </td>
                    <td className="px-4 py-2.5 font-mono text-slate-400">
                      {new Date(exp.created_at).toLocaleString()}
                    </td>
                    <td className="px-4 py-2.5 font-mono text-slate-300">
                      {exp.run_count}
                    </td>
                    <td className="px-4 py-2.5">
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

          <div className="flex items-center justify-between text-xs text-slate-400">
            <span className="font-mono">
              Showing {offset + 1}–{Math.min(offset + PAGE_SIZE, total)} of {total}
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
    </div>
  );
}
