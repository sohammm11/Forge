import type {
  ApprovalRevocationResponse,
  AssertionResultResponse,
  CreateApprovalRequest,
  CreateExperimentRequest,
  EffectResponse,
  EventResponse,
  ExperimentListResponse,
  ExperimentResponse,
  HealthResponse,
  OperatorApprovalResponse,
  ReconcileRunResponse,
  ReconciliationListResponse,
  RevokeApprovalRequest,
  RunListResponse,
  RunResponse,
  SimulatorStateResponse,
} from "../types/api";

const OPERATOR_TOKEN_KEY = "forge_operator_token";

export function getOperatorToken(): string | null {
  try {
    return window.sessionStorage.getItem(OPERATOR_TOKEN_KEY);
  } catch {
    return null;
  }
}

export function setOperatorToken(token: string | null): void {
  try {
    if (token && token.trim()) {
      window.sessionStorage.setItem(OPERATOR_TOKEN_KEY, token.trim());
    } else {
      window.sessionStorage.removeItem(OPERATOR_TOKEN_KEY);
    }
  } catch {
    // Ignore storage errors in restricted environments
  }
}

const API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL || "http://localhost:8000"
).replace(/\/$/, "");

export class ApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

async function request<T>(
  path: string,
  options: RequestInit & { timeoutMs?: number; withAuth?: boolean } = {}
): Promise<T> {
  const { timeoutMs = 15000, withAuth = false, ...init } = options;
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);

  const authHeaders: Record<string, string> = {};
  if (withAuth) {
    const token = getOperatorToken();
    if (token) {
      authHeaders.Authorization = `Bearer ${token}`;
    }
  }

  try {
    const response = await fetch(`${API_BASE_URL}${path}`, {
      ...init,
      signal: controller.signal,
      headers: {
        "Content-Type": "application/json",
        ...authHeaders,
        ...(init.headers || {}),
      },
    });

    if (!response.ok) {
      let detail = `HTTP ${response.status} ${response.statusText}`;
      try {
        const body = await response.json();
        if (typeof body?.detail === "string") {
          detail = body.detail;
        } else if (body?.detail) {
          detail = JSON.stringify(body.detail);
        }
      } catch {
        // Keep status-based detail when response body is not JSON
      }
      throw new ApiError(response.status, detail);
    }

    return (await response.json()) as T;
  } catch (err) {
    if (err instanceof ApiError) {
      throw err;
    }
    if (err instanceof DOMException && err.name === "AbortError") {
      throw new ApiError(0, `Request timed out after ${timeoutMs}ms`);
    }
    throw new ApiError(
      0,
      err instanceof Error ? err.message : "Network error connecting to FORGE backend"
    );
  } finally {
    window.clearTimeout(timer);
  }
}

export const api = {
  getHealth: () => request<HealthResponse>("/health", { timeoutMs: 5000 }),

  listExperiments: (limit = 50, offset = 0) =>
    request<ExperimentListResponse>(`/experiments?limit=${limit}&offset=${offset}`),

  getExperiment: (id: string) =>
    request<ExperimentResponse>(`/experiments/${id}`),

  createExperiment: (payload: CreateExperimentRequest) =>
    request<ExperimentResponse>("/experiments", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  listExperimentRuns: (experimentId: string, limit = 50, offset = 0) =>
    request<RunListResponse>(
      `/experiments/${experimentId}/runs?limit=${limit}&offset=${offset}`
    ),

  startRun: (experimentId: string) =>
    request<RunResponse>(`/experiments/${experimentId}/runs`, {
      method: "POST",
      timeoutMs: 90000,
    }),

  listRuns: (limit = 50, offset = 0) =>
    request<RunListResponse>(`/runs?limit=${limit}&offset=${offset}`),

  getRun: (runId: string) => request<RunResponse>(`/runs/${runId}`),

  getRunEvents: (runId: string) =>
    request<EventResponse[]>(`/runs/${runId}/events`),

  getRunEffects: (runId: string) =>
    request<EffectResponse[]>(`/runs/${runId}/effects`),

  getRunAssertions: (runId: string) =>
    request<AssertionResultResponse[]>(`/runs/${runId}/assertions`),

  listRunReconciliations: (runId: string, limit = 50, offset = 0) =>
    request<ReconciliationListResponse>(
      `/runs/${runId}/reconciliations?limit=${limit}&offset=${offset}`
    ),

  listGlobalReconciliations: (
    classification?: string,
    limit = 50,
    offset = 0
  ) => {
    const params = new URLSearchParams({
      limit: String(limit),
      offset: String(offset),
    });
    if (classification) {
      params.set("classification", classification);
    }
    return request<ReconciliationListResponse>(`/reconciliations?${params.toString()}`);
  },

  reconcileRun: (runId: string) =>
    request<ReconcileRunResponse>(`/runs/${runId}/reconcile`, {
      method: "POST",
      timeoutMs: 30000,
    }),

  getRunSimulatorState: (runId: string) =>
    request<SimulatorStateResponse>(`/runs/${runId}/simulator-state`),

  recoverStaleRuns: () =>
    request<Record<string, string[]>>("/runs/recover-stale", {
      method: "POST",
    }),

  listApprovals: (runId: string, effectId: string) =>
    request<OperatorApprovalResponse[]>(
      `/runs/${runId}/effects/${effectId}/approvals`,
      { withAuth: true }
    ),

  getAuthoritativeApproval: (runId: string, effectId: string) =>
    request<OperatorApprovalResponse | null>(
      `/runs/${runId}/effects/${effectId}/approvals/authoritative`,
      { withAuth: true }
    ),

  createApproval: (
    runId: string,
    effectId: string,
    payload: CreateApprovalRequest
  ) =>
    request<OperatorApprovalResponse>(
      `/runs/${runId}/effects/${effectId}/approvals`,
      {
        method: "POST",
        body: JSON.stringify(payload),
        withAuth: true,
      }
    ),

  revokeApproval: (
    runId: string,
    effectId: string,
    approvalId: string,
    payload: RevokeApprovalRequest
  ) =>
    request<ApprovalRevocationResponse>(
      `/runs/${runId}/effects/${effectId}/approvals/${approvalId}/revoke`,
      {
        method: "POST",
        body: JSON.stringify(payload),
        withAuth: true,
      }
    ),
};
