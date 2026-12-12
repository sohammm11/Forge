export type WorkloadType = "scripted_create_resource" | "llm_agent";
export type FaultType = "none" | "drop_response_after_success";
export type EffectStatus = "PROPOSED" | "SUBMITTED" | "UNKNOWN" | "CONFIRMED" | "FAILED";
export type RunStatus = "PENDING" | "RUNNING" | "COMPLETED" | "ERROR";

export interface HealthResponse {
  status: string;
  database: string;
}

export interface ScriptedWorkloadConfig {
  retry_limit: number;
  use_idempotency_key: boolean;
  resource_type: string;
  resource_data: Record<string, unknown>;
}

export interface LLMAgentWorkloadConfig {
  task_prompt: string;
  provider: "gemini";
  model: string | null;
  max_steps: number;
  use_idempotency_key: boolean;
  llm_timeout_seconds: number | null;
}

export interface FaultConfig {
  type: FaultType;
  on_attempt: number;
}

export interface AssertionsConfig {
  expected_resource_count: number;
}

export interface CreateExperimentRequest {
  name: string;
  workload_type: WorkloadType;
  workload_config: Partial<ScriptedWorkloadConfig> | Partial<LLMAgentWorkloadConfig>;
  fault_config: FaultConfig;
  assertions_config: AssertionsConfig;
}

export interface ExperimentResponse {
  id: string;
  name: string;
  workload_type: WorkloadType;
  workload_config: Record<string, unknown>;
  fault_config: FaultConfig;
  assertions_config: AssertionsConfig;
  created_at: string;
}

export interface ExperimentListItemResponse extends ExperimentResponse {
  run_count: number;
  latest_run_status: RunStatus | null;
}

export interface ExperimentListResponse {
  items: ExperimentListItemResponse[];
  total: number;
  limit: number;
  offset: number;
}

export interface RunResponse {
  id: string;
  experiment_id: string;
  status: RunStatus;
  passed: boolean | null;
  error_message: string | null;
  started_at: string;
  finished_at: string | null;
  worker_id?: string | null;
  lease_generation?: number | null;
  heartbeat_at?: string | null;
  lease_expires_at?: string | null;
}

export interface RunListResponse {
  items: RunResponse[];
  total: number;
  passed_count: number;
  failed_count: number;
  limit: number;
  offset: number;
}

export interface EventResponse {
  id: string;
  run_id: string;
  sequence_num: number;
  event_type: string;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface EffectResponse {
  id: string;
  run_id: string;
  logical_operation_id: string;
  attempt: number;
  tool_call_id: string;
  operation: string;
  idempotency_key: string | null;
  request_hash?: string | null;
  external_resource_id: string | null;
  status: EffectStatus;
  evidence: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface AssertionResultResponse {
  id: string;
  run_id: string;
  assertion_name: string;
  passed: boolean;
  expected: Record<string, unknown>;
  actual: Record<string, unknown>;
  evidence: Record<string, unknown>;
  created_at: string;
}


export type ReconciliationClassification =
  | "confirmed_applied"
  | "confirmed_not_applied"
  | "ambiguous"
  | "conflicting_evidence"
  | "unable_to_inspect";

export interface EffectReconciliationResponse {
  id: string;
  effect_id: string;
  run_id: string;
  attempt_num: number;
  logical_operation_id: string;
  original_effect_status: EffectStatus;
  classification: ReconciliationClassification;
  reason: string;
  decision_rule_version: string;
  inspector_used: string;
  inspector_version: string;
  observed_resource_id: string | null;
  resource_exists: boolean | null;
  observed_fence_generation: number | null;
  snapshot_complete: boolean;
  evidence_observed: Record<string, unknown>;
  inspected_at: string;
  created_at: string;
}

export interface ReconciliationListResponse {
  items: EffectReconciliationResponse[];
  total: number;
  limit: number;
  offset: number;
}

export interface ReconcileRunResponse {
  run_id: string;
  reconciled_count: number;
  reconciliations: Array<{
    id: string;
    effect_id: string;
    attempt_num: number;
    classification: ReconciliationClassification;
    reason: string;
  }>;
}

export interface SimulatorStateResponse {
  run_id: string;
  resources: Array<Record<string, unknown>>;
  idempotency_records: Array<Record<string, unknown>>;
  max_fence_generation: number | null;
  snapshot_id: string | null;
  snapshot_complete: boolean;
}

export type ApprovalAction = "approve_retry" | "approve_skip" | "reject";

export interface CreateApprovalRequest {
  logical_operation_id: string;
  action: ApprovalAction;
  expected_request_hash?: string | null;
  target_logical_operation_id?: string | null;
  reason: string;
  expires_in_seconds?: number;
}

export interface RevokeApprovalRequest {
  reason: string;
}

export interface OperatorApprovalResponse {
  id: string;
  run_id: string;
  effect_id: string;
  logical_operation_id: string;
  action: ApprovalAction;
  expected_request_hash: string | null;
  target_logical_operation_id: string | null;
  actor_id: string;
  actor_type: string;
  reason: string;
  expires_at: string;
  created_at: string;
}

export interface ApprovalRevocationResponse {
  id: string;
  approval_id: string;
  actor_id: string;
  reason: string;
  created_at: string;
}