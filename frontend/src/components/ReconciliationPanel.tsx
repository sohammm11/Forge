import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, ChevronRight, RefreshCw } from "lucide-react";
import { api } from "../api/client";
import type { ReconciliationClassification } from "../types/api";
import { ErrorBanner } from "./ErrorBanner";

function classificationBadge(classification: ReconciliationClassification) {
  const styles: Record<ReconciliationClassification, string> = {
    confirmed_applied: "bg-emerald-500/10 text-emerald-400 border-emerald-500/30",
    confirmed_not_applied: "bg-blue-500/10 text-blue-400 border-blue-500/30",
    ambiguous: "bg-amber-500/10 text-amber-400 border-amber-500/30",
    conflicting_evidence: "bg-rose-500/10 text-rose-400 border-rose-500/30",
    unable_to_inspect: "bg-slate-500/10 text-slate-400 border-slate-500/30",
  };
  return (
    <span
      className={`inline-block px-2 py-0.5 text-[11px] font-mono rounded border ${styles[classification]}`}
    >
      {classification}
    </span>
  );
}

export function ReconciliationPanel({ runId }: { runId: string }) {
  const queryClient = useQueryClient();
  const [expandedId, setExpandedId] = useState<string | null>(null);

  const recQuery = useQuery({
    queryKey: ["run-reconciliations", runId],
    queryFn: () => api.listRunReconciliations(runId),
    enabled: Boolean(runId),
  });

  const reconcileMutation = useMutation({
    mutationFn: () => api.reconcileRun(runId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["run-reconciliations", runId] });
      queryClient.invalidateQueries({ queryKey: ["run", runId] });
    },
  });

  const items = recQuery.data?.items ?? [];

  return (
    <div className="border border-[#1b2029] bg-[#0e1116] rounded overflow-hidden">
      <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 border-b border-[#1b2029] bg-[#12161d]">
        <div>
          <h2 className="text-xs font-mono uppercase tracking-wider text-slate-200">
            Reconciliation Evidence
          </h2>
          <p className="text-[11px] text-slate-400 mt-0.5">
            Append-only external inspection history. Missing simulator evidence never proves non-application.
          </p>
        </div>
        <button
          type="button"
          onClick={() => reconcileMutation.mutate()}
          disabled={reconcileMutation.isPending}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-mono rounded bg-blue-600 hover:bg-blue-500 text-white disabled:opacity-50 transition-colors"
        >
          <RefreshCw
            className={`w-3.5 h-3.5 ${reconcileMutation.isPending ? "animate-spin" : ""}`}
          />
          {reconcileMutation.isPending ? "Reconciling..." : "Run Reconciliation"}
        </button>
      </div>

      {reconcileMutation.isError && (
        <div className="p-3 border-b border-[#1b2029]">
          <ErrorBanner
            message={
              reconcileMutation.error instanceof Error
                ? reconcileMutation.error.message
                : "Reconciliation failed."
            }
          />
        </div>
      )}

      {recQuery.isError && (
        <div className="p-3">
          <ErrorBanner
            message={
              recQuery.error instanceof Error
                ? recQuery.error.message
                : "Failed to load reconciliation history."
            }
          />
        </div>
      )}

      {recQuery.isLoading ? (
        <div className="p-4 text-xs font-mono text-slate-400">
          Loading reconciliation history...
        </div>
      ) : items.length === 0 ? (
        <div className="p-4 text-xs text-slate-500">
          No reconciliation records persisted for this run.
        </div>
      ) : (
        <div className="divide-y divide-[#1b2029]">
          {items.map((rec) => {
            const isOpen = expandedId === rec.id;
            return (
              <div key={rec.id} className="p-3 text-xs space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => setExpandedId(isOpen ? null : rec.id)}
                      className="text-slate-400 hover:text-slate-200"
                    >
                      {isOpen ? (
                        <ChevronDown className="w-3.5 h-3.5" />
                      ) : (
                        <ChevronRight className="w-3.5 h-3.5" />
                      )}
                    </button>
                    {classificationBadge(rec.classification)}
                    <span className="font-mono text-slate-400">
                      attempt #{rec.attempt_num}
                    </span>
                    <span className="font-mono text-slate-500">
                      rule v{rec.decision_rule_version}
                    </span>
                  </div>
                  <span className="font-mono text-[11px] text-slate-400">
                    {new Date(rec.inspected_at).toLocaleString()}
                  </span>
                </div>

                <div className="pl-5 text-slate-300">{rec.reason}</div>

                <div className="pl-5 flex flex-wrap gap-4 text-[11px] font-mono text-slate-500">
                  <span>effect: {rec.effect_id.slice(0, 8)}...</span>
                  <span>op: {rec.logical_operation_id.slice(0, 8)}...</span>
                  <span>
                    inspector: {rec.inspector_used}@{rec.inspector_version}
                  </span>
                  {rec.observed_resource_id && (
                    <span className="text-emerald-400">
                      resource: {rec.observed_resource_id}
                    </span>
                  )}
                </div>

                {isOpen && (
                  <pre className="ml-5 p-2.5 rounded bg-[#090b0f] border border-[#1b2029] text-[11px] font-mono text-slate-300 overflow-x-auto">
                    {JSON.stringify(rec.evidence_observed, null, 2)}
                  </pre>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
