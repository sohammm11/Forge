import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { KeyRound, ShieldAlert } from "lucide-react";
import { api, getOperatorToken, setOperatorToken } from "../api/client";
import type { ApprovalAction, EffectResponse } from "../types/api";
import { ErrorBanner } from "./ErrorBanner";

export function OperatorDecisionsPanel({
  runId,
  effects,
}: {
  runId: string;
  effects: EffectResponse[];
}) {
  const queryClient = useQueryClient();
  const [tokenInput, setTokenInput] = useState("");
  const [hasToken, setHasToken] = useState(() => Boolean(getOperatorToken()));
  const [selectedEffectId, setSelectedEffectId] = useState<string>(
    () => effects[0]?.id ?? ""
  );
  const [action, setAction] = useState<ApprovalAction>("approve_skip");
  const [expectedHash, setExpectedHash] = useState("");
  const [reason, setReason] = useState("");
  const [confirming, setConfirming] = useState(false);
  const [revokingApprovalId, setRevokingApprovalId] = useState<string | null>(null);
  const [revokeSuccess, setRevokeSuccess] = useState<string | null>(null);

  const selectedEffect = effects.find((e) => e.id === selectedEffectId) ?? effects[0];
  const activeEffectId = selectedEffect?.id ?? "";

  const approvalsQuery = useQuery({
    queryKey: ["effect-approvals", runId, activeEffectId],
    queryFn: () => api.listApprovals(runId, activeEffectId),
    enabled: Boolean(runId && activeEffectId && hasToken),
    retry: false,
  });

  const authQuery = useQuery({
    queryKey: ["effect-authoritative-approval", runId, activeEffectId],
    queryFn: () => api.getAuthoritativeApproval(runId, activeEffectId),
    enabled: Boolean(runId && activeEffectId && hasToken),
    retry: false,
  });

  const createMutation = useMutation({
    mutationFn: () => {
      if (!selectedEffect) {
        throw new Error("No effect selected.");
      }
      return api.createApproval(runId, selectedEffect.id, {
        logical_operation_id: selectedEffect.logical_operation_id,
        action,
        expected_request_hash: action === "approve_retry" ? expectedHash.trim() : null,
        reason: reason.trim(),
      });
    },
    onSuccess: () => {
      setConfirming(false);
      setReason("");
      queryClient.invalidateQueries({
        queryKey: ["effect-approvals", runId, activeEffectId],
      });
      queryClient.invalidateQueries({
        queryKey: ["effect-authoritative-approval", runId, activeEffectId],
      });
    },
  });

  const revokeMutation = useMutation({
    mutationFn: (approvalId: string) =>
      api.revokeApproval(runId, activeEffectId, approvalId, {
        reason: "Revoked via FORGE Run Inspector",
      }),
    onSuccess: (_data, approvalId) => {
      setRevokingApprovalId(null);
      setRevokeSuccess(`Revoked approval ${approvalId.slice(0, 8)}...`);
      queryClient.invalidateQueries({
        queryKey: ["effect-approvals", runId, activeEffectId],
      });
      queryClient.invalidateQueries({
        queryKey: ["effect-authoritative-approval", runId, activeEffectId],
      });
    },
  });

  const handleSaveToken = () => {
    setOperatorToken(tokenInput);
    setHasToken(Boolean(tokenInput.trim()));
    setTokenInput("");
  };

  const handleClearToken = () => {
    setOperatorToken(null);
    setHasToken(false);
  };

  return (
    <div className="border border-[#1b2029] bg-[#0e1116] rounded overflow-hidden">
      <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 border-b border-[#1b2029] bg-[#12161d]">
        <div>
          <h2 className="text-xs font-mono uppercase tracking-wider text-slate-200">
            Operator Decisions (Alpha 2.4)
          </h2>
          <p className="text-[11px] text-slate-400 mt-0.5">
            Durable, append-only operator decisions. Recording a decision does not execute retries or resume workloads.
          </p>
        </div>

        <div className="flex items-center gap-2">
          {hasToken ? (
            <button
              type="button"
              onClick={handleClearToken}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-mono rounded border border-[#252c38] bg-[#0e1116] text-slate-300 hover:bg-[#181d26]"
            >
              <KeyRound className="w-3 h-3 text-emerald-400" />
              Token Set (Clear)
            </button>
          ) : (
            <div className="flex items-center gap-1.5">
              <input
                type="password"
                value={tokenInput}
                onChange={(e) => setTokenInput(e.target.value)}
                placeholder="FORGE_OPERATOR_TOKEN"
                className="px-2.5 py-1 text-xs font-mono rounded bg-[#090b0f] border border-[#252c38] text-slate-200 w-44"
              />
              <button
                type="button"
                onClick={handleSaveToken}
                disabled={!tokenInput.trim()}
                className="px-2.5 py-1 text-xs font-mono rounded bg-blue-600 hover:bg-blue-500 text-white disabled:opacity-40"
              >
                Authenticate
              </button>
            </div>
          )}
        </div>
      </div>

      {effects.length === 0 ? (
        <div className="p-4 text-xs text-slate-500">
          No effects recorded for this run.
        </div>
      ) : !hasToken ? (
        <div className="p-4 text-xs text-slate-400 flex items-center gap-2">
          <ShieldAlert className="w-4 h-4 text-amber-400 shrink-0" />
          Enter `FORGE_OPERATOR_TOKEN` above to inspect or record operator decisions.
        </div>
      ) : (
        <div className="p-4 space-y-4">
          <div className="flex flex-wrap items-center gap-3 text-xs">
            <label className="font-mono text-slate-400">Effect:</label>
            <select
              value={activeEffectId}
              onChange={(e) => setSelectedEffectId(e.target.value)}
              className="px-2.5 py-1 rounded bg-[#090b0f] border border-[#252c38] font-mono text-slate-200"
            >
              {effects.map((eff) => (
                <option key={eff.id} value={eff.id}>
                  {eff.id.slice(0, 8)}... | attempt #{eff.attempt} | {eff.status}
                </option>
              ))}
            </select>
            {authQuery.data && (
              <span className="px-2 py-0.5 rounded bg-blue-500/10 border border-blue-500/30 text-blue-400 font-mono text-[11px]">
                Authoritative: {authQuery.data.action}
              </span>
            )}
          </div>

          {(approvalsQuery.isError || createMutation.isError || revokeMutation.isError) && (
            <ErrorBanner
              message={
                (approvalsQuery.error as Error)?.message ||
                (createMutation.error as Error)?.message ||
                (revokeMutation.error as Error)?.message ||
                "Approval request failed."
              }
            />
          )}

          {revokeSuccess && (
            <div className="p-2.5 rounded bg-emerald-500/10 border border-emerald-500/30 text-xs font-mono text-emerald-300">
              {revokeSuccess}
            </div>
          )}

          {approvalsQuery.data && approvalsQuery.data.length > 0 && (
            <div className="border border-[#1b2029] rounded divide-y divide-[#1b2029]">
              {approvalsQuery.data.map((app) => {
                const isAuth = authQuery.data?.id === app.id;
                const isRevokingThis = revokingApprovalId === app.id;
                return (
                  <div key={app.id} className="p-2.5 text-xs space-y-2">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="space-y-1">
                        <div className="flex items-center gap-2 font-mono">
                          <span className="text-slate-200 font-medium">
                            {app.action}
                          </span>
                          {isAuth && (
                            <span className="text-[10px] px-1.5 py-0.5 rounded bg-emerald-500/10 text-emerald-400 border border-emerald-500/30">
                              AUTHORITATIVE
                            </span>
                          )}
                          <span className="text-slate-500">by {app.actor_id}</span>
                        </div>
                        <div className="text-slate-300">{app.reason}</div>
                        <div className="text-[11px] font-mono text-slate-500">
                          expires: {new Date(app.expires_at).toLocaleString()}
                        </div>
                      </div>
                      {isAuth && !isRevokingThis && (
                        <button
                          type="button"
                          onClick={() => {
                            setRevokeSuccess(null);
                            setRevokingApprovalId(app.id);
                          }}
                          disabled={revokeMutation.isPending}
                          className="px-2.5 py-1 text-xs font-mono rounded border border-rose-500/40 text-rose-400 hover:bg-rose-500/10 disabled:opacity-40"
                        >
                          Revoke
                        </button>
                      )}
                    </div>

                    {isRevokingThis && (
                      <div className="p-2.5 rounded border border-rose-500/30 bg-rose-500/5 space-y-2">
                        <div className="text-rose-200">
                          Confirm revoking approval <span className="font-mono">{app.id}</span> for effect{" "}
                          <span className="font-mono">{app.effect_id.slice(0, 8)}...</span> (op{" "}
                          <span className="font-mono">{app.logical_operation_id.slice(0, 8)}...</span>).
                          Revocation records a durable lifecycle decision and cannot be silently undone.
                        </div>
                        <div className="text-[11px] text-slate-400">
                          Original reason: {app.reason}
                        </div>
                        <div className="flex items-center gap-2">
                          <button
                            type="button"
                            onClick={() => revokeMutation.mutate(app.id)}
                            disabled={revokeMutation.isPending}
                            className="px-3 py-1 rounded bg-rose-600 hover:bg-rose-500 text-white font-mono disabled:opacity-40"
                          >
                            {revokeMutation.isPending ? "Revoking..." : "Confirm Revoke"}
                          </button>
                          <button
                            type="button"
                            onClick={() => setRevokingApprovalId(null)}
                            disabled={revokeMutation.isPending}
                            className="px-3 py-1 rounded border border-[#252c38] text-slate-300 font-mono disabled:opacity-40"
                          >
                            Cancel
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}

          <div className="border-t border-[#1b2029] pt-3 space-y-2.5">
            <div className="text-[11px] font-mono uppercase text-slate-400">
              Record New Decision
            </div>
            <div className="grid grid-cols-1 md:grid-cols-3 gap-2.5 text-xs">
              <select
                value={action}
                onChange={(e) => setAction(e.target.value as ApprovalAction)}
                className="px-2.5 py-1.5 rounded bg-[#090b0f] border border-[#252c38] font-mono text-slate-200"
              >
                <option value="approve_skip">approve_skip</option>
                <option value="approve_retry">approve_retry</option>
                <option value="reject">reject</option>
              </select>
              <input
                type="text"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                placeholder="Reason (required)"
                className="px-2.5 py-1.5 rounded bg-[#090b0f] border border-[#252c38] text-slate-200 md:col-span-2"
              />
            </div>
            {action === "approve_retry" && (
              <input
                type="text"
                value={expectedHash}
                onChange={(e) => setExpectedHash(e.target.value)}
                placeholder="Expected SHA-256 request hash (64 lowercase hex)"
                className="w-full px-2.5 py-1.5 rounded bg-[#090b0f] border border-[#252c38] font-mono text-xs text-slate-200"
              />
            )}

            {!confirming ? (
              <button
                type="button"
                disabled={!reason.trim()}
                onClick={() => setConfirming(true)}
                className="px-3 py-1.5 text-xs font-mono rounded bg-blue-600 hover:bg-blue-500 text-white disabled:opacity-40"
              >
                Review &amp; Record Decision
              </button>
            ) : (
              <div className="p-3 rounded border border-amber-500/30 bg-amber-500/5 text-xs space-y-2">
                <p className="text-amber-200">
                  Confirm recording immutable <span className="font-mono">{action}</span> decision.
                  This does not execute retries or resume the run.
                </p>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => createMutation.mutate()}
                    disabled={createMutation.isPending}
                    className="px-3 py-1 rounded bg-blue-600 hover:bg-blue-500 text-white font-mono"
                  >
                    {createMutation.isPending ? "Recording..." : "Confirm"}
                  </button>
                  <button
                    type="button"
                    onClick={() => setConfirming(false)}
                    className="px-3 py-1 rounded border border-[#252c38] text-slate-300 font-mono"
                  >
                    Cancel
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
