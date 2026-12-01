"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  Bot,
  CheckCircle2,
  CircleDollarSign,
  Clock3,
  Cpu,
  Gauge,
  Leaf,
  Play,
  RefreshCw,
  Server,
  ShieldCheck,
  Sparkles,
  Square,
  StepForward,
  Zap,
} from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState } from "react";
import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { AppShell } from "@/components/app-shell";
import {
  ApiError,
  getCurrentUser,
  getPlatformData,
  patchPlatformAction,
  postPlatformAction,
} from "@/lib/api";
import { hasPermission } from "@/lib/permissions";
import { useLiveUpdates } from "@/lib/use-live-updates";
import { useAuthStore } from "@/stores/auth";

export type ControlPageKind =
  | "dashboard"
  | "infrastructure"
  | "nodes"
  | "workloads"
  | "forecasting"
  | "risks"
  | "decisions"
  | "simulation"
  | "experiments"
  | "replay"
  | "policies"
  | "models"
  | "audit"
  | "settings";

type DataRecord = Record<string, unknown>;

interface Summary {
  simulation: DataRecord;
  clusters: number;
  nodes: number;
  healthy_nodes: number;
  failed_nodes: number;
  gpu_capacity: number;
  allocated_gpus: number;
  gpu_utilization: number;
  workloads: {
    total: number;
    queued: number;
    running: number;
    completed: number;
    failed: number;
  };
  cost: number;
  energy_kwh: number;
  hourly_cost_rate?: number;
  power_kw?: number;
  carbon_kg_per_hr?: number;
  active_policy?: string | null;
  sla_success: number;
  open_risks: number;
  critical_risks: number;
  active_incidents: number;
  recent_decisions: DataRecord[];
}

const pageConfig: Record<
  ControlPageKind,
  {
    eyebrow: string;
    title: string;
    description: string;
    primary: string;
    secondary?: string;
  }
> = {
  dashboard: {
    eyebrow: "Command center",
    title: "Autonomous operations, made legible.",
    description:
      "Observe the twin, anticipate pressure, compare responses, and govern every action from one operational view.",
    primary: "/metrics/summary",
    secondary: "/metrics/series?metric=gpu_utilization",
  },
  infrastructure: {
    eyebrow: "Infrastructure",
    title: "Three clusters. One decision plane.",
    description:
      "Capacity, health, regional efficiency, and placement headroom across the complete simulated fleet.",
    primary: "/clusters",
    secondary: "/nodes",
  },
  nodes: {
    eyebrow: "Node explorer",
    title: "Inspect every accelerator boundary.",
    description:
      "Live allocation, thermals, hardware profiles, labels, and failure state for all fifteen nodes.",
    primary: "/nodes",
    secondary: "/gpu-profiles",
  },
  workloads: {
    eyebrow: "Workload lifecycle",
    title: "Demand, placement, and progress.",
    description:
      "Track arrivals through queueing, execution, checkpointing, recovery, and completion.",
    primary: "/workloads",
    secondary: "/teams",
  },
  forecasting: {
    eyebrow: "Predictive intelligence",
    title: "See pressure before it arrives.",
    description:
      "Forecast utilization, queue depth, spend, and reliability with transparent model provenance and uncertainty.",
    primary: "/forecasts",
    secondary: "/metrics/series?metric=queue_depth",
  },
  risks: {
    eyebrow: "Risk center",
    title: "Turn uncertainty into an actionable horizon.",
    description:
      "Capacity, queue, SLA, cost, energy, and reliability risks with evidence, probability, and a recommended response.",
    primary: "/risks",
    secondary: "/forecasts",
  },
  decisions: {
    eyebrow: "Decision intelligence",
    title: "Compare futures. Select the governed one.",
    description:
      "Every recommendation records alternatives, constraints, objectives, confidence, rationale, and execution state.",
    primary: "/decisions",
    secondary: "/optimization/plans",
  },
  simulation: {
    eyebrow: "Digital twin",
    title: "Control time. Test the unexpected.",
    description:
      "Start, pause, step, accelerate, reset, and inject repeatable disruptions into the persistent environment.",
    primary: "/simulation",
    secondary: "/incidents",
  },
  experiments: {
    eyebrow: "Experiments",
    title: "Benchmark decisions on identical state.",
    description:
      "Compare baseline schedulers and the CP-SAT optimizer using measured throughput, cost, energy, queue, and SLA outcomes.",
    primary: "/experiments",
    secondary: "/metrics/summary",
  },
  replay: {
    eyebrow: "Decision replay",
    title: "Reconstruct what happened and why.",
    description:
      "Review incidents, generated decisions, policy transitions, and outcomes as one evidence trail.",
    primary: "/audit",
    secondary: "/decisions",
  },
  policies: {
    eyebrow: "Policy governance",
    title: "Define the safe operating envelope.",
    description:
      "Versioned cost, energy, SLA, preemption, approval, and autonomy guardrails govern every candidate plan.",
    primary: "/policies",
    secondary: "/optimization/plans",
  },
  models: {
    eyebrow: "Model monitoring",
    title: "Transparent predictions, dependable fallbacks.",
    description:
      "Monitor active forecast tasks, algorithms, feature contracts, confidence, and current evaluation evidence.",
    primary: "/models",
    secondary: "/forecasts",
  },
  audit: {
    eyebrow: "Audit log",
    title: "Every material action leaves evidence.",
    description:
      "Organization-scoped actor, action, target, outcome, timestamp, and contextual details.",
    primary: "/audit",
  },
  settings: {
    eyebrow: "Control-plane settings",
    title: "Choose how ARVA is allowed to act.",
    description:
      "Move safely from simulation to recommendations, approval gates, or controlled autonomy.",
    primary: "/settings",
  },
};

const tableFields: Record<ControlPageKind, Array<[string, string]>> = {
  dashboard: [],
  infrastructure: [
    ["name", "Cluster"],
    ["region", "Region"],
    ["provider", "Provider"],
    ["status", "Health"],
    ["carbon_intensity", "Carbon gCO₂/kWh"],
    ["power_limit_kw", "Power limit kW"],
  ],
  nodes: [
    ["name", "Node"],
    ["status", "State"],
    ["gpu_count", "GPUs"],
    ["allocated_gpus", "Allocated"],
    ["temperature_c", "Temp °C"],
    ["memory_gb", "Memory GB"],
  ],
  workloads: [
    ["name", "Workload"],
    ["workload_type", "Type"],
    ["status", "State"],
    ["priority", "Priority"],
    ["requested_gpus", "GPUs"],
    ["remaining_minutes", "Remaining"],
    ["cost_accrued", "Cost"],
  ],
  forecasting: [
    ["metric", "Metric"],
    ["prediction", "Prediction"],
    ["lower_bound", "Lower"],
    ["upper_bound", "Upper"],
    ["confidence", "Confidence"],
    ["model_name", "Model"],
  ],
  risks: [
    ["severity", "Severity"],
    ["risk_type", "Type"],
    ["title", "Risk"],
    ["probability", "Probability"],
    ["horizon_minutes", "Horizon"],
    ["status", "State"],
  ],
  decisions: [
    ["title", "Decision"],
    ["status", "State"],
    ["action_type", "Action"],
    ["confidence", "Confidence"],
    ["requires_approval", "Approval"],
    ["created_at", "Created"],
  ],
  simulation: [
    ["incident_type", "Incident"],
    ["severity", "Severity"],
    ["status", "State"],
    ["title", "Title"],
    ["detected_minute", "Detected"],
    ["recovered_minute", "Recovered"],
  ],
  experiments: [
    ["name", "Experiment"],
    ["status", "State"],
    ["winner", "Winner"],
    ["seed", "Seed"],
    ["created_at", "Created"],
  ],
  replay: [
    ["created_at", "Timestamp"],
    ["actor_email", "Actor"],
    ["action", "Action"],
    ["target_type", "Target"],
    ["outcome", "Outcome"],
  ],
  policies: [
    ["name", "Policy"],
    ["version", "Version"],
    ["preset", "Preset"],
    ["is_active", "Active"],
    ["description", "Description"],
  ],
  models: [
    ["name", "Model"],
    ["task", "Task"],
    ["algorithm", "Algorithm"],
    ["version", "Version"],
    ["metrics", "Evaluation"],
    ["status", "State"],
    ["updated_at", "Updated"],
  ],
  audit: [
    ["created_at", "Timestamp"],
    ["actor_email", "Actor"],
    ["action", "Action"],
    ["target_type", "Target"],
    ["target_id", "Target ID"],
    ["outcome", "Outcome"],
  ],
  settings: [],
};

function asRecords(value: unknown): DataRecord[] {
  return Array.isArray(value)
    ? value.filter(
        (item): item is DataRecord =>
          typeof item === "object" && item !== null,
      )
    : [];
}

function display(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "number") {
    return Number.isInteger(value)
      ? value.toLocaleString()
      : value.toLocaleString(undefined, { maximumFractionDigits: 2 });
  }
  if (typeof value === "string") {
    if (/^\d{4}-\d{2}-\d{2}T/.test(value)) {
      return new Date(value).toLocaleString();
    }
    return value.replaceAll("_", " ");
  }
  return JSON.stringify(value);
}

function tone(value: unknown): string {
  const normalized = String(value).toLowerCase();
  if (["critical", "failed", "rejected", "open"].includes(normalized)) {
    return "danger";
  }
  if (["high", "pending", "queued", "pending approval", "checkpointing"].includes(normalized)) {
    return "warning";
  }
  if (
    [
      "healthy",
      "ready",
      "running",
      "completed",
      "active",
      "approved",
      "mitigated",
      "executed",
      "resolved",
    ].includes(normalized)
  ) {
    return "success";
  }
  return "neutral";
}

function DataTable({
  kind,
  records,
}: {
  kind: ControlPageKind;
  records: DataRecord[];
}) {
  const fields = tableFields[kind];
  if (!records.length) {
    return (
      <div className="empty-state">
        <Sparkles size={22} />
        <strong>No records yet</strong>
        <p>Run the simulation or the page action to produce backed results.</p>
      </div>
    );
  }
  return (
    <div className="data-table-wrap">
      <table className="data-table">
        <thead>
          <tr>
            {fields.map(([, label]) => (
              <th key={label}>{label}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {records.map((record, index) => (
            <tr key={String(record.id ?? index)}>
              {fields.map(([field], fieldIndex) => {
                const value = record[field];
                const content =
                  kind === "infrastructure" && field === "name" && record.id ? (
                    <Link
                      className="table-link"
                      href={`/infrastructure/${String(record.id)}`}
                    >
                      {display(value)} <ArrowRight size={13} />
                    </Link>
                  ) : kind === "models" &&
                    field === "metrics" &&
                    value &&
                    typeof value === "object" ? (
                    (() => {
                      const m = value as DataRecord;
                      const cov =
                        typeof m.coverage === "number"
                          ? `${Math.round(m.coverage * 100)}%`
                          : "—";
                      return `MAE ${display(m.mae)} · RMSE ${display(m.rmse)} · Cov ${cov}`;
                    })()
                  ) : (
                    display(value)
                  );
                return (
                  <td key={field}>
                    {fieldIndex === 0 ||
                    ["status", "severity", "is_active", "outcome"].includes(field) ? (
                      <span className={`data-pill tone-${tone(value)}`}>
                        {content}
                      </span>
                    ) : (
                      content
                    )}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Kpi({
  label,
  value,
  detail,
  icon: Icon,
  accent = "cyan",
}: {
  label: string;
  value: string;
  detail: string;
  icon: typeof Gauge;
  accent?: "cyan" | "acid" | "orange";
}) {
  return (
    <article className={`ops-kpi accent-${accent}`}>
      <div>
        <span>{label}</span>
        <Icon size={18} />
      </div>
      <strong>{value}</strong>
      <small>{detail}</small>
    </article>
  );
}

function PlatformSkeleton() {
  return (
    <section className="ops-skeleton" aria-label="Loading verified platform state">
      <div className="skeleton-line skeleton-line-short" />
      <div className="skeleton-line skeleton-line-title" />
      <div className="skeleton-line skeleton-line-copy" />
      <div className="skeleton-card-grid" aria-hidden="true">
        {Array.from({ length: 4 }, (_, index) => (
          <div className="skeleton-card" key={index}>
            <span />
            <strong />
            <small />
          </div>
        ))}
      </div>
      <span className="sr-only">Loading verified platform state</span>
    </section>
  );
}

export function ControlPage({ kind }: { kind: ControlPageKind }) {
  const config = pageConfig[kind];
  const router = useRouter();
  const queryClient = useQueryClient();
  const { user, hydrated, hydrate, clearSession, setUser } = useAuthStore();
  const [notice, setNotice] = useState<{
    tone: "success" | "error";
    message: string;
  } | null>(null);
  const [workloadName, setWorkloadName] = useState("Interactive fine-tuning request");
  const [workloadType, setWorkloadType] = useState("fine_tuning");
  const [workloadTeamId, setWorkloadTeamId] = useState("");
  const [workloadGpus, setWorkloadGpus] = useState(2);
  const [workloadMinVram, setWorkloadMinVram] = useState(48);
  const [workloadDuration, setWorkloadDuration] = useState(90);
  const [workloadPriority, setWorkloadPriority] = useState(80);
  const [workloadDeadline, setWorkloadDeadline] = useState("");
  const [workloadResidency, setWorkloadResidency] = useState("");
  const [workloadPreemptible, setWorkloadPreemptible] = useState(true);
  const [workloadCheckpointable, setWorkloadCheckpointable] = useState(true);

  const [policyName, setPolicyName] = useState("");
  const [policyDescription, setPolicyDescription] = useState("");
  const [maxHourlyCost, setMaxHourlyCost] = useState(160);
  const [maxPowerKw, setMaxPowerKw] = useState(85);
  const [minDeadlineSuccess, setMinDeadlineSuccess] = useState(0.92);
  const [allowPreemption, setAllowPreemption] = useState(true);
  const [allowAutonomousLowRisk, setAllowAutonomousLowRisk] = useState(false);

  const [experimentName, setExperimentName] = useState("Policy & scheduler comparison");
  const [experimentSeed, setExperimentSeed] = useState(42);
  const [selectedSchedulers, setSelectedSchedulers] = useState<string[]>([
    "fifo",
    "priority",
    "fair_share",
    "bin_packing",
    "deadline_aware",
    "arva_optimizer",
  ]);

  const liveState = useLiveUpdates(kind, Boolean(user));

  useEffect(() => {
    hydrate();
  }, [hydrate]);

  useEffect(() => {
    if (hydrated && !user) router.replace("/login");
  }, [hydrated, router, user]);

  const primary = useQuery({
    queryKey: ["control", config.primary],
    queryFn: () => getPlatformData<unknown>(config.primary),
    enabled: Boolean(user),
    refetchInterval: kind === "dashboard" || kind === "simulation" ? 5_000 : 20_000,
  });
  const secondary = useQuery({
    queryKey: ["control", config.secondary],
    queryFn: () => getPlatformData<unknown>(config.secondary as string),
    enabled: Boolean(user && config.secondary),
    refetchInterval: kind === "dashboard" ? 5_000 : 30_000,
  });

  useEffect(() => {
    if (primary.error instanceof ApiError && primary.error.status === 401) {
      clearSession();
      router.replace("/login");
    }
  }, [clearSession, primary.error, router]);

  const action = useMutation({
    mutationFn: async ({
      path,
      body,
      method = "post",
    }: {
      path: string;
      body?: Record<string, unknown>;
      method?: "post" | "patch";
    }) =>
      method === "patch"
        ? patchPlatformAction<unknown>(path, undefined, body)
        : postPlatformAction<unknown>(path, undefined, body),
    onSuccess: async () => {
      setNotice({
        tone: "success",
        message: "Action completed and the control plane has refreshed.",
      });
      await queryClient.invalidateQueries({ queryKey: ["control"] });
      if (kind === "settings") {
        try {
          setUser(await getCurrentUser());
        } catch {
          // Keep existing user state if profile refresh fails transiently.
        }
      }
    },
    onError: (error) => {
      setNotice({
        tone: "error",
        message: error instanceof Error ? error.message : "The action failed.",
      });
    },
  });

  const primaryRecords = useMemo(() => asRecords(primary.data), [primary.data]);
  const secondaryRecords = useMemo(
    () => asRecords(secondary.data),
    [secondary.data],
  );

  if (!hydrated || !user) {
    return (
      <main className="dashboard-loading">
        <span className="brand-mark">A</span>
        <div className="session-loader" aria-hidden="true">
          <i />
          <i />
          <i />
        </div>
        <p>Establishing the governed session…</p>
      </main>
    );
  }

  const canManageSim = hasPermission(user.role, "manage_simulation");
  const canOperate = hasPermission(user.role, "operate_infrastructure");
  const canSubmitWorkload = hasPermission(user.role, "submit_workload");
  const canManageDecisions = hasPermission(user.role, "manage_decisions");
  const canRunExperiments = hasPermission(user.role, "run_experiments");
  const canManagePolicies = hasPermission(user.role, "manage_policies");

  const summary =
    kind === "dashboard" && primary.data && !Array.isArray(primary.data)
      ? (primary.data as Summary)
      : kind === "simulation" && primary.data && !Array.isArray(primary.data)
        ? (primary.data as Summary)
        : null;
  const settings =
    kind === "settings" && primary.data && !Array.isArray(primary.data)
      ? (primary.data as DataRecord)
      : null;
  const isBusy = primary.isLoading || action.isPending;

  function submitConfiguredWorkload() {
    const teamId = workloadTeamId || String(secondaryRecords[0]?.id ?? "");
    if (!teamId) return;
    const constraints: Record<string, unknown> = {};
    if (workloadResidency) {
      constraints.data_residency = workloadResidency;
    }
    const parsedDeadline = workloadDeadline.trim() ? Number(workloadDeadline) : null;
    action.mutate({
      path: "/workloads",
      body: {
        name: workloadName.trim() || "Interactive fine-tuning request",
        workload_type: workloadType,
        team_id: teamId,
        requested_gpus: Number(workloadGpus),
        min_gpu_memory_gb: Number(workloadMinVram),
        duration_minutes: Number(workloadDuration),
        priority: Number(workloadPriority),
        ...(parsedDeadline && Number.isFinite(parsedDeadline)
          ? { deadline_minute: parsedDeadline }
          : {}),
        preemptible: workloadPreemptible,
        checkpointable: workloadCheckpointable,
        constraints,
      },
    });
  }

  function renderActions() {
    if (kind === "forecasting") {
      return (
        <button
          className="ops-action primary"
          disabled={!canOperate || action.isPending}
          title={canOperate ? undefined : "Requires infrastructure operator or administrator role"}
          onClick={() => action.mutate({ path: "/forecasts/run" })}
        >
          <Bot size={16} /> Run forecast pipeline
        </button>
      );
    }
    if (kind === "decisions") {
      return (
        <button
          className="ops-action primary"
          disabled={!canManageDecisions || action.isPending}
          title={canManageDecisions ? undefined : "Requires infrastructure operator or administrator role"}
          onClick={() => action.mutate({ path: "/optimization/generate" })}
        >
          <Sparkles size={16} /> Generate alternatives
        </button>
      );
    }
    if (kind === "experiments") {
      return (
        <button
          className="ops-action primary"
          disabled={!canRunExperiments || !selectedSchedulers.length || action.isPending}
          title={canRunExperiments ? undefined : "Requires researcher, engineer, operator, or administrator role"}
          onClick={() =>
            action.mutate({
              path: "/experiments",
              body: {
                name: experimentName.trim() || `Twin benchmark ${new Date().toLocaleTimeString()}`,
                schedulers: selectedSchedulers,
                seed: Number(experimentSeed) || 42,
              },
            })
          }
        >
          <Play size={16} /> Run scheduler benchmark
        </button>
      );
    }
    if (kind === "workloads") {
      const hasTeam = Boolean(workloadTeamId || secondaryRecords[0]?.id);
      return (
        <button
          className="ops-action primary"
          disabled={!canSubmitWorkload || !hasTeam || action.isPending}
          title={canSubmitWorkload ? undefined : "Requires engineer, researcher, operator, or administrator role"}
          onClick={submitConfiguredWorkload}
        >
          <Zap size={16} /> Submit workload
        </button>
      );
    }
    if (kind === "dashboard") {
      return (
        <button
          className="ops-action primary"
          disabled={!canManageSim || action.isPending}
          title={canManageSim ? undefined : "Requires infrastructure operator or administrator role"}
          onClick={() =>
            action.mutate({ path: "/simulation/tick?minutes=10" })
          }
        >
          <StepForward size={16} /> Advance 10 minutes
        </button>
      );
    }
    return null;
  }

  const pageActionPermitted =
    (kind === "dashboard" && canManageSim) ||
    (kind === "simulation" && canManageSim) ||
    (kind === "forecasting" && canOperate) ||
    (kind === "decisions" && canManageDecisions) ||
    (kind === "experiments" && canRunExperiments) ||
    (kind === "workloads" && canSubmitWorkload) ||
    (kind === "policies" && canManagePolicies) ||
    (kind === "settings" && canManagePolicies) ||
    ["infrastructure", "nodes", "risks", "replay", "models", "audit"].includes(kind);

  return (
    <AppShell user={user}>
      <main
        className="ops-page"
        aria-busy={primary.isLoading || action.isPending}
      >
        <section className="ops-hero">
          <div>
            <span className="eyebrow">{config.eyebrow}</span>
            <h1>{config.title}</h1>
            <p>{config.description}</p>
          </div>
          <div className="ops-hero-actions">
            <span className={`stream-status ${liveState}`}>
              <i />
              {liveState === "live" ? "Event stream live" : "Reconnecting"}
            </span>
            {renderActions()}
            <button
              className="ops-action"
              disabled={primary.isFetching || action.isPending}
              onClick={() => {
                void primary.refetch();
                void secondary.refetch();
              }}
            >
              <RefreshCw size={15} /> Refresh
            </button>
          </div>
        </section>

        {!pageActionPermitted ? (
          <div className="role-banner" role="status">
            <ShieldCheck size={16} />
            <span>
              Signed in as <strong>{user.role.replaceAll("_", " ")}</strong> — mutation controls on this surface are disabled for your role.
            </span>
          </div>
        ) : null}

        {notice ? (
          <div
            className={`ops-notice ${notice.tone}`}
            role={notice.tone === "error" ? "alert" : "status"}
          >
            {notice.tone === "error" ? (
              <AlertTriangle size={17} />
            ) : (
              <CheckCircle2 size={17} />
            )}
            <span>{notice.message}</span>
            <button type="button" onClick={() => setNotice(null)}>
              Dismiss
            </button>
          </div>
        ) : null}

        {primary.error ? (
          <div className="ops-error" role="alert">
            <AlertTriangle size={20} />
            <div>
              <strong>Operational data is unavailable</strong>
              <p>
                {primary.error instanceof Error
                  ? primary.error.message
                  : "Verify the API and retry."}
              </p>
            </div>
            <button onClick={() => void primary.refetch()}>Retry</button>
          </div>
        ) : null}

        {isBusy && !primary.data ? (
          <PlatformSkeleton />
        ) : null}

        {summary ? (
          <>
            <section className="ops-kpi-grid">
              <Kpi
                label="GPU utilization"
                value={`${summary.gpu_utilization}%`}
                detail={`${summary.allocated_gpus} / ${summary.gpu_capacity} GPUs allocated`}
                icon={Gauge}
                accent="acid"
              />
              <Kpi
                label="Queue pressure"
                value={String(summary.workloads.queued)}
                detail={`${summary.workloads.running} running · ${summary.workloads.completed} complete`}
                icon={Clock3}
                accent="cyan"
              />
              <Kpi
                label="SLA success"
                value={`${summary.sla_success}%`}
                detail={`${summary.open_risks} open risks · ${summary.critical_risks} critical`}
                icon={ShieldCheck}
                accent="acid"
              />
              <Kpi
                label="Simulated spend"
                value={`$${summary.cost.toLocaleString()}`}
                detail={`$${(summary.hourly_cost_rate ?? 0).toLocaleString()}/hr · ${(summary.power_kw ?? 0).toLocaleString()} kW · ${summary.energy_kwh.toLocaleString()} kWh`}
                icon={CircleDollarSign}
                accent="orange"
              />
            </section>

            {kind === "dashboard" ? (
              <section className="ops-grid-two">
                <article className="ops-panel chart-panel">
                  <div className="panel-title">
                    <div>
                      <span>LIVE TELEMETRY</span>
                      <h2>GPU utilization timeline</h2>
                    </div>
                    <span className="live-badge">
                      <i /> TWIN MINUTE {display(summary.simulation.current_minute)}
                    </span>
                  </div>
                  <div className="ops-chart">
                    <ResponsiveContainer width="100%" height="100%">
                      <LineChart data={secondaryRecords}>
                        <CartesianGrid stroke="rgba(255,255,255,.07)" vertical={false} />
                        <XAxis dataKey="minute" stroke="#70857d" fontSize={11} />
                        <YAxis domain={[0, 100]} stroke="#70857d" fontSize={11} />
                        <Tooltip
                          contentStyle={{
                            background: "#12131c",
                            border: "1px solid rgba(139,92,246,.38)",
                            borderRadius: "12px",
                          }}
                        />
                        <Line
                          type="monotone"
                          dataKey="value"
                          stroke="#8b5cf6"
                          strokeWidth={2}
                          dot={false}
                          name="GPU utilization %"
                        />
                      </LineChart>
                    </ResponsiveContainer>
                  </div>
                </article>
                <article className="ops-panel decision-feed">
                  <div className="panel-title">
                    <div>
                      <span>DECISION FEED</span>
                      <h2>Recent governed actions</h2>
                    </div>
                    <Bot size={20} />
                  </div>
                  {summary.recent_decisions.length ? (
                    summary.recent_decisions.map((decision) => (
                      <div className="decision-row" key={String(decision.id)}>
                        <span className={`severity-line tone-${tone(decision.status)}`} />
                        <div>
                          <strong>{display(decision.title)}</strong>
                          <small>{display(decision.rationale)}</small>
                        </div>
                        <span className={`data-pill tone-${tone(decision.status)}`}>
                          {display(decision.status)}
                        </span>
                      </div>
                    ))
                  ) : (
                    <div className="empty-state compact">
                      <Activity size={18} />
                      <p>Advance the twin to generate the first decision.</p>
                    </div>
                  )}
                </article>
              </section>
            ) : null}
          </>
        ) : null}

        {kind === "simulation" && summary ? (
          <section className="simulation-controls">
            <button
              disabled={!canManageSim || action.isPending}
              onClick={() =>
                action.mutate({ path: "/simulation/control", body: { action: "start" } })
              }
            >
              <Play size={16} /> Start
            </button>
            <button
              disabled={!canManageSim || action.isPending}
              onClick={() =>
                action.mutate({ path: "/simulation/control", body: { action: "pause" } })
              }
            >
              <Square size={15} /> Pause
            </button>
            <button
              disabled={!canManageSim || action.isPending}
              onClick={() =>
                action.mutate({ path: "/simulation/control", body: { action: "step" } })
              }
            >
              <StepForward size={16} /> Step
            </button>
            <button
              disabled={!canManageSim || action.isPending}
              onClick={() =>
                action.mutate({
                  path: "/simulation/control",
                  body: { action: "speed", speed: 8 },
                })
              }
            >
              <Zap size={16} /> 8× speed
            </button>
            <button
              disabled={!canManageSim || action.isPending}
              onClick={() =>
                action.mutate({ path: "/simulation/control", body: { action: "reset" } })
              }
            >
              <RefreshCw size={16} /> Reset
            </button>
            <span className="control-divider" />
            {["demand_spike", "urgent_workload", "cost_spike", "node_failure"].map(
              (incident) => (
                <button
                  className="incident-action"
                  disabled={!canManageSim || action.isPending}
                  key={incident}
                  onClick={() =>
                    action.mutate({
                      path: "/simulation/incidents",
                      body: { incident_type: incident },
                    })
                  }
                >
                  <AlertTriangle size={15} /> {incident.replaceAll("_", " ")}
                </button>
              ),
            )}
          </section>
        ) : null}

        {kind === "settings" && settings ? (
          <section className="settings-grid">
            {(
              (settings.available_deployment_modes as string[] | undefined) ?? []
            ).map((mode) => {
              const organization = settings.organization as DataRecord;
              const active = organization.deployment_mode === mode;
              return (
                <article className={active ? "active" : ""} key={mode}>
                  <ShieldCheck size={20} />
                  <h2>{mode.replaceAll("_", " ")}</h2>
                  <p>
                    {mode === "simulation"
                      ? "Actions affect only the deterministic digital twin."
                      : mode === "recommendation"
                        ? "ARVA recommends actions without executing them."
                        : mode === "approval"
                          ? "An authorized operator must approve each action."
                          : "Policy-allowlisted low-risk actions may execute automatically."}
                  </p>
                  <button
                    disabled={active || !canManagePolicies || action.isPending}
                    onClick={() =>
                      action.mutate({
                        path: `/settings/deployment-mode?mode=${mode}`,
                        method: "patch",
                      })
                    }
                  >
                    {active ? "Current mode" : "Activate"}
                  </button>
                </article>
              );
            })}
          </section>
        ) : null}

        {kind === "workloads" && canSubmitWorkload && secondaryRecords.length ? (
          <section className="ops-panel ops-form-panel" aria-label="Custom workload submission">
            <div className="panel-title">
              <div>
                <span>CUSTOM SUBMISSION</span>
                <h2>Configure workload parameters</h2>
              </div>
            </div>
            <div className="ops-form-grid">
              <div className="ops-field">
                <label htmlFor="wl-name">Workload name</label>
                <input
                  id="wl-name"
                  type="text"
                  value={workloadName}
                  onChange={(e) => setWorkloadName(e.target.value)}
                />
              </div>
              <div className="ops-field">
                <label htmlFor="wl-type">Type</label>
                <select
                  id="wl-type"
                  value={workloadType}
                  onChange={(e) => setWorkloadType(e.target.value)}
                >
                  <option value="fine_tuning">Fine tuning</option>
                  <option value="llm_training">LLM training</option>
                  <option value="real_time_inference">Real-time inference</option>
                  <option value="batch_inference">Batch inference</option>
                  <option value="embedding">Embedding</option>
                  <option value="research_notebook">Research notebook</option>
                </select>
              </div>
              <div className="ops-field">
                <label htmlFor="wl-team">Team</label>
                <select
                  id="wl-team"
                  value={workloadTeamId || String(secondaryRecords[0]?.id ?? "")}
                  onChange={(e) => setWorkloadTeamId(e.target.value)}
                >
                  {secondaryRecords.map((team) => (
                    <option key={String(team.id)} value={String(team.id)}>
                      {display(team.name)}
                    </option>
                  ))}
                </select>
              </div>
              <div className="ops-field">
                <label htmlFor="wl-gpus">Requested GPUs</label>
                <input
                  id="wl-gpus"
                  type="number"
                  min={1}
                  max={64}
                  value={workloadGpus}
                  onChange={(e) => setWorkloadGpus(Number(e.target.value) || 1)}
                />
              </div>
              <div className="ops-field">
                <label htmlFor="wl-vram">Min GPU memory (GB)</label>
                <select
                  id="wl-vram"
                  value={workloadMinVram}
                  onChange={(e) => setWorkloadMinVram(Number(e.target.value))}
                >
                  <option value={24}>24 GB</option>
                  <option value={48}>48 GB</option>
                  <option value={80}>80 GB</option>
                </select>
              </div>
              <div className="ops-field">
                <label htmlFor="wl-duration">Duration (min)</label>
                <input
                  id="wl-duration"
                  type="number"
                  min={1}
                  max={10080}
                  value={workloadDuration}
                  onChange={(e) => setWorkloadDuration(Number(e.target.value) || 1)}
                />
              </div>
              <div className="ops-field">
                <label htmlFor="wl-priority">Priority (1-100)</label>
                <input
                  id="wl-priority"
                  type="number"
                  min={1}
                  max={100}
                  value={workloadPriority}
                  onChange={(e) => setWorkloadPriority(Number(e.target.value) || 50)}
                />
              </div>
              <div className="ops-field">
                <label htmlFor="wl-deadline">Deadline minute (optional)</label>
                <input
                  id="wl-deadline"
                  type="number"
                  min={1}
                  placeholder="Optional"
                  value={workloadDeadline}
                  onChange={(e) => setWorkloadDeadline(e.target.value)}
                />
              </div>
              <div className="ops-field">
                <label htmlFor="wl-residency">Data residency</label>
                <select
                  id="wl-residency"
                  value={workloadResidency}
                  onChange={(e) => setWorkloadResidency(e.target.value)}
                >
                  <option value="">Any region</option>
                  <option value="us-east-1">us-east-1 (Atlas)</option>
                  <option value="eu-north-1">eu-north-1 (Helios Green)</option>
                  <option value="ap-south-1">ap-south-1 (Orion)</option>
                </select>
              </div>
            </div>
            <div className="ops-check-row">
              <label>
                <input
                  type="checkbox"
                  checked={workloadPreemptible}
                  onChange={(e) => setWorkloadPreemptible(e.target.checked)}
                />
                Preemptible
              </label>
              <label>
                <input
                  type="checkbox"
                  checked={workloadCheckpointable}
                  onChange={(e) => setWorkloadCheckpointable(e.target.checked)}
                />
                Checkpointable
              </label>
            </div>
          </section>
        ) : null}

        {kind === "policies" && canManagePolicies ? (
          <section className="ops-panel ops-form-panel" aria-label="Custom policy builder">
            <div className="panel-title">
              <div>
                <span>POLICY AUTHORING</span>
                <h2>Create versioned guardrail policy</h2>
              </div>
            </div>
            <div className="ops-form-grid">
              <div className="ops-field">
                <label htmlFor="pol-name">Policy name</label>
                <input
                  id="pol-name"
                  type="text"
                  placeholder="e.g. Strict Green Cap"
                  value={policyName}
                  onChange={(e) => setPolicyName(e.target.value)}
                />
              </div>
              <div className="ops-field">
                <label htmlFor="pol-desc">Description</label>
                <input
                  id="pol-desc"
                  type="text"
                  placeholder="Enforce cost and power envelope"
                  value={policyDescription}
                  onChange={(e) => setPolicyDescription(e.target.value)}
                />
              </div>
              <div className="ops-field">
                <label htmlFor="pol-cost">Max hourly cost ($)</label>
                <input
                  id="pol-cost"
                  type="number"
                  min={1}
                  value={maxHourlyCost}
                  onChange={(e) => setMaxHourlyCost(Number(e.target.value) || 1)}
                />
              </div>
              <div className="ops-field">
                <label htmlFor="pol-power">Max power (kW)</label>
                <input
                  id="pol-power"
                  type="number"
                  min={1}
                  value={maxPowerKw}
                  onChange={(e) => setMaxPowerKw(Number(e.target.value) || 1)}
                />
              </div>
              <div className="ops-field">
                <label htmlFor="pol-sla">Min deadline success (0-1)</label>
                <input
                  id="pol-sla"
                  type="number"
                  step={0.01}
                  min={0}
                  max={1}
                  value={minDeadlineSuccess}
                  onChange={(e) => setMinDeadlineSuccess(Number(e.target.value))}
                />
              </div>
            </div>
            <div className="ops-check-row">
              <label>
                <input
                  type="checkbox"
                  checked={allowPreemption}
                  onChange={(e) => setAllowPreemption(e.target.checked)}
                />
                Allow preemption
              </label>
              <label>
                <input
                  type="checkbox"
                  checked={allowAutonomousLowRisk}
                  onChange={(e) => setAllowAutonomousLowRisk(e.target.checked)}
                />
                Allow autonomous low-risk execution
              </label>
            </div>
            <div className="ops-form-actions">
              <button
                type="button"
                className="ops-action primary"
                disabled={
                  policyName.trim().length < 3 ||
                  policyDescription.trim().length < 3 ||
                  action.isPending
                }
                onClick={() => {
                  action.mutate({
                    path: "/policies",
                    body: {
                      name: policyName.trim(),
                      description: policyDescription.trim(),
                      rules: {
                        max_hourly_cost: maxHourlyCost,
                        max_power_kw: maxPowerKw,
                        min_deadline_success: minDeadlineSuccess,
                        allow_preemption: allowPreemption,
                        allow_autonomous_low_risk: allowAutonomousLowRisk,
                      },
                    },
                  });
                  setPolicyName("");
                  setPolicyDescription("");
                }}
              >
                <ShieldCheck size={15} /> Create policy version
              </button>
            </div>
          </section>
        ) : null}

        {kind === "experiments" && canRunExperiments ? (
          <section className="ops-panel ops-form-panel" aria-label="Experiment configuration">
            <div className="panel-title">
              <div>
                <span>BENCHMARK CONFIGURATION</span>
                <h2>Select schedulers and replay seed</h2>
              </div>
            </div>
            <div className="ops-form-grid">
              <div className="ops-field">
                <label htmlFor="exp-name">Experiment name</label>
                <input
                  id="exp-name"
                  type="text"
                  value={experimentName}
                  onChange={(e) => setExperimentName(e.target.value)}
                />
              </div>
              <div className="ops-field">
                <label htmlFor="exp-seed">Seed</label>
                <input
                  id="exp-seed"
                  type="number"
                  value={experimentSeed}
                  onChange={(e) => setExperimentSeed(Number(e.target.value) || 42)}
                />
              </div>
            </div>
            <div className="ops-check-row">
              {[
                "fifo",
                "priority",
                "fair_share",
                "bin_packing",
                "deadline_aware",
                "arva_optimizer",
              ].map((sched) => {
                const checked = selectedSchedulers.includes(sched);
                return (
                  <label key={sched}>
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() =>
                        setSelectedSchedulers((prev) =>
                          checked ? prev.filter((item) => item !== sched) : [...prev, sched],
                        )
                      }
                    />
                    {sched.replaceAll("_", " ")}
                  </label>
                );
              })}
            </div>
          </section>
        ) : null}

        {!summary && kind !== "settings" && !primary.isLoading ? (
          <section className="ops-panel table-panel">
            <div className="panel-title">
              <div>
                <span>VERIFIED DATA</span>
                <h2>{config.title}</h2>
              </div>
              <span className="record-count">{primaryRecords.length} records</span>
            </div>
            <DataTable kind={kind} records={primaryRecords} />
          </section>
        ) : null}

        {kind === "decisions" && primaryRecords.length ? (
          <section className="record-actions-grid">
            {primaryRecords.slice(0, 6).map((decision) => {
              const outcome =
                decision.actual_outcome && typeof decision.actual_outcome === "object"
                  ? (decision.actual_outcome as DataRecord)
                  : null;
              const canExecute =
                user.organization.deployment_mode === "approval"
                  ? decision.status === "approved"
                  : ["approved", "recommended"].includes(String(decision.status));
              return (
                <article key={String(decision.id)}>
                  <div>
                    <span className={`data-pill tone-${tone(decision.status)}`}>
                      {display(decision.status)}
                    </span>
                    <small>{Math.round(Number(decision.confidence ?? 0) * 100)}% confidence</small>
                  </div>
                  <h2>{display(decision.title)}</h2>
                  <p>{display(decision.rationale)}</p>
                  {outcome ? (
                    <small>
                      Outcome: {display(outcome.actions_executed)} placed
                      {Number(outcome.actions_preempted ?? 0) > 0
                        ? ` · ${display(outcome.actions_preempted)} preempted`
                        : ""}
                      {outcome.queue_depth_before !== undefined
                        ? ` · Queue ${display(outcome.queue_depth_before)} → ${display(outcome.queue_depth_after)}`
                        : ""}
                      {outcome.hourly_cost_before !== undefined
                        ? ` · $${display(outcome.hourly_cost_before)}/hr → $${display(outcome.hourly_cost_after)}/hr`
                        : ""}
                    </small>
                  ) : null}
                  <div>
                    {decision.status === "pending_approval" ? (
                      <button
                        disabled={!canManageDecisions || action.isPending}
                        onClick={() =>
                          action.mutate({
                            path: `/decisions/${String(decision.id)}/action`,
                            body: { action: "approve" },
                          })
                        }
                      >
                        <CheckCircle2 size={14} /> Approve
                      </button>
                    ) : null}
                    {canExecute ? (
                      <button
                        className="primary"
                        disabled={!canManageDecisions || action.isPending}
                        onClick={() =>
                          action.mutate({
                            path: `/decisions/${String(decision.id)}/action`,
                            body: { action: "execute" },
                          })
                        }
                      >
                        <Play size={14} /> Execute
                      </button>
                    ) : null}
                    {!["executed", "rejected"].includes(String(decision.status)) ? (
                      <button
                        disabled={!canManageDecisions || action.isPending}
                        onClick={() =>
                          action.mutate({
                            path: `/decisions/${String(decision.id)}/action`,
                            body: { action: "reject" },
                          })
                        }
                      >
                        Reject
                      </button>
                    ) : null}
                  </div>
                </article>
              );
            })}
          </section>
        ) : null}

        {kind === "decisions" && secondaryRecords.length ? (
          <section className="ops-panel table-panel">
            <div className="panel-title">
              <div>
                <span>ALGORITHM COMPARISON</span>
                <h2>Candidate plans behind each decision</h2>
              </div>
              <span className="record-count">
                {new Set(secondaryRecords.map((plan) => String(plan.decision_id))).size} decisions · {secondaryRecords.length} plans
              </span>
            </div>
            <p className="panel-description">
              Each decision selects one plan; the alternatives below show the
              strategies actually evaluated for that decision. A selected plan
              is marked, and the ARVA optimizer row includes its solver status.
            </p>
            {secondaryRecords.map((plan) => {
              const decision = primaryRecords.find(
                (record) => String(record.id) === String(plan.decision_id),
              );
              const objectives =
                plan.objective_values && typeof plan.objective_values === "object"
                  ? (plan.objective_values as DataRecord)
                  : {};
              return (
                <article className="candidate-plan-row" key={String(plan.id)}>
                  <div>
                    <strong>{display(plan.strategy)}</strong>
                    <small>{decision ? display(decision.title) : "Decision no longer in the current list"}</small>
                  </div>
                  <span className={`data-pill tone-${plan.feasible ? "success" : "danger"}`}>
                    {plan.feasible ? "Feasible" : "Policy violation"}
                  </span>
                  <span>Score {display(plan.score)}</span>
                  <span>
                    {display(objectives.jobs_placed)} jobs
                    {Number(objectives.jobs_preempted ?? 0) > 0
                      ? ` · ${display(objectives.jobs_preempted)} preempt`
                      : ""}
                  </span>
                  <span>${display(objectives.hourly_cost_rate ?? objectives.estimated_cost)}/hr</span>
                  <span>{display(objectives.power_kw ?? 0)} kW</span>
                  <span>{display(objectives.carbon_kg ?? 0)} kgCO₂</span>
                  <span>Deadline {display(objectives.deadline_success)}</span>
                  {Array.isArray(plan.violations) && plan.violations.length ? (
                    <small>{String(plan.violations[0])}</small>
                  ) : objectives.solver_status ? (
                    <small>Solver: {display(objectives.solver_status)}</small>
                  ) : null}
                  {decision && String(decision.selected_plan_id) === String(plan.id) ? (
                    <span className="winner-badge">Selected</span>
                  ) : null}
                </article>
              );
            })}
          </section>
        ) : null}

        {kind === "policies" && primaryRecords.length ? (
          <section className="record-actions-grid policies-actions">
            {primaryRecords.map((policy) => (
              <article className={policy.is_active ? "active" : ""} key={String(policy.id)}>
                <div>
                  <span className={`data-pill tone-${policy.is_active ? "success" : "neutral"}`}>
                    {policy.is_active ? "Active policy" : `Version ${display(policy.version)}`}
                  </span>
                </div>
                <h2>{display(policy.name)}</h2>
                <p>{display(policy.description)}</p>
                <pre>{JSON.stringify(policy.rules, null, 2)}</pre>
                <button
                  disabled={Boolean(policy.is_active) || !canManagePolicies || action.isPending}
                  onClick={() =>
                    action.mutate({
                      path: `/policies/${String(policy.id)}/activate`,
                    })
                  }
                >
                  <ShieldCheck size={14} />
                  {policy.is_active ? "Governing decisions" : "Activate policy"}
                </button>
              </article>
            ))}
          </section>
        ) : null}

        {kind === "workloads" &&
        primaryRecords.some((item) => item.status === "failed") ? (
          <section className="record-actions-grid">
            {primaryRecords
              .filter((item) => item.status === "failed")
              .slice(0, 6)
              .map((workload) => {
                const constraints =
                  workload.constraints && typeof workload.constraints === "object"
                    ? (workload.constraints as DataRecord)
                    : {};
                return (
                  <article key={String(workload.id)}>
                    <div>
                      <span className="data-pill tone-danger">Failed</span>
                      <small>Attempts: {display(workload.attempts)}</small>
                    </div>
                    <h2>{display(workload.name)}</h2>
                    <p>
                      {constraints.failure_reason
                        ? String(constraints.failure_reason)
                        : "Workload failed after reaching maximum retries."}
                    </p>
                    <div>
                      <button
                        className="primary"
                        disabled={!canSubmitWorkload || action.isPending}
                        onClick={() =>
                          action.mutate({
                            path: `/workloads/${String(workload.id)}/retry`,
                          })
                        }
                      >
                        <RefreshCw size={14} /> Retry workload
                      </button>
                    </div>
                  </article>
                );
              })}
          </section>
        ) : null}

        {kind === "simulation" && secondaryRecords.length ? (
          <section className="record-actions-grid incident-actions-grid">
            {secondaryRecords.slice(0, 8).map((incident) => (
              <article key={String(incident.id)}>
                <div>
                  <span className={`data-pill tone-${tone(incident.severity)}`}>
                    {display(incident.severity)}
                  </span>
                  <small>Twin minute {display(incident.detected_minute)}</small>
                </div>
                <h2>{display(incident.title)}</h2>
                <p>{display(incident.details)}</p>
                <button
                  disabled={incident.status === "resolved" || !canManageSim || action.isPending}
                  onClick={() =>
                    action.mutate({
                      path: `/incidents/${String(incident.id)}/recover`,
                    })
                  }
                >
                  <RefreshCw size={14} />
                  {incident.status === "resolved" ? "Recovered" : "Recover and replan"}
                </button>
              </article>
            ))}
          </section>
        ) : null}

        {kind === "forecasting" && secondaryRecords.length ? (
          <section className="ops-panel chart-panel wide">
            <div className="panel-title">
              <div>
                <span>QUEUE HISTORY</span>
                <h2>Observed pressure before the forecast horizon</h2>
              </div>
              <Leaf size={20} />
            </div>
            <div className="ops-chart">
              <ResponsiveContainer width="100%" height="100%">
                <LineChart data={secondaryRecords}>
                  <CartesianGrid stroke="rgba(255,255,255,.07)" vertical={false} />
                  <XAxis dataKey="minute" stroke="#70857d" />
                  <YAxis stroke="#70857d" />
                  <Tooltip
                    contentStyle={{
                      background: "#12131c",
                      border: "1px solid rgba(34,211,238,.35)",
                      borderRadius: "12px",
                    }}
                  />
                  <Legend />
                  <Line
                    type="monotone"
                    dataKey="value"
                    name="Queue depth"
                    stroke="#45e6c5"
                    strokeWidth={2}
                    dot={false}
                  />
                </LineChart>
              </ResponsiveContainer>
            </div>
          </section>
        ) : null}

        {kind === "experiments" && primaryRecords.length ? (
          <section className="experiment-results">
            {primaryRecords.slice(0, 2).map((experiment) => (
              <article className="ops-panel" key={String(experiment.id)}>
                <div className="panel-title">
                  <div>
                    <span>MEASURED COMPARISON</span>
                    <h2>{display(experiment.name)}</h2>
                  </div>
                  <span className="winner-badge">
                    Winner · {display(experiment.winner)}
                  </span>
                </div>
                <div className="experiment-metrics">
                  {asRecords(experiment.results).map((result) => (
                    <div key={String(result.scheduler)}>
                      <strong>{display(result.scheduler)}</strong>
                      <span>
                        Score {display(result.score)} · {result.feasible === false ? "Violation" : "Feasible"}
                      </span>
                      <small>
                        {display(result.jobs_placed)} placed · $
                        {display(result.hourly_cost_rate ?? result.estimated_cost)}/hr ·{" "}
                        {display(result.power_kw ?? 0)} kW · {display(result.carbon_kg ?? 0)} kgCO₂
                      </small>
                    </div>
                  ))}
                </div>
              </article>
            ))}
          </section>
        ) : null}

        <footer className="ops-footer">
          <span>
            <Server size={14} /> Organization scope: {user.organization.name}
          </span>
          <span>
            <Cpu size={14} /> Simulation-first execution boundary
          </span>
          <span>
            <ShieldCheck size={14} /> Policy governed
          </span>
        </footer>
      </main>
    </AppShell>
  );
}
