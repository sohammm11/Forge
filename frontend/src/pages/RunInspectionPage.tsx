import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  AlertCircle,
  ArrowLeft,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  XCircle,
} from "lucide-react";
import { Link, useParams } from "react-router-dom";
import { api } from "../api/client";
import { EmptyState } from "../components/EmptyState";
import { ErrorBanner } from "../components/ErrorBanner";
import { OperatorDecisionsPanel } from "../components/OperatorDecisionsPanel";
import { ReconciliationPanel } from "../components/ReconciliationPanel";
import { StatusBadge } from "../components/StatusBadge";
import type { EffectResponse } from "../types/api";

export function RunInspectionPage() {
  const { runId = "" } = useParams<{ runId: string }>();
  const [expandedEventSeq, setExpandedEventSeq] = useState<number | null>(null);

  const runQuery = useQuery({
    queryKey: ["run", runId],
    queryFn: () => api.getRun(runId),
    enabled: Boolean(runId),
  });

  const experimentId = runQuery.data?.experiment_id ?? "";
  const experimentQuery = useQuery({
    queryKey: ["experiment", experimentId],
    queryFn: () => api.getExperiment(experimentId),
    enabled: Boolean(experimentId),
  });

  const eventsQuery = useQuery({
    queryKey: ["run-events", runId],
    queryFn: () => api.getRunEvents(runId),
    enabled: Boolean(runId),
  });

  const effectsQuery = useQuery({
    queryKey: ["run-effects", runId],
    queryFn: () => api.getRunEffects(runId),
    enabled: Boolean(runId),
  });

  const assertionsQuery = useQuery({
    queryKey: ["run-assertions", runId],
    queryFn: () => api.getRunAssertions(runId),
    enabled: Boolean(runId),
  });

  const effects = effectsQuery.data ?? [];
  const groupedEffects = useMemo(() => {
    const groups = new Map<string, EffectResponse[]>();
    for (const eff of effects) {
      const list = groups.get(eff.logical_operation_id) ?? [];
      list.push(eff);
      groups.set(eff.logical_operation_id, list);
    }
    for (const list of groups.values()) {
      list.sort((a, b) => a.attempt - b.attempt);
    }
    return Array.from(groups.entries());
  }, [effects]);

  if (runQuery.isLoading) {
    return (
      <div className="text-xs font-mono text-slate-400">
        Loading run inspection...
      </div>
    );
  }

  if (runQuery.isError) {
    return <ErrorBanner message={(runQuery.error as Error).message} />;
  }

  if (!runQuery.data) {
    return (
      <EmptyState
        title="Run not found"
        description="The requested run could not be loaded."
      />
    );
  }

  const run = runQuery.data;
  const events = eventsQuery.data ?? [];
  const assertions = assertionsQuery.data ?? [];
  const hasUnknownEffects = effects.some((e) => e.status === "UNKNOWN");

  return (
    <div className="space-y-5">
      {/* 1. Run Overview */}
      <div className="border border-[#1b2029] bg-[#0e1116] rounded p-4 space-y-3">
        <Link
          to={`/experiments/${run.experiment_id}`}
          className="inline-flex items-center gap-1 text-xs text-slate-400 hover:text-slate-200"
        >
          <ArrowLeft className="w-3.5 h-3.5" />
          Back to {experimentQuery.data?.name ?? "Experiment"}
        </Link>

        <div className="flex flex-wrap items-center justify-between gap-4">
          <div>
            <h1 className="text-base font-semibold text-slate-100">
              Run Inspector
            </h1>
            <div className="text-xs font-mono text-slate-400 mt-0.5">
              run_id: {run.id}
            </div>
          </div>
          <div className="flex items-center gap-2">
            <span className="text-[11px] font-mono text-slate-500">EXECUTION:</span>
            <StatusBadge status={run.status} />
            <span className="text-[11px] font-mono text-slate-500 ml-2">
              CORRECTNESS:
            </span>
            {run.passed === null ? (
              <span className="text-xs font-mono text-slate-500">N/A</span>
            ) : (
              <StatusBadge status={run.passed ? "PASSED" : "FAILED"} />
            )}
          </div>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-3 pt-2 border-t border-[#1b2029] text-xs font-mono">
          <div>
            <span className="text-slate-500">Experiment: </span>
            <Link
              to={`/experiments/${run.experiment_id}`}
              className="text-blue-400 hover:underline"
            >
              {experimentQuery.data?.name ?? run.experiment_id.slice(0, 8) + "..."}
            </Link>
          </div>
          <div>
            <span className="text-slate-500">Started: </span>
            <span className="text-slate-300">
              {new Date(run.started_at).toLocaleString()}
            </span>
          </div>
          <div>
            <span className="text-slate-500">Finished: </span>
            <span className="text-slate-300">
              {run.finished_at ? new Date(run.finished_at).toLocaleString() : "—"}
            </span>
          </div>
          <div>
            <span className="text-slate-500">Worker ID: </span>
            <span className="text-slate-300">
              {run.worker_id ? run.worker_id : "not assigned"}
            </span>
          </div>
          <div>
            <span className="text-slate-500">Lease Gen: </span>
            <span className="text-slate-300">
              {run.lease_generation ?? "not assigned"}
            </span>
          </div>
          <div>
            <span className="text-slate-500">Lease Expires: </span>
            <span className="text-slate-300">
              {run.lease_expires_at
                ? new Date(run.lease_expires_at).toLocaleString()
                : "not assigned"}
            </span>
          </div>
        </div>

        {run.error_message && (
          <div className="p-2.5 rounded bg-rose-500/10 border border-rose-500/30 text-xs font-mono text-rose-300">
            {run.error_message}
          </div>
        )}

        {hasUnknownEffects && (
          <div className="p-2.5 rounded bg-amber-500/10 border border-amber-500/30 text-xs text-amber-200 flex items-center gap-2">
            <AlertCircle className="w-4 h-4 text-amber-400 shrink-0" />
            This run contains UNKNOWN effects. Observed workload outcome is uncertain; inspect Reconciliation Evidence below.
          </div>
        )}
      </div>

      {/* 2. Correctness Evidence */}
      <div className="border border-[#1b2029] bg-[#0e1116] rounded overflow-hidden">
        <div className="px-4 py-2.5 border-b border-[#1b2029] bg-[#12161d]">
          <h2 className="text-xs font-mono uppercase tracking-wider text-slate-200">
            Correctness Evidence ({assertions.length})
          </h2>
        </div>
        {assertions.length === 0 ? (
          <div className="p-4 text-xs text-slate-500">
            No assertion results persisted for this run.
          </div>
        ) : (
          <div className="divide-y divide-[#1b2029]">
            {assertions.map((a) => (
              <div key={a.id} className="p-3 text-xs space-y-2">
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2 font-mono">
                    {a.passed ? (
                      <CheckCircle2 className="w-4 h-4 text-emerald-400" />
                    ) : (
                      <XCircle className="w-4 h-4 text-rose-400" />
                    )}
                    <span className="text-slate-200 font-medium">
                      {a.assertion_name}
                    </span>
                  </div>
                  <StatusBadge status={a.passed ? "PASSED" : "FAILED"} />
                </div>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-2 font-mono text-[11px]">
                  <div className="p-2 rounded bg-[#090b0f] border border-[#1b2029]">
                    <div className="text-slate-500 mb-1">EXPECTED</div>
                    <pre className="text-slate-300 overflow-x-auto">
                      {JSON.stringify(a.expected, null, 2)}
                    </pre>
                  </div>
                  <div className="p-2 rounded bg-[#090b0f] border border-[#1b2029]">
                    <div className="text-slate-500 mb-1">ACTUAL</div>
                    <pre className="text-slate-300 overflow-x-auto">
                      {JSON.stringify(a.actual, null, 2)}
                    </pre>
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* 3. Effect Journal (grouped by logical_operation_id) */}
      <div className="border border-[#1b2029] bg-[#0e1116] rounded overflow-hidden">
        <div className="px-4 py-2.5 border-b border-[#1b2029] bg-[#12161d]">
          <h2 className="text-xs font-mono uppercase tracking-wider text-slate-200">
            Effect Journal ({effects.length} attempts across {groupedEffects.length} logical operations)
          </h2>
        </div>
        {groupedEffects.length === 0 ? (
          <div className="p-4 text-xs text-slate-500">
            No side-effect records for this run.
          </div>
        ) : (
          <div className="divide-y divide-[#1b2029]">
            {groupedEffects.map(([logicalOpId, attempts]) => (
              <div key={logicalOpId} className="p-3 space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs font-mono">
                  <span className="text-blue-400">
                    logical_operation_id: {logicalOpId}
                  </span>
                  <span className="text-slate-500">
                    {attempts.length} attempt{attempts.length === 1 ? "" : "s"}
                  </span>
                </div>
                <div className="space-y-1.5 pl-3 border-l border-[#252c38]">
                  {attempts.map((eff) => (
                    <div
                      key={eff.id}
                      className="p-2.5 rounded bg-[#090b0f] border border-[#1b2029] text-xs space-y-1"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2 font-mono">
                          <span className="text-slate-300">
                            attempt #{eff.attempt}
                          </span>
                          <StatusBadge status={eff.status} />
                          <span className="text-slate-500">{eff.operation}</span>
                        </div>
                        <span className="font-mono text-[11px] text-slate-500">
                          {new Date(eff.created_at).toLocaleString()}
                        </span>
                      </div>
                      <div className="flex flex-wrap gap-4 text-[11px] font-mono text-slate-400">
                        <span>effect_id: {eff.id.slice(0, 8)}...</span>
                        {eff.idempotency_key && (
                          <span>idempotency_key: {eff.idempotency_key}</span>
                        )}
                        <span>
                          request_hash: {eff.request_hash ?? "unavailable"}
                        </span>
                        {eff.external_resource_id && (
                          <span className="text-emerald-400">
                            external_resource_id: {eff.external_resource_id}
                          </span>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* 4. Reconciliation Evidence */}
      <ReconciliationPanel runId={run.id} />

      {/* 5. Operator Decisions */}
      <OperatorDecisionsPanel runId={run.id} effects={effects} />

      {/* 6. Event Journal */}
      <div className="border border-[#1b2029] bg-[#0e1116] rounded overflow-hidden">
        <div className="px-4 py-2.5 border-b border-[#1b2029] bg-[#12161d]">
          <h2 className="text-xs font-mono uppercase tracking-wider text-slate-200">
            Event Journal ({events.length})
          </h2>
        </div>
        {events.length === 0 ? (
          <div className="p-4 text-xs text-slate-500">No events recorded.</div>
        ) : (
          <div className="divide-y divide-[#1b2029]">
            {events.map((ev) => {
              const isOpen = expandedEventSeq === ev.sequence_num;
              return (
                <div key={ev.id} className="p-2.5 text-xs">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2 font-mono">
                      <button
                        type="button"
                        onClick={() =>
                          setExpandedEventSeq(isOpen ? null : ev.sequence_num)
                        }
                        className="text-slate-400 hover:text-slate-200"
                      >
                        {isOpen ? (
                          <ChevronDown className="w-3.5 h-3.5" />
                        ) : (
                          <ChevronRight className="w-3.5 h-3.5" />
                        )}
                      </button>
                      <span className="text-slate-500">#{ev.sequence_num}</span>
                      <span className="text-slate-200">{ev.event_type}</span>
                    </div>
                    <span className="font-mono text-[11px] text-slate-500">
                      {new Date(ev.created_at).toLocaleString()}
                    </span>
                  </div>
                  {isOpen && (
                    <pre className="mt-2 ml-5 p-2 rounded bg-[#090b0f] border border-[#1b2029] text-[11px] font-mono text-slate-300 overflow-x-auto">
                      {JSON.stringify(ev.payload, null, 2)}
                    </pre>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
