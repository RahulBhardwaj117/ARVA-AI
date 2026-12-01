"""Heuristic schedulers and the real OR-Tools CP-SAT planner."""

from dataclasses import dataclass, field

from ortools.sat.python import cp_model


@dataclass(frozen=True)
class ObjectiveWeights:
    """Normalized multi-objective weights shared by CP-SAT, decisions, and experiments."""

    throughput: float = 0.30
    cost: float = 0.20
    energy: float = 0.15
    sla: float = 0.25
    fairness: float = 0.10


@dataclass(frozen=True)
class PolicyConstraints:
    """Typed operational guardrails derived from an active Policy."""

    max_hourly_cost: float = 9999.0
    max_power_kw: float = 9999.0
    min_deadline_success: float = 0.0
    allow_preemption: bool = True
    allow_autonomous_low_risk: bool = True
    weights: ObjectiveWeights = ObjectiveWeights()


@dataclass(frozen=True)
class Job:
    """Planner projection of a queued workload."""

    id: str
    requested_gpus: int
    memory_gb: int
    priority: int
    duration: int
    deadline: int | None
    team: str
    queued_for: int
    cpu_cores: int = 0
    host_memory_gb: int = 0
    data_residency: str | None = None
    preemptible: bool = True
    checkpointable: bool = True


@dataclass(frozen=True)
class RunningJob:
    """Planner projection of a currently running workload eligible for preemption."""

    id: str
    node_id: str
    cluster_id: str
    requested_gpus: int
    priority: int
    remaining_minutes: int
    deadline: int | None
    team: str
    hourly_cost: float
    power_watts: float
    cpu_cores: int = 0
    host_memory_gb: int = 0
    preemptible: bool = True
    checkpointable: bool = True


@dataclass(frozen=True)
class Capacity:
    """Planner projection of an available node."""

    id: str
    free_gpus: int
    memory_gb: int
    hourly_cost: float
    power_watts: float
    cluster_id: str = "default"
    region: str = "global"
    carbon_intensity: float = 350.0
    cluster_power_limit_kw: float = 9999.0
    cluster_running_power_kw: float = 0.0
    free_cpu_cores: int = 96
    free_host_memory_gb: int = 768


@dataclass(frozen=True)
class TeamBudget:
    """Per-team GPU quota and spend tracking."""

    team: str
    gpu_quota: int
    running_gpus: int
    monthly_budget: float
    spent: float


@dataclass(frozen=True)
class FleetBaseline:
    """Current running fleet burn rate, power, running jobs, and team budgets."""

    running_hourly_cost: float = 0.0
    running_power_kw: float = 0.0
    running_jobs: tuple[RunningJob, ...] = ()
    team_budgets: dict[str, TeamBudget] = field(default_factory=dict)


def _safe_float(value: object, default: float) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return default
    return default


def _safe_bool(value: object, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    return default


def parse_policy_constraints(
    rules: dict[str, object] | None,
    preset: str | None = None,
) -> PolicyConstraints:
    """Normalize policy JSON rules and optional preset defaults into typed constraints."""
    preset_defaults = {
        "balanced": ObjectiveWeights(0.30, 0.20, 0.15, 0.25, 0.10),
        "cost_guardian": ObjectiveWeights(0.20, 0.40, 0.20, 0.12, 0.08),
        "sla_first": ObjectiveWeights(0.32, 0.08, 0.05, 0.45, 0.10),
    }
    base_weights = preset_defaults.get(preset or "balanced", ObjectiveWeights())
    if not rules:
        return PolicyConstraints(weights=base_weights)

    raw_weights = rules.get("weights")
    if isinstance(raw_weights, dict):
        t_w = max(0.0, _safe_float(raw_weights.get("throughput"), base_weights.throughput))
        c_w = max(0.0, _safe_float(raw_weights.get("cost"), base_weights.cost))
        e_w = max(0.0, _safe_float(raw_weights.get("energy"), base_weights.energy))
        s_w = max(0.0, _safe_float(raw_weights.get("sla"), base_weights.sla))
        f_w = max(0.0, _safe_float(raw_weights.get("fairness"), base_weights.fairness))
        total = t_w + c_w + e_w + s_w + f_w
        if total > 0:
            weights = ObjectiveWeights(
                throughput=t_w / total,
                cost=c_w / total,
                energy=e_w / total,
                sla=s_w / total,
                fairness=f_w / total,
            )
        else:
            weights = base_weights
    else:
        weights = base_weights

    return PolicyConstraints(
        max_hourly_cost=max(0.0, _safe_float(rules.get("max_hourly_cost"), 9999.0)),
        max_power_kw=max(0.0, _safe_float(rules.get("max_power_kw"), 9999.0)),
        min_deadline_success=min(
            1.0, max(0.0, _safe_float(rules.get("min_deadline_success"), 0.0))
        ),
        allow_preemption=_safe_bool(rules.get("allow_preemption"), True),
        allow_autonomous_low_risk=_safe_bool(
            rules.get("allow_autonomous_low_risk"), True
        ),
        weights=weights,
    )


def compute_composite_score(
    metrics: dict[str, float],
    weights: ObjectiveWeights | None = None,
    violations: list[str] | None = None,
) -> float:
    """Single canonical objective score used by CP-SAT, decisions, and experiments."""
    w = weights or ObjectiveWeights()
    throughput_term = w.throughput * (
        metrics.get("jobs_placed", 0.0) * 65.0
        + metrics.get("queue_reduction", 0.0) * 0.15
    )
    sla_term = w.sla * (
        metrics.get("deadline_success", 0.0) * 160.0
        + metrics.get("priority_coverage", 0.0) * 140.0
    )
    fairness_term = w.fairness * (metrics.get("team_fairness", 0.0) * 100.0)
    cost_term = w.cost * (metrics.get("estimated_cost", 0.0) * 1.1)
    energy_term = w.energy * (
        metrics.get("energy_kwh", 0.0) * 0.8 + metrics.get("carbon_kg", 0.0) * 1.4
    )
    preemption_penalty = metrics.get("jobs_preempted", 0.0) * 45.0
    violation_penalty = len(violations or []) * 150.0
    return round(
        throughput_term
        + sla_term
        + fairness_term
        - cost_term
        - energy_term
        - preemption_penalty
        - violation_penalty,
        3,
    )


def _job_order(jobs: list[Job], strategy: str) -> list[Job]:
    if strategy == "priority":
        return sorted(jobs, key=lambda job: (-job.priority, job.deadline or 10**9))
    if strategy == "fair_share":
        return sorted(jobs, key=lambda job: (job.team, -job.queued_for, -job.priority))
    if strategy == "bin_packing":
        return sorted(jobs, key=lambda job: (-job.requested_gpus, -job.priority))
    if strategy == "deadline_aware":
        return sorted(
            jobs,
            key=lambda job: (job.deadline or 10**9, -job.priority, -job.queued_for),
        )
    return sorted(jobs, key=lambda job: (-job.queued_for, -job.priority))


def heuristic_plan(
    jobs: list[Job],
    capacities: list[Capacity],
    strategy: str,
    *,
    baseline: FleetBaseline | None = None,
) -> list[dict[str, object]]:
    """Place jobs greedily subject to hardware, residency, cluster power, and team quotas."""
    base = baseline or FleetBaseline()
    available_gpus = {node.id: node.free_gpus for node in capacities}
    available_cpu = {node.id: node.free_cpu_cores for node in capacities}
    available_mem = {node.id: node.free_host_memory_gb for node in capacities}
    cluster_power_kw: dict[str, float] = {}
    cluster_limit_kw: dict[str, float] = {}
    for node in capacities:
        cluster_power_kw.setdefault(node.cluster_id, node.cluster_running_power_kw)
        cluster_limit_kw[node.cluster_id] = min(
            cluster_limit_kw.get(node.cluster_id, node.cluster_power_limit_kw),
            node.cluster_power_limit_kw,
        )

    team_gpus = {team: b.running_gpus for team, b in base.team_budgets.items()}
    team_spent = {team: b.spent for team, b in base.team_budgets.items()}

    actions: list[dict[str, object]] = []
    for job in _job_order(jobs, strategy):
        budget = base.team_budgets.get(job.team)
        if (
            budget is not None
            and team_gpus.get(job.team, 0) + job.requested_gpus > budget.gpu_quota
        ):
            continue

        candidates: list[Capacity] = []
        for node in capacities:
            if available_gpus[node.id] < job.requested_gpus:
                continue
            if node.memory_gb < job.memory_gb:
                continue
            if available_cpu[node.id] < job.cpu_cores:
                continue
            if available_mem[node.id] < job.host_memory_gb:
                continue
            if job.data_residency and job.data_residency != node.region:
                continue
            added_kw = job.requested_gpus * node.power_watts / 1000.0
            if (
                cluster_power_kw[node.cluster_id] + added_kw
                > cluster_limit_kw[node.cluster_id] + 1e-6
            ):
                continue
            if budget is not None:
                job_cost = job.requested_gpus * (job.duration / 60.0) * node.hourly_cost
                if team_spent.get(job.team, 0.0) + job_cost > budget.monthly_budget + 1e-6:
                    continue
            candidates.append(node)

        if strategy == "bin_packing":
            candidates.sort(key=lambda node: available_gpus[node.id] - job.requested_gpus)
        else:
            candidates.sort(key=lambda node: (node.hourly_cost, -available_gpus[node.id]))

        if candidates:
            node = candidates[0]
            available_gpus[node.id] -= job.requested_gpus
            available_cpu[node.id] -= job.cpu_cores
            available_mem[node.id] -= job.host_memory_gb
            cluster_power_kw[node.cluster_id] += (
                job.requested_gpus * node.power_watts / 1000.0
            )
            if budget is not None:
                team_gpus[job.team] = team_gpus.get(job.team, 0) + job.requested_gpus
                team_spent[job.team] = (
                    team_spent.get(job.team, 0.0)
                    + job.requested_gpus * (job.duration / 60.0) * node.hourly_cost
                )
            actions.append(
                {
                    "action": "place",
                    "workload_id": job.id,
                    "node_id": node.id,
                    "requested_gpus": job.requested_gpus,
                }
            )
    return actions


def cp_sat_plan(
    jobs: list[Job],
    capacities: list[Capacity],
    timeout_seconds: float = 2.0,
    *,
    policy: PolicyConstraints | None = None,
    baseline: FleetBaseline | None = None,
) -> tuple[list[dict[str, object]], str]:
    """Optimize policy-weighted placement and preemption under full operational constraints."""
    if not jobs or not capacities:
        return [], "empty"

    pol = policy or PolicyConstraints()
    base = baseline or FleetBaseline()
    weights = pol.weights

    model = cp_model.CpModel()
    cap_by_id = {node.id: node for node in capacities}

    # Preemptible running jobs indexed by node and team.
    running_jobs = [r for r in base.running_jobs if r.preemptible]
    preempt_vars: dict[int, cp_model.IntVar] = {}
    for r_idx, _r_job in enumerate(running_jobs):
        var = model.new_bool_var(f"preempt_{r_idx}")
        preempt_vars[r_idx] = var
        if not pol.allow_preemption:
            model.add(var == 0)

    running_on_node: dict[str, list[tuple[int, RunningJob]]] = {}
    running_in_cluster: dict[str, list[tuple[int, RunningJob]]] = {}
    running_by_team: dict[str, list[tuple[int, RunningJob]]] = {}
    for r_idx, r_job in enumerate(running_jobs):
        running_on_node.setdefault(r_job.node_id, []).append((r_idx, r_job))
        running_in_cluster.setdefault(r_job.cluster_id, []).append((r_idx, r_job))
        running_by_team.setdefault(r_job.team, []).append((r_idx, r_job))

    placement: dict[tuple[int, int], cp_model.IntVar] = {}
    for job_index, job in enumerate(jobs):
        for node_index, node in enumerate(capacities):
            var = model.new_bool_var(f"place_{job_index}_{node_index}")
            placement[(job_index, node_index)] = var

            reclaimable_gpus = sum(
                r.requested_gpus for _, r in running_on_node.get(node.id, [])
            )
            reclaimable_cpu = sum(
                r.cpu_cores for _, r in running_on_node.get(node.id, [])
            )
            reclaimable_mem = sum(
                r.host_memory_gb for _, r in running_on_node.get(node.id, [])
            )
            residency_mismatch = bool(
                job.data_residency and job.data_residency != node.region
            )
            budget = base.team_budgets.get(job.team)
            exceeds_budget = False
            if budget is not None:
                job_cost = job.requested_gpus * (job.duration / 60.0) * node.hourly_cost
                exceeds_budget = budget.spent + job_cost > budget.monthly_budget + 1e-6

            if (
                job.memory_gb > node.memory_gb
                or job.requested_gpus > node.free_gpus + reclaimable_gpus
                or job.cpu_cores > node.free_cpu_cores + reclaimable_cpu
                or job.host_memory_gb > node.free_host_memory_gb + reclaimable_mem
                or residency_mismatch
                or exceeds_budget
            ):
                model.add(var == 0)

        model.add(
            sum(placement[(job_index, node_index)] for node_index in range(len(capacities)))
            <= 1
        )

    # Per-node GPU, CPU, and host RAM capacity constraints (with reclaimable preemptions).
    for node_index, node in enumerate(capacities):
        node_running = running_on_node.get(node.id, [])
        model.add(
            sum(
                placement[(job_index, node_index)] * jobs[job_index].requested_gpus
                for job_index in range(len(jobs))
            )
            <= node.free_gpus
            + sum(preempt_vars[r_idx] * r_job.requested_gpus for r_idx, r_job in node_running)
        )
        if any(job.cpu_cores > 0 for job in jobs):
            model.add(
                sum(
                    placement[(job_index, node_index)] * jobs[job_index].cpu_cores
                    for job_index in range(len(jobs))
                )
                <= node.free_cpu_cores
                + sum(preempt_vars[r_idx] * r_job.cpu_cores for r_idx, r_job in node_running)
            )
        if any(job.host_memory_gb > 0 for job in jobs):
            model.add(
                sum(
                    placement[(job_index, node_index)] * jobs[job_index].host_memory_gb
                    for job_index in range(len(jobs))
                )
                <= node.free_host_memory_gb
                + sum(
                    preempt_vars[r_idx] * r_job.host_memory_gb
                    for r_idx, r_job in node_running
                )
            )

    # Per-cluster power limit constraints (in Watts for integer exactness).
    nodes_by_cluster: dict[str, list[tuple[int, Capacity]]] = {}
    for node_index, node in enumerate(capacities):
        nodes_by_cluster.setdefault(node.cluster_id, []).append((node_index, node))
    for cluster_id, cluster_nodes in nodes_by_cluster.items():
        limit_w = int(
            min(node.cluster_power_limit_kw for _, node in cluster_nodes) * 1000
        )
        if limit_w >= 9_000_000:
            continue
        running_w = int(cluster_nodes[0][1].cluster_running_power_kw * 1000)
        cluster_running = running_in_cluster.get(cluster_id, [])
        max_reclaim_w = sum(int(r_job.power_watts) for _, r_job in cluster_running)
        if running_w - max_reclaim_w <= limit_w:
            model.add(
                running_w
                - sum(
                    preempt_vars[r_idx] * int(r_job.power_watts)
                    for r_idx, r_job in cluster_running
                )
                + sum(
                    placement[(job_index, node_index)]
                    * int(jobs[job_index].requested_gpus * node.power_watts)
                    for job_index in range(len(jobs))
                    for node_index, node in cluster_nodes
                )
                <= limit_w
            )

    # Per-team GPU quota & monthly budget constraints.
    jobs_by_team: dict[str, list[int]] = {}
    for job_index, job in enumerate(jobs):
        jobs_by_team.setdefault(job.team, []).append(job_index)
    for team_slug, budget in base.team_budgets.items():
        team_job_indices = jobs_by_team.get(team_slug, [])
        if not team_job_indices:
            continue
        team_running = running_by_team.get(team_slug, [])
        max_reclaim_gpus = sum(r_job.requested_gpus for _, r_job in team_running)
        if budget.running_gpus - max_reclaim_gpus <= budget.gpu_quota:
            model.add(
                budget.running_gpus
                - sum(
                    preempt_vars[r_idx] * r_job.requested_gpus
                    for r_idx, r_job in team_running
                )
                + sum(
                    placement[(job_index, node_index)] * jobs[job_index].requested_gpus
                    for job_index in team_job_indices
                    for node_index in range(len(capacities))
                )
                <= budget.gpu_quota
            )
        remaining_budget_cents = max(
            0, int((budget.monthly_budget - budget.spent) * 100)
        )
        model.add(
            sum(
                placement[(job_index, node_index)]
                * int(
                    jobs[job_index].requested_gpus
                    * (jobs[job_index].duration / 60.0)
                    * capacities[node_index].hourly_cost
                    * 100
                )
                for job_index in team_job_indices
                for node_index in range(len(capacities))
            )
            <= remaining_budget_cents
        )

    # Policy hard bounds: max_hourly_cost (cents/hr) and max_power_kw (Watts).
    running_cost_cents = int(round(base.running_hourly_cost * 100))
    max_cost_cents = int(round(pol.max_hourly_cost * 100))
    reclaimable_cost_cents = sum(
        int(round(r_job.hourly_cost * 100)) for r_job in running_jobs
    )
    if pol.max_hourly_cost < 9000.0:
        if running_cost_cents - reclaimable_cost_cents <= max_cost_cents:
            model.add(
                running_cost_cents
                - sum(
                    preempt_vars[r_idx] * int(round(r_job.hourly_cost * 100))
                    for r_idx, r_job in enumerate(running_jobs)
                )
                + sum(
                    placement[(job_index, node_index)]
                    * int(round(jobs[job_index].requested_gpus * node.hourly_cost * 100))
                    for job_index in range(len(jobs))
                    for node_index, node in enumerate(capacities)
                )
                <= max_cost_cents
            )
        else:
            # Already over cost limit with non-preemptible load; do not add new spend.
            model.add(
                sum(
                    placement[(job_index, node_index)]
                    for job_index in range(len(jobs))
                    for node_index in range(len(capacities))
                )
                == 0
            )

    running_power_w = int(round(base.running_power_kw * 1000))
    max_power_w = int(round(pol.max_power_kw * 1000))
    reclaimable_power_w = sum(int(round(r_job.power_watts)) for r_job in running_jobs)
    if pol.max_power_kw < 9000.0:
        if running_power_w - reclaimable_power_w <= max_power_w:
            model.add(
                running_power_w
                - sum(
                    preempt_vars[r_idx] * int(round(r_job.power_watts))
                    for r_idx, r_job in enumerate(running_jobs)
                )
                + sum(
                    placement[(job_index, node_index)]
                    * int(round(jobs[job_index].requested_gpus * node.power_watts))
                    for job_index in range(len(jobs))
                    for node_index, node in enumerate(capacities)
                )
                <= max_power_w
            )
        else:
            model.add(
                sum(
                    placement[(job_index, node_index)]
                    for job_index in range(len(jobs))
                    for node_index in range(len(capacities))
                )
                == 0
            )

    # Team fairness auxiliary indicators so CP-SAT explicitly values serving distinct teams.
    all_teams = sorted(jobs_by_team.keys())
    team_served: dict[str, cp_model.IntVar] = {}
    for team_slug in all_teams:
        served = model.new_bool_var(f"team_served_{team_slug}")
        team_served[team_slug] = served
        team_placements = [
            placement[(job_index, node_index)]
            for job_index in jobs_by_team[team_slug]
            for node_index in range(len(capacities))
        ]
        model.add(sum(team_placements) >= served)
        model.add(sum(team_placements) <= len(team_placements) * served)

    # Unified policy-weighted objective (scaled x1000 for integer CP-SAT precision).
    total_priority = max(sum(job.priority for job in jobs), 1)
    n_jobs = max(len(jobs), 1)
    n_teams = max(len(all_teams), 1)
    objective_terms: list[cp_model.LinearExpr] = []

    for _team_slug, served in team_served.items():
        fairness_bonus = int(round(weights.fairness * (100.0 / n_teams) * 1000))
        if fairness_bonus > 0:
            objective_terms.append(served * fairness_bonus)

    for job_index, job in enumerate(jobs):
        meets_deadline = job.deadline is None or job.duration <= max(0, job.deadline)
        sla_component = (
            (160.0 / n_jobs if meets_deadline else -40.0 / n_jobs)
            + 140.0 * (job.priority / total_priority)
        )
        throughput_component = 65.0 + 0.15 * job.queued_for
        job_gain = weights.throughput * throughput_component + weights.sla * sla_component

        for node_index, node in enumerate(capacities):
            gpu_hours = job.requested_gpus * (job.duration / 60.0)
            est_cost = gpu_hours * node.hourly_cost
            est_energy = gpu_hours * node.power_watts / 1000.0
            est_carbon_kg = est_energy * node.carbon_intensity / 1000.0
            resource_penalty = weights.cost * (est_cost * 1.1) + weights.energy * (
                est_energy * 0.8 + est_carbon_kg * 1.4
            )
            net_coeff = int(round((job_gain - resource_penalty) * 1000))
            if net_coeff != 0:
                objective_terms.append(placement[(job_index, node_index)] * net_coeff)

    for r_idx, r_job in enumerate(running_jobs):
        # Penalize preemption enough to avoid churn unless urgent work gains more value.
        eviction_penalty = (
            45.0
            + weights.sla * (r_job.priority * 1.3)
            + (0.0 if r_job.checkpointable else 35.0)
        )
        eviction_coeff = int(round(eviction_penalty * 1000))
        objective_terms.append(preempt_vars[r_idx] * (-eviction_coeff))

    model.maximize(sum(objective_terms))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = timeout_seconds
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 42
    status = solver.solve(model)
    status_name = solver.status_name(status).lower()
    if status not in {cp_model.OPTIMAL, cp_model.FEASIBLE}:
        return (
            heuristic_plan(jobs, capacities, "priority", baseline=base),
            f"fallback:{status_name}",
        )

    actions: list[dict[str, object]] = []
    for r_idx, r_job in enumerate(running_jobs):
        if solver.value(preempt_vars[r_idx]):
            actions.append(
                {
                    "action": "preempt",
                    "workload_id": r_job.id,
                    "node_id": r_job.node_id,
                    "requested_gpus": r_job.requested_gpus,
                    "checkpointable": r_job.checkpointable,
                }
            )
    for job_index, job in enumerate(jobs):
        for node_index, node in enumerate(capacities):
            if solver.value(placement[(job_index, node_index)]) and node.id in cap_by_id:
                actions.append(
                    {
                        "action": "place",
                        "workload_id": job.id,
                        "node_id": node.id,
                        "requested_gpus": job.requested_gpus,
                    }
                )
    return actions, status_name


def score_plan(
    actions: list[dict[str, object]],
    jobs: list[Job],
    capacities: list[Capacity],
    *,
    baseline: FleetBaseline | None = None,
) -> dict[str, float]:
    """Return comparable, physically consistent plan metrics."""
    base = baseline or FleetBaseline()
    jobs_by_id = {job.id: job for job in jobs}
    nodes_by_id = {node.id: node for node in capacities}
    running_by_id = {r.id: r for r in base.running_jobs}

    place_actions = [
        action
        for action in actions
        if action.get("action", "place") == "place"
        and str(action.get("workload_id")) in jobs_by_id
        and str(action.get("node_id")) in nodes_by_id
    ]
    preempt_actions = [
        action
        for action in actions
        if action.get("action") == "preempt"
        and str(action.get("workload_id")) in running_by_id
    ]

    placed = [jobs_by_id[str(action["workload_id"])] for action in place_actions]
    preempted = [running_by_id[str(action["workload_id"])] for action in preempt_actions]

    gpu_hours = sum(job.requested_gpus * job.duration / 60 for job in placed)
    cost = sum(
        jobs_by_id[str(action["workload_id"])].requested_gpus
        * jobs_by_id[str(action["workload_id"])].duration
        / 60
        * nodes_by_id[str(action["node_id"])].hourly_cost
        for action in place_actions
    )
    placed_hourly_cost = sum(
        jobs_by_id[str(action["workload_id"])].requested_gpus
        * nodes_by_id[str(action["node_id"])].hourly_cost
        for action in place_actions
    )
    preempted_hourly_cost = sum(r.hourly_cost for r in preempted)
    hourly_cost_rate = max(
        0.0, base.running_hourly_cost - preempted_hourly_cost + placed_hourly_cost
    )

    energy = sum(
        jobs_by_id[str(action["workload_id"])].requested_gpus
        * jobs_by_id[str(action["workload_id"])].duration
        / 60
        * nodes_by_id[str(action["node_id"])].power_watts
        / 1000
        for action in place_actions
    )
    placed_power_kw = sum(
        jobs_by_id[str(action["workload_id"])].requested_gpus
        * nodes_by_id[str(action["node_id"])].power_watts
        / 1000
        for action in place_actions
    )
    preempted_power_kw = sum(r.power_watts / 1000 for r in preempted)
    power_kw = max(0.0, base.running_power_kw - preempted_power_kw + placed_power_kw)

    carbon_kg = sum(
        (
            jobs_by_id[str(action["workload_id"])].requested_gpus
            * jobs_by_id[str(action["workload_id"])].duration
            / 60
            * nodes_by_id[str(action["node_id"])].power_watts
            / 1000
        )
        * (nodes_by_id[str(action["node_id"])].carbon_intensity / 1000)
        for action in place_actions
    )

    deadlines_met = sum(
        1
        for job in placed
        if job.deadline is None or job.duration <= max(0, job.deadline)
    )
    queue_reduction = sum(job.queued_for for job in placed)
    total_priority = sum(job.priority for job in jobs)
    priority_coverage = sum(job.priority for job in placed) / max(total_priority, 1)
    all_teams = {job.team for job in jobs}
    served_teams = {job.team for job in placed}
    return {
        "jobs_placed": float(len(placed)),
        "jobs_preempted": float(len(preempted)),
        "gpu_hours": round(gpu_hours, 3),
        "estimated_cost": round(cost, 2),
        "hourly_cost_rate": round(hourly_cost_rate, 2),
        "energy_kwh": round(energy, 3),
        "power_kw": round(power_kw, 3),
        "carbon_kg": round(carbon_kg, 3),
        "deadline_success": round(deadlines_met / max(len(placed), 1), 3),
        "queue_reduction": float(queue_reduction),
        "priority_coverage": round(priority_coverage, 3),
        "team_fairness": round(len(served_teams) / max(len(all_teams), 1), 3),
    }
