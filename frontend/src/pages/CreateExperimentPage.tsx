import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, ApiError } from "../api/client";
import { ErrorBanner } from "../components/ErrorBanner";
import type {
  CreateExperimentRequest,
  FaultType,
  WorkloadType,
} from "../types/api";

export function CreateExperimentPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const [name, setName] = useState("");
  const [workloadType, setWorkloadType] = useState<WorkloadType>(
    "scripted_create_resource"
  );

  // Scripted workload fields
  const [retryLimit, setRetryLimit] = useState(1);
  const [resourceType, setResourceType] = useState("refund");
  const [resourceDataJson, setResourceDataJson] = useState('{"amount": 50}');

  // LLM agent workload fields
  const [taskPrompt, setTaskPrompt] = useState(
    "Create one refund resource with amount 50."
  );
  const [model, setModel] = useState("");
  const [maxSteps, setMaxSteps] = useState(5);
  const [llmTimeoutSeconds, setLlmTimeoutSeconds] = useState("");

  // Shared workload / fault / assertion fields
  const [useIdempotencyKey, setUseIdempotencyKey] = useState(false);
  const [faultType, setFaultType] = useState<FaultType>("none");
  const [onAttempt, setOnAttempt] = useState(1);
  const [expectedResourceCount, setExpectedResourceCount] = useState(1);

  const [validationError, setValidationError] = useState<string | null>(null);

  const mutation = useMutation({
    mutationFn: (payload: CreateExperimentRequest) =>
      api.createExperiment(payload),
    onSuccess: (created) => {
      queryClient.invalidateQueries({ queryKey: ["experiments"] });
      navigate(`/experiments/${created.id}`);
    },
  });

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setValidationError(null);

    const trimmedName = name.trim();
    if (!trimmedName) {
      setValidationError("Experiment name is required.");
      return;
    }

    let workloadConfig: CreateExperimentRequest["workload_config"];
    if (workloadType === "scripted_create_resource") {
      if (!resourceType.trim()) {
        setValidationError("Resource type is required.");
        return;
      }
      let parsedData: Record<string, unknown>;
      try {
        const parsed = JSON.parse(resourceDataJson);
        if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
          setValidationError("Resource data must be a valid JSON object.");
          return;
        }
        parsedData = parsed as Record<string, unknown>;
      } catch {
        setValidationError("Resource data is not valid JSON.");
        return;
      }
      workloadConfig = {
        retry_limit: retryLimit,
        use_idempotency_key: useIdempotencyKey,
        resource_type: resourceType.trim(),
        resource_data: parsedData,
      };
    } else {
      if (!taskPrompt.trim()) {
        setValidationError("Task prompt is required for llm_agent.");
        return;
      }
      const timeoutVal = llmTimeoutSeconds.trim()
        ? Number(llmTimeoutSeconds.trim())
        : null;
      if (timeoutVal !== null && (Number.isNaN(timeoutVal) || timeoutVal <= 0 || timeoutVal > 60)) {
        setValidationError("LLM timeout must be between 0 and 60 seconds.");
        return;
      }
      workloadConfig = {
        task_prompt: taskPrompt.trim(),
        provider: "gemini",
        model: model.trim() ? model.trim() : null,
        max_steps: maxSteps,
        use_idempotency_key: useIdempotencyKey,
        llm_timeout_seconds: timeoutVal,
      };
    }

    mutation.mutate({
      name: trimmedName,
      workload_type: workloadType,
      workload_config: workloadConfig,
      fault_config: {
        type: faultType,
        on_attempt: onAttempt,
      },
      assertions_config: {
        expected_resource_count: expectedResourceCount,
      },
    });
  }

  return (
    <div className="max-w-2xl space-y-6">
      <div>
        <Link
          to="/experiments"
          className="inline-flex items-center gap-1 text-xs text-slate-400 hover:text-slate-200 mb-2"
        >
          <ArrowLeft className="w-3.5 h-3.5" />
          Back to Experiments
        </Link>
        <h1 className="text-lg font-semibold text-slate-100">
          Create Experiment
        </h1>
        <p className="text-xs text-slate-400 mt-0.5">
          Configure a deterministic or Gemini-driven workload, fault injection,
          and external-state assertion.
        </p>
      </div>

      {validationError && (
        <ErrorBanner title="Validation error" message={validationError} />
      )}
      {mutation.isError && (
        <ErrorBanner
          title="Failed to create experiment"
          message={
            mutation.error instanceof ApiError
              ? mutation.error.detail
              : (mutation.error as Error).message
          }
        />
      )}

      <form
        onSubmit={handleSubmit}
        className="space-y-5 border border-[#1e232c] bg-[#14171d] rounded p-5"
      >
        <div className="space-y-1.5">
          <label className="block text-xs font-medium text-slate-300">
            Experiment Name
          </label>
          <input
            type="text"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="e.g. Post-commit response drop without idempotency"
            className="w-full px-3 py-2 text-xs bg-[#0c0e12] border border-[#1e232c] rounded text-slate-100 focus:outline-none focus:border-amber-500/60"
            required
          />
        </div>

        <div className="space-y-1.5">
          <label className="block text-xs font-medium text-slate-300">
            Workload Type
          </label>
          <select
            value={workloadType}
            onChange={(e) => setWorkloadType(e.target.value as WorkloadType)}
            className="w-full px-3 py-2 text-xs bg-[#0c0e12] border border-[#1e232c] rounded text-slate-100 font-mono focus:outline-none focus:border-amber-500/60"
          >
            <option value="scripted_create_resource">
              scripted_create_resource (Deterministic)
            </option>
            <option value="llm_agent">llm_agent (Gemini Tool-Calling)</option>
          </select>
        </div>

        {workloadType === "scripted_create_resource" ? (
          <div className="space-y-4 pt-2 border-t border-[#1e232c]">
            <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              Scripted Workload Configuration
            </h2>
            <div className="grid grid-cols-2 gap-4">
              <div className="space-y-1.5">
                <label className="block text-xs text-slate-300">
                  Retry Limit (0–10)
                </label>
                <input
                  type="number"
                  min={0}
                  max={10}
                  value={retryLimit}
                  onChange={(e) => setRetryLimit(Number(e.target.value))}
                  className="w-full px-3 py-2 text-xs font-mono bg-[#0c0e12] border border-[#1e232c] rounded text-slate-100"
                />
              </div>
              <div className="space-y-1.5">
                <label className="block text-xs text-slate-300">
                  Resource Type
                </label>
                <input
                  type="text"
                  value={resourceType}
                  onChange={(e) => setResourceType(e.target.value)}
                  className="w-full px-3 py-2 text-xs font-mono bg-[#0c0e12] border border-[#1e232c] rounded text-slate-100"
                />
              </div>
            </div>
            <div className="space-y-1.5">
              <label className="block text-xs text-slate-300">
                Resource Data (JSON)
              </label>
              <textarea
                rows={3}
                value={resourceDataJson}
                onChange={(e) => setResourceDataJson(e.target.value)}
                className="w-full px-3 py-2 text-xs font-mono bg-[#0c0e12] border border-[#1e232c] rounded text-slate-100"
              />
            </div>
          </div>
        ) : (
          <div className="space-y-4 pt-2 border-t border-[#1e232c]">
            <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              LLM Agent Configuration (Gemini)
            </h2>
            <div className="space-y-1.5">
              <label className="block text-xs text-slate-300">
                Task Prompt
              </label>
              <textarea
                rows={3}
                value={taskPrompt}
                onChange={(e) => setTaskPrompt(e.target.value)}
                className="w-full px-3 py-2 text-xs bg-[#0c0e12] border border-[#1e232c] rounded text-slate-100"
              />
            </div>
            <div className="grid grid-cols-3 gap-4">
              <div className="space-y-1.5">
                <label className="block text-xs text-slate-300">
                  Max Steps (1–15)
                </label>
                <input
                  type="number"
                  min={1}
                  max={15}
                  value={maxSteps}
                  onChange={(e) => setMaxSteps(Number(e.target.value))}
                  className="w-full px-3 py-2 text-xs font-mono bg-[#0c0e12] border border-[#1e232c] rounded text-slate-100"
                />
              </div>
              <div className="space-y-1.5">
                <label className="block text-xs text-slate-300">
                  Model Override (optional)
                </label>
                <input
                  type="text"
                  value={model}
                  onChange={(e) => setModel(e.target.value)}
                  placeholder="backend default"
                  className="w-full px-3 py-2 text-xs font-mono bg-[#0c0e12] border border-[#1e232c] rounded text-slate-100"
                />
              </div>
              <div className="space-y-1.5">
                <label className="block text-xs text-slate-300">
                  Timeout (sec, optional)
                </label>
                <input
                  type="number"
                  step="0.5"
                  min={0.5}
                  max={60}
                  value={llmTimeoutSeconds}
                  onChange={(e) => setLlmTimeoutSeconds(e.target.value)}
                  placeholder="30"
                  className="w-full px-3 py-2 text-xs font-mono bg-[#0c0e12] border border-[#1e232c] rounded text-slate-100"
                />
              </div>
            </div>
          </div>
        )}

        <div className="pt-2 border-t border-[#1e232c] space-y-4">
          <label className="flex items-center gap-2 text-xs text-slate-200 cursor-pointer">
            <input
              type="checkbox"
              checked={useIdempotencyKey}
              onChange={(e) => setUseIdempotencyKey(e.target.checked)}
              className="rounded border-[#1e232c] bg-[#0c0e12]"
            />
            <span>
              Enable Idempotency-Key reuse across retries of the same logical
              operation
            </span>
          </label>

          <div className="grid grid-cols-3 gap-4">
            <div className="space-y-1.5">
              <label className="block text-xs text-slate-300">Fault Type</label>
              <select
                value={faultType}
                onChange={(e) => setFaultType(e.target.value as FaultType)}
                className="w-full px-3 py-2 text-xs font-mono bg-[#0c0e12] border border-[#1e232c] rounded text-slate-100"
              >
                <option value="none">none</option>
                <option value="drop_response_after_success">
                  drop_response_after_success
                </option>
              </select>
            </div>
            <div className="space-y-1.5">
              <label className="block text-xs text-slate-300">
                Fault On Attempt (1–10)
              </label>
              <input
                type="number"
                min={1}
                max={10}
                value={onAttempt}
                disabled={faultType === "none"}
                onChange={(e) => setOnAttempt(Number(e.target.value))}
                className="w-full px-3 py-2 text-xs font-mono bg-[#0c0e12] border border-[#1e232c] rounded text-slate-100 disabled:opacity-40"
              />
            </div>
            <div className="space-y-1.5">
              <label className="block text-xs text-slate-300">
                Expected Resource Count
              </label>
              <input
                type="number"
                min={0}
                value={expectedResourceCount}
                onChange={(e) => setExpectedResourceCount(Number(e.target.value))}
                className="w-full px-3 py-2 text-xs font-mono bg-[#0c0e12] border border-[#1e232c] rounded text-slate-100"
              />
            </div>
          </div>
        </div>

        <div className="pt-3 flex items-center justify-end gap-3 border-t border-[#1e232c]">
          <Link
            to="/experiments"
            className="px-3 py-1.5 text-xs rounded border border-[#1e232c] text-slate-300 hover:bg-[#1c212b]"
          >
            Cancel
          </Link>
          <button
            type="submit"
            disabled={mutation.isPending}
            className="px-4 py-1.5 text-xs font-medium rounded bg-amber-500 text-slate-950 hover:bg-amber-400 disabled:opacity-50"
          >
            {mutation.isPending ? "Creating..." : "Create Experiment"}
          </button>
        </div>
      </form>
    </div>
  );
}
