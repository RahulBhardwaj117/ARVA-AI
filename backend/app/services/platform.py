"""Application service for the simulation-first ARVA closed loop."""

import random
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.inspection import inspect
from sqlalchemy.orm import Session

from app.events import publish_event
from app.models.domain import (
    AuditLog,
    CandidatePlan,
    Checkpoint,
    Cluster,
    Decision,
    Experiment,
    Forecast,
    GPUProfile,
    Incident,
    MetricSample,
    ModelVersion,
    Node,
    Policy,
    Risk,
    Simulation,
    SimulationStatus,
    Team,
    Workload,
    WorkloadStatus,
)
from app.models.organization import DeploymentMode, Organization
from app.models.user import User
from app.services.forecasting import STATIONARY_FEATURES, forecast_series
from app.services.optimization import (
    Capacity,
    FleetBaseline,
    Job,
    PolicyConstraints,
    RunningJob,
    TeamBudget,
    compute_composite_score,
    cp_sat_plan,
    heuristic_plan,
    parse_policy_constraints,
    score_plan,
)

SCHEDULERS = ["fifo", "priority", "fair_share", "bin_packing", "deadline_aware"]


def entity_dict(entity: Any) -> dict[str, Any]:
    """Serialize a mapped entity without exposing SQLAlchemy internal state."""
    return {
        attribute.key: getattr(entity, attribute.key)
        for attribute in inspect(entity).mapper.column_attrs
    }


def audit(
    session: Session,
    organization_id: uuid.UUID,
    *,
    actor: User | None,
    action: str,
    target_type: str,
    target_id: str | None = None,
    outcome: str = "success",
    details: dict[str, object] | None = None,
) -> AuditLog:
    """Append one organization-scoped governance event."""
    entry = AuditLog(
        organization_id=organization_id,
        actor_id=actor.id if actor else None,
        actor_email=actor.email if actor else "system@arva.local",
        action=action,
        target_type=target_type,
        target_id=target_id,
        outcome=outcome,
        details=details or {},
    )
    session.add(entry)
    return entry


def seed_environment(session: Session, organization: Organization) -> None:
    """Create the deterministic, idempotent MVP environment."""
    organization.deployment_mode = DeploymentMode.SIMULATION
    rng = random.Random(42)

    teams = session.scalars(
        select(Team).where(Team.organization_id == organization.id)
    ).all()
    if not teams:
        teams = [
            Team(
                organization_id=organization.id,
                name=name,
                slug=slug,
                gpu_quota=quota,
                weight=weight,
                monthly_budget=budget,
            )
            for name, slug, quota, weight, budget in [
                ("Foundation Models", "foundation-models", 28, 1.5, 45000),
                ("Applied AI", "applied-ai", 18, 1.2, 28000),
                ("Research Lab", "research-lab", 12, 1.0, 18000),
            ]
        ]
        session.add_all(teams)
        session.flush()

    profiles = session.scalars(
        select(GPUProfile).where(GPUProfile.organization_id == organization.id)
    ).all()
    if not profiles:
        profiles = [
            GPUProfile(
                organization_id=organization.id,
                name=name,
                memory_gb=memory,
                compute_score=compute,
                power_watts=power,
                hourly_cost=cost,
                energy_efficiency=efficiency,
            )
            for name, memory, compute, power, cost, efficiency in [
                ("NVIDIA H100 80GB", 80, 9.5, 700, 4.75, 13.6),
                ("NVIDIA A100 80GB", 80, 7.4, 400, 3.25, 18.5),
                ("NVIDIA L40S 48GB", 48, 5.7, 350, 1.95, 16.3),
            ]
        ]
        session.add_all(profiles)
        session.flush()

    clusters = session.scalars(
        select(Cluster).where(Cluster.organization_id == organization.id)
    ).all()
    if not clusters:
        clusters = [
            Cluster(
                organization_id=organization.id,
                name=name,
                region=region,
                provider=provider,
                carbon_intensity=carbon,
                power_limit_kw=limit,
                labels={"tier": tier, "environment": "simulation"},
            )
            for name, region, provider, carbon, limit, tier in [
                ("Atlas Primary", "us-east-1", "AWS", 365, 48, "production"),
                ("Helios Efficient", "eu-north-1", "Azure", 82, 34, "green"),
                ("Orion Research", "ap-south-1", "GCP", 510, 28, "research"),
            ]
        ]
        session.add_all(clusters)
        session.flush()

    nodes = session.scalars(
        select(Node).where(Node.organization_id == organization.id)
    ).all()
    if not nodes:
        nodes = []
        for cluster_index, cluster in enumerate(clusters):
            for node_index in range(5):
                profile = profiles[(cluster_index + node_index) % len(profiles)]
                nodes.append(
                    Node(
                        organization_id=organization.id,
                        cluster_id=cluster.id,
                        gpu_profile_id=profile.id,
                        name=f"{cluster.name.split()[0].lower()}-gpu-{node_index + 1:02d}",
                        gpu_count=8 if profile.memory_gb == 80 else 4,
                        cpu_cores=96,
                        memory_gb=768,
                        temperature_c=36 + rng.random() * 5,
                        labels={
                            "rack": f"r{cluster_index + 1}",
                            "accelerator": profile.name,
                        },
                    )
                )
        session.add_all(nodes)
        session.flush()

    policy = session.scalar(
        select(Policy).where(
            Policy.organization_id == organization.id,
            Policy.is_active.is_(True),
        )
    )
    if policy is None:
        presets = [
            (
                "Balanced Operations",
                "balanced",
                {
                    "max_hourly_cost": 180,
                    "max_power_kw": 95,
                    "min_deadline_success": 0.9,
                    "allow_preemption": True,
                    "allow_autonomous_low_risk": True,
                    "weights": {
                        "throughput": 0.3,
                        "cost": 0.2,
                        "energy": 0.15,
                        "sla": 0.25,
                        "fairness": 0.1,
                    },
                },
            ),
            (
                "Cost Guardian",
                "cost_guardian",
                {
                    "max_hourly_cost": 110,
                    "max_power_kw": 100,
                    "min_deadline_success": 0.82,
                    "allow_preemption": True,
                    "allow_autonomous_low_risk": True,
                    "weights": {
                        "throughput": 0.2,
                        "cost": 0.4,
                        "energy": 0.2,
                        "sla": 0.12,
                        "fairness": 0.08,
                    },
                },
            ),
            (
                "SLA First",
                "sla_first",
                {
                    "max_hourly_cost": 240,
                    "max_power_kw": 120,
                    "min_deadline_success": 0.97,
                    "allow_preemption": False,
                    "allow_autonomous_low_risk": False,
                    "weights": {
                        "throughput": 0.32,
                        "cost": 0.08,
                        "energy": 0.05,
                        "sla": 0.45,
                        "fairness": 0.1,
                    },
                },
            ),
        ]
        policies = [
            Policy(
                organization_id=organization.id,
                name=name,
                description=f"ARVA {name.lower()} policy preset.",
                preset=preset,
                is_active=index == 0,
                rules=rules,
            )
            for index, (name, preset, rules) in enumerate(presets)
        ]
        session.add_all(policies)
        session.flush()
        organization.active_policy_id = str(policies[0].id)

    simulation = session.scalar(
        select(Simulation).where(Simulation.organization_id == organization.id)
    )
    if simulation is None:
        session.add(
            Simulation(
                organization_id=organization.id,
                name="ARVA deterministic operations twin",
                seed=42,
                scheduler="arva_optimizer",
                scenario={
                    "arrival_pattern": "diurnal_bursty",
                    "checkpoint_interval": 15,
                    "duration_minutes": 1440,
                },
            )
        )

    workload_count = session.scalar(
        select(func.count(Workload.id)).where(Workload.organization_id == organization.id)
    )
    if not workload_count:
        workload_types = [
            "llm_training",
            "fine_tuning",
            "batch_inference",
            "real_time_inference",
            "embedding",
            "research_notebook",
        ]
        workloads: list[Workload] = []
        for index in range(200):
            workload_type = rng.choice(workload_types)
            priority = rng.choice([25, 40, 50, 65, 80, 95])
            requested_gpus = (
                rng.choice([4, 8])
                if workload_type == "llm_training"
                else rng.choice([1, 1, 2, 4])
            )
            duration = rng.randint(20, 360)
            arrival = int((index / 200) * 720) + rng.randint(0, 18)
            deadline = arrival + duration + rng.randint(30, 240) if priority >= 65 else None
            workloads.append(
                Workload(
                    organization_id=organization.id,
                    team_id=teams[index % len(teams)].id,
                    name=f"{workload_type.replace('_', ' ').title()} #{index + 1:03d}",
                    workload_type=workload_type,
                    priority=priority,
                    requested_gpus=requested_gpus,
                    min_gpu_memory_gb=48 if requested_gpus >= 4 else 24,
                    duration_minutes=duration,
                    remaining_minutes=duration,
                    arrival_minute=arrival,
                    deadline_minute=deadline,
                    preemptible=workload_type not in {"real_time_inference"},
                    checkpointable=workload_type
                    in {"llm_training", "fine_tuning", "batch_inference"},
                    constraints={
                        "source": "seed",
                        "data_residency": None,
                        "max_retries": 2,
                    },
                )
            )
        session.add_all(workloads)

    model_count = session.scalar(
        select(func.count(ModelVersion.id)).where(
            ModelVersion.organization_id == organization.id
        )
    )
    if not model_count:
        session.add_all(
            [
                ModelVersion(
                    organization_id=organization.id,
                    name=f"{task.replace('_', ' ').title()} Forecaster",
                    task=task,
                    algorithm="adaptive_baseline",
                    version="1.0.0",
                    metrics={"mae": 0, "rmse": 0, "coverage": 0},
                    feature_names=list(STATIONARY_FEATURES),
                )
                for task in [
                    "gpu_utilization",
                    "queue_depth",
                    "hourly_cost_rate",
                    "failure_probability",
                ]
            ]
        )
    audit(
        session,
        organization.id,
        actor=None,
        action="environment.seeded",
        target_type="organization",
        target_id=str(organization.id),
        details={"clusters": 3, "nodes": 15, "workloads": 200, "seed": 42},
    )


class PlatformService:
    """Coordinate persistence, simulation, forecasts, risk, and decisions."""

    def __init__(self, session: Session, organization_id: uuid.UUID) -> None:
        self.session = session
        self.organization_id = organization_id

    def _all(self, model: type[Any], *, limit: int | None = 500) -> list[Any]:
        stmt = (
            select(model)
            .where(model.organization_id == self.organization_id)
            .order_by(model.created_at.desc())
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        return list(self.session.scalars(stmt))

    def list_entities(self, model: type[Any], *, limit: int = 500) -> list[dict[str, Any]]:
        return [entity_dict(entity) for entity in self._all(model, limit=limit)]

    def get_entity(self, model: type[Any], entity_id: uuid.UUID) -> Any | None:
        return self.session.scalar(
            select(model).where(
                model.id == entity_id,
                model.organization_id == self.organization_id,
            )
        )

    def active_simulation(self, *, for_update: bool = False) -> Simulation:
        stmt = (
            select(Simulation)
            .where(Simulation.organization_id == self.organization_id)
            .order_by(Simulation.created_at)
        )
        if for_update:
            stmt = stmt.with_for_update()
        simulation = self.session.scalar(stmt)
        if simulation is None:
            simulation = Simulation(
                organization_id=self.organization_id,
                name="ARVA operations twin",
                scenario={"checkpoint_interval": 15},
            )
            self.session.add(simulation)
            self.session.flush()
        return simulation

    def _organization(self) -> Organization:
        organization = self.session.get(Organization, self.organization_id)
        assert organization is not None
        return organization

    def _active_policy(self) -> Policy | None:
        return self.session.scalar(
            select(Policy).where(
                Policy.organization_id == self.organization_id,
                Policy.is_active.is_(True),
            )
        )

    def _policy_constraints(self) -> PolicyConstraints:
        policy = self._active_policy()
        if policy is None:
            return PolicyConstraints()
        return parse_policy_constraints(policy.rules, policy.preset)

    def _live_burn_metrics(self) -> dict[str, float]:
        nodes = {node.id: node for node in self._all(Node, limit=None)}
        profiles = {profile.id: profile for profile in self._all(GPUProfile, limit=None)}
        clusters = {cluster.id: cluster for cluster in self._all(Cluster, limit=None)}
        workloads = self._all(Workload, limit=None)
        running = [w for w in workloads if w.status == WorkloadStatus.RUNNING.value]

        hourly_cost_rate = 0.0
        power_kw = 0.0
        carbon_kg_per_hr = 0.0
        for w in running:
            node = nodes.get(w.node_id) if w.node_id else None
            if node is None:
                continue
            profile = profiles[node.gpu_profile_id]
            cluster = clusters.get(node.cluster_id)
            job_kw = w.requested_gpus * profile.power_watts / 1000.0
            hourly_cost_rate += w.requested_gpus * profile.hourly_cost
            power_kw += job_kw
            carbon_intensity = cluster.carbon_intensity if cluster else 350.0
            carbon_kg_per_hr += job_kw * (carbon_intensity / 1000.0)
        return {
            "hourly_cost_rate": round(hourly_cost_rate, 2),
            "power_kw": round(power_kw, 3),
            "carbon_kg_per_hr": round(carbon_kg_per_hr, 3),
        }

    def summary(self) -> dict[str, Any]:
        nodes = self._all(Node, limit=None)
        workloads = self._all(Workload, limit=None)
        total_gpus = sum(node.gpu_count for node in nodes if node.status != "failed")
        allocated = sum(node.allocated_gpus for node in nodes)
        running = [w for w in workloads if w.status == WorkloadStatus.RUNNING.value]
        queued = [w for w in workloads if w.status == WorkloadStatus.QUEUED.value]
        completed = [w for w in workloads if w.status == WorkloadStatus.COMPLETED.value]
        failed_count = sum(w.status == WorkloadStatus.FAILED.value for w in workloads)
        open_risks = [risk for risk in self._all(Risk, limit=None) if risk.status == "open"]
        incidents = [
            incident
            for incident in self._all(Incident, limit=None)
            if incident.status != "resolved"
        ]
        simulation = self.active_simulation()
        burn = self._live_burn_metrics()
        policy = self._active_policy()

        ready_temps = [n.temperature_c for n in nodes if n.status == "ready"]
        max_temp = max(ready_temps) if ready_temps else 38.0
        thermal_stress = max(0.0, (max_temp - 74.0) / 20.0)
        incident_stress = min(0.55, len(incidents) * 0.35)
        retry_events = sum(max(0, w.attempts - 1) for w in workloads)
        retry_stress = min(
            0.25, (failed_count * 2 + retry_events) / max(len(workloads), 1)
        )
        failure_probability = round(
            min(0.99, thermal_stress * 0.35 + incident_stress + retry_stress),
            4,
        )

        return {
            "simulation": entity_dict(simulation),
            "clusters": len(self._all(Cluster, limit=None)),
            "nodes": len(nodes),
            "healthy_nodes": sum(node.status == "ready" for node in nodes),
            "failed_nodes": sum(node.status == "failed" for node in nodes),
            "gpu_capacity": total_gpus,
            "allocated_gpus": allocated,
            "gpu_utilization": round(100 * allocated / max(total_gpus, 1), 1),
            "workloads": {
                "total": len(workloads),
                "queued": len(queued),
                "running": len(running),
                "completed": len(completed),
                "failed": failed_count,
            },
            "cost": round(sum(w.cost_accrued for w in workloads), 2),
            "energy_kwh": round(sum(w.energy_kwh for w in workloads), 2),
            "hourly_cost_rate": burn["hourly_cost_rate"],
            "power_kw": burn["power_kw"],
            "carbon_kg_per_hr": burn["carbon_kg_per_hr"],
            "failure_probability": failure_probability,
            "active_policy": policy.name if policy else None,
            "sla_success": round(
                100
                * sum(
                    w.deadline_minute is None
                    or simulation.current_minute <= w.deadline_minute
                    for w in completed
                )
                / max(len(completed), 1),
                1,
            ),
            "open_risks": len(open_risks),
            "critical_risks": sum(risk.severity == "critical" for risk in open_risks),
            "active_incidents": len(incidents),
            "recent_decisions": self.list_entities(Decision, limit=5),
        }

    def _planner_inputs(
        self,
        minute: int,
        *,
        full_ready_capacity: bool = False,
        include_running: bool = False,
    ) -> tuple[list[Job], list[Capacity], FleetBaseline]:
        team_records = self._all(Team, limit=None)
        teams = {str(team.id): team.slug for team in team_records}
        profiles = {profile.id: profile for profile in self._all(GPUProfile, limit=None)}
        clusters = {cluster.id: cluster for cluster in self._all(Cluster, limit=None)}
        nodes = self._all(Node, limit=None)
        nodes_by_id = {node.id: node for node in nodes}
        workloads = self._all(Workload, limit=None)

        jobs: list[Job] = []
        running_jobs: list[RunningJob] = []
        running_cpu_by_node: dict[uuid.UUID, int] = {}
        running_mem_by_node: dict[uuid.UUID, int] = {}
        running_power_by_cluster: dict[uuid.UUID, float] = {}
        team_running_gpus: dict[str, int] = {}
        team_spent: dict[str, float] = {}
        running_hourly_cost = 0.0
        running_power_kw = 0.0

        for workload in workloads:
            team_slug = teams.get(str(workload.team_id), "unknown")
            team_spent[team_slug] = team_spent.get(team_slug, 0.0) + workload.cost_accrued
            cpu_req = int(workload.constraints.get("cpu_cores", workload.requested_gpus * 8))
            mem_req = int(
                workload.constraints.get("host_memory_gb", workload.requested_gpus * 32)
            )
            residency = workload.constraints.get("data_residency")
            residency_str = str(residency) if isinstance(residency, str) and residency else None

            is_queued_target = workload.status == WorkloadStatus.QUEUED.value or (
                include_running and workload.status == WorkloadStatus.RUNNING.value
            )
            if is_queued_target:
                jobs.append(
                    Job(
                        id=str(workload.id),
                        requested_gpus=workload.requested_gpus,
                        memory_gb=workload.min_gpu_memory_gb,
                        priority=workload.priority,
                        duration=max(1, workload.remaining_minutes),
                        deadline=(
                            workload.deadline_minute - minute
                            if workload.deadline_minute is not None
                            else None
                        ),
                        team=team_slug,
                        queued_for=max(0, minute - workload.arrival_minute),
                        cpu_cores=cpu_req,
                        host_memory_gb=mem_req,
                        data_residency=residency_str,
                        preemptible=workload.preemptible,
                        checkpointable=workload.checkpointable,
                    )
                )
            elif (
                not include_running
                and workload.status == WorkloadStatus.RUNNING.value
                and workload.node_id is not None
            ):
                node = nodes_by_id.get(workload.node_id)
                if node is None:
                    continue
                profile = profiles[node.gpu_profile_id]
                job_hourly = workload.requested_gpus * profile.hourly_cost
                job_power_w = workload.requested_gpus * profile.power_watts
                running_hourly_cost += job_hourly
                running_power_kw += job_power_w / 1000.0
                running_cpu_by_node[node.id] = running_cpu_by_node.get(node.id, 0) + cpu_req
                running_mem_by_node[node.id] = running_mem_by_node.get(node.id, 0) + mem_req
                running_power_by_cluster[node.cluster_id] = (
                    running_power_by_cluster.get(node.cluster_id, 0.0)
                    + job_power_w / 1000.0
                )
                team_running_gpus[team_slug] = (
                    team_running_gpus.get(team_slug, 0) + workload.requested_gpus
                )
                running_jobs.append(
                    RunningJob(
                        id=str(workload.id),
                        node_id=str(node.id),
                        cluster_id=str(node.cluster_id),
                        requested_gpus=workload.requested_gpus,
                        priority=workload.priority,
                        remaining_minutes=workload.remaining_minutes,
                        deadline=(
                            workload.deadline_minute - minute
                            if workload.deadline_minute is not None
                            else None
                        ),
                        team=team_slug,
                        hourly_cost=job_hourly,
                        power_watts=job_power_w,
                        cpu_cores=cpu_req,
                        host_memory_gb=mem_req,
                        preemptible=workload.preemptible,
                        checkpointable=workload.checkpointable,
                    )
                )

        team_budgets: dict[str, TeamBudget] = {}
        for team in team_records:
            team_budgets[team.slug] = TeamBudget(
                team=team.slug,
                gpu_quota=team.gpu_quota,
                running_gpus=0 if include_running else team_running_gpus.get(team.slug, 0),
                monthly_budget=team.monthly_budget,
                spent=team_spent.get(team.slug, 0.0),
            )

        capacities: list[Capacity] = []
        for node in nodes:
            if node.status != "ready":
                continue
            cluster = clusters.get(node.cluster_id)
            profile = profiles[node.gpu_profile_id]
            free_gpus = (
                node.gpu_count
                if full_ready_capacity
                else max(0, node.gpu_count - node.allocated_gpus)
            )
            free_cpu = (
                node.cpu_cores
                if full_ready_capacity
                else max(0, node.cpu_cores - running_cpu_by_node.get(node.id, 0))
            )
            free_mem = (
                node.memory_gb
                if full_ready_capacity
                else max(0, node.memory_gb - running_mem_by_node.get(node.id, 0))
            )
            capacities.append(
                Capacity(
                    id=str(node.id),
                    free_gpus=free_gpus,
                    memory_gb=profile.memory_gb,
                    hourly_cost=profile.hourly_cost,
                    power_watts=profile.power_watts,
                    cluster_id=str(node.cluster_id),
                    region=cluster.region if cluster else "global",
                    carbon_intensity=cluster.carbon_intensity if cluster else 350.0,
                    cluster_power_limit_kw=cluster.power_limit_kw if cluster else 9999.0,
                    cluster_running_power_kw=(
                        0.0
                        if full_ready_capacity
                        else running_power_by_cluster.get(node.cluster_id, 0.0)
                    ),
                    free_cpu_cores=free_cpu,
                    free_host_memory_gb=free_mem,
                )
            )

        baseline = FleetBaseline(
            running_hourly_cost=0.0 if include_running else round(running_hourly_cost, 4),
            running_power_kw=0.0 if include_running else round(running_power_kw, 4),
            running_jobs=tuple(running_jobs),
            team_budgets=team_budgets,
        )
        return jobs, capacities, baseline

    def _execute_actions(
        self,
        actions: list[dict[str, object]],
        *,
        minute: int | None = None,
    ) -> dict[str, int]:
        sim_minute = minute if minute is not None else self.active_simulation().current_minute
        workloads = {str(item.id): item for item in self._all(Workload, limit=None)}
        nodes = {str(item.id): item for item in self._all(Node, limit=None)}
        clusters = {item.id: item for item in self._all(Cluster, limit=None)}
        profiles = {p.id: p for p in self._all(GPUProfile, limit=None)}

        cluster_power_kw: dict[uuid.UUID, float] = {cid: 0.0 for cid in clusters}
        for w in workloads.values():
            if w.status == WorkloadStatus.RUNNING.value and w.node_id is not None:
                n = nodes.get(str(w.node_id))
                if n is not None:
                    p = profiles[n.gpu_profile_id]
                    cluster_power_kw[n.cluster_id] = (
                        cluster_power_kw.get(n.cluster_id, 0.0)
                        + w.requested_gpus * p.power_watts / 1000.0
                    )

        preempted = 0
        placed = 0
        skipped_stale = 0
        rejected_capacity = 0

        # Execute preemptions first to release GPUs and cluster power cleanly.
        for action in actions:
            if action.get("action") != "preempt":
                continue
            workload = workloads.get(str(action.get("workload_id")))
            if workload is None or workload.status != WorkloadStatus.RUNNING.value:
                skipped_stale += 1
                continue
            node = nodes.get(str(workload.node_id)) if workload.node_id else None
            if node is not None:
                profile = profiles[node.gpu_profile_id]
                node.allocated_gpus = max(0, node.allocated_gpus - workload.requested_gpus)
                cluster_power_kw[node.cluster_id] = max(
                    0.0,
                    cluster_power_kw.get(node.cluster_id, 0.0)
                    - workload.requested_gpus * profile.power_watts / 1000.0,
                )
            if workload.checkpointable:
                self.session.add(
                    Checkpoint(
                        organization_id=self.organization_id,
                        workload_id=workload.id,
                        minute=sim_minute,
                        remaining_minutes=workload.remaining_minutes,
                        storage_uri=f"mock://checkpoints/{workload.id}/{sim_minute}-preempt",
                    )
                )
                workload.status = WorkloadStatus.CHECKPOINTING.value
            else:
                workload.remaining_minutes = workload.duration_minutes
                workload.status = WorkloadStatus.QUEUED.value
            workload.node_id = None
            workload.cluster_id = None
            constraints = dict(workload.constraints or {})
            constraints["preempted_count"] = int(constraints.get("preempted_count", 0)) + 1
            workload.constraints = constraints
            preempted += 1

        for action in actions:
            if action.get("action", "place") != "place":
                continue
            workload = workloads.get(str(action.get("workload_id")))
            node = nodes.get(str(action.get("node_id")))
            if workload is None or node is None:
                skipped_stale += 1
                continue
            if workload.status != WorkloadStatus.QUEUED.value:
                skipped_stale += 1
                continue
            if node.status != "ready":
                rejected_capacity += 1
                continue
            if node.allocated_gpus + workload.requested_gpus > node.gpu_count:
                rejected_capacity += 1
                continue
            cluster = clusters.get(node.cluster_id)
            profile = profiles[node.gpu_profile_id]
            residency = (workload.constraints or {}).get("data_residency")
            if residency and cluster and str(residency) != cluster.region:
                rejected_capacity += 1
                continue
            added_kw = workload.requested_gpus * profile.power_watts / 1000.0
            if (
                cluster is not None
                and cluster_power_kw.get(cluster.id, 0.0) + added_kw
                > cluster.power_limit_kw + 1e-6
            ):
                rejected_capacity += 1
                continue

            workload.status = WorkloadStatus.RUNNING.value
            workload.node_id = node.id
            workload.cluster_id = node.cluster_id
            workload.started_at = workload.started_at or datetime.now(UTC)
            workload.attempts += 1
            node.allocated_gpus += workload.requested_gpus
            cluster_power_kw[node.cluster_id] = (
                cluster_power_kw.get(node.cluster_id, 0.0) + added_kw
            )
            placed += 1

        return {
            "placed": placed,
            "preempted": preempted,
            "skipped_stale": skipped_stale,
            "rejected_capacity": rejected_capacity,
        }

    def _schedule(self, simulation: Simulation) -> dict[str, int]:
        policy = self._policy_constraints()
        jobs, capacities, baseline = self._planner_inputs(simulation.current_minute)
        if not jobs or not capacities:
            return {"placed": 0, "preempted": 0, "skipped_stale": 0, "rejected_capacity": 0}
        if simulation.scheduler == "arva_optimizer":
            actions, _ = cp_sat_plan(
                jobs,
                capacities,
                policy=policy,
                baseline=baseline,
            )
        else:
            actions = heuristic_plan(
                jobs,
                capacities,
                simulation.scheduler,
                baseline=baseline,
            )
        return self._execute_actions(actions, minute=simulation.current_minute)

    def _sample_metrics(self, simulation: Simulation) -> MetricSample:
        summary = self.summary()
        sample = MetricSample(
            organization_id=self.organization_id,
            simulation_id=simulation.id,
            minute=simulation.current_minute,
            values={
                "gpu_utilization": float(summary["gpu_utilization"]),
                "queue_depth": float(summary["workloads"]["queued"]),
                "running_workloads": float(summary["workloads"]["running"]),
                "completed_workloads": float(summary["workloads"]["completed"]),
                "cost": float(summary["cost"]),
                "hourly_cost_rate": float(summary["hourly_cost_rate"]),
                "energy_kwh": float(summary["energy_kwh"]),
                "power_kw": float(summary["power_kw"]),
                "sla_success": float(summary["sla_success"]),
                "active_incidents": float(summary["active_incidents"]),
                "failure_probability": float(summary["failure_probability"]),
            },
        )
        self.session.add(sample)
        return sample

    def _has_active_incidents(self) -> bool:
        return any(
            incident.status != "resolved"
            for incident in self._all(Incident, limit=None)
        )

    def _has_high_or_critical_risk(self) -> bool:
        return any(
            risk.status == "open" and risk.severity in {"high", "critical"}
            for risk in self._all(Risk, limit=None)
        )

    def _can_auto_schedule_in_tick(self) -> bool:
        organization = self._organization()
        mode = organization.deployment_mode
        if mode == DeploymentMode.SIMULATION:
            return True
        if mode in {DeploymentMode.RECOMMENDATION, DeploymentMode.APPROVAL}:
            return False
        if mode == DeploymentMode.CONTROLLED_AUTONOMOUS:
            policy = self._active_policy()
            if policy is None:
                return False
            constraints = parse_policy_constraints(policy.rules, policy.preset)
            if not constraints.allow_autonomous_low_risk:
                return False
            return not (
                self._has_active_incidents() or self._has_high_or_critical_risk()
            )
        return False

    def tick(self, minutes: int = 1, *, require_running: bool = False) -> dict[str, Any]:
        """Advance deterministic state while strictly honoring deployment mode and policy."""
        simulation = self.active_simulation(for_update=True)
        if require_running and simulation.status != SimulationStatus.RUNNING.value:
            return self.summary()
        profiles = {profile.id: profile for profile in self._all(GPUProfile, limit=None)}
        for _ in range(max(1, min(minutes, 60))):
            simulation.current_minute += 1
            all_workloads = self._all(Workload, limit=None)
            for workload in all_workloads:
                if workload.status == WorkloadStatus.CHECKPOINTING.value:
                    workload.status = WorkloadStatus.QUEUED.value
                elif (
                    workload.status == WorkloadStatus.PENDING.value
                    and workload.arrival_minute <= simulation.current_minute
                ):
                    workload.status = WorkloadStatus.QUEUED.value
                    workload.submitted_at = datetime.now(UTC)

            nodes = {node.id: node for node in self._all(Node, limit=None)}
            running = [
                workload
                for workload in all_workloads
                if workload.status == WorkloadStatus.RUNNING.value
            ]
            for workload in running:
                node = nodes.get(workload.node_id)
                if node is None or node.status != "ready":
                    if not workload.checkpointable:
                        workload.remaining_minutes = workload.duration_minutes
                    workload.status = WorkloadStatus.QUEUED.value
                    workload.node_id = None
                    workload.cluster_id = None
                    continue
                profile = profiles[node.gpu_profile_id]
                workload.remaining_minutes = max(0, workload.remaining_minutes - 1)
                workload.cost_accrued += (
                    workload.requested_gpus * profile.hourly_cost / 60
                )
                workload.energy_kwh += (
                    workload.requested_gpus * profile.power_watts / 60 / 1000
                )
                if (
                    workload.checkpointable
                    and simulation.current_minute
                    % int(simulation.scenario.get("checkpoint_interval", 15))
                    == 0
                ):
                    self.session.add(
                        Checkpoint(
                            organization_id=self.organization_id,
                            workload_id=workload.id,
                            minute=simulation.current_minute,
                            remaining_minutes=workload.remaining_minutes,
                            storage_uri=(
                                f"mock://checkpoints/{workload.id}/{simulation.current_minute}"
                            ),
                        )
                    )
                if workload.remaining_minutes == 0:
                    workload.status = WorkloadStatus.COMPLETED.value
                    workload.completed_at = datetime.now(UTC)
                    node.allocated_gpus = max(
                        0, node.allocated_gpus - workload.requested_gpus
                    )
                    workload.node_id = None

            if self._can_auto_schedule_in_tick():
                self._schedule(simulation)

            # Update temperature across all ready nodes so idle nodes cool down cleanly.
            for node in nodes.values():
                if node.status == "ready":
                    node.temperature_c = round(
                        min(86.0, 38.0 + 42.0 * node.allocated_gpus / max(node.gpu_count, 1)),
                        2,
                    )

            self._sample_metrics(simulation)
            if simulation.current_minute % 10 == 0:
                self.refresh_intelligence(skip_if_pending=True)

        self.session.commit()
        result = self.summary()
        publish_event(
            self.organization_id,
            "simulation.ticked",
            {
                "minute": result["simulation"]["current_minute"],
                "gpu_utilization": result["gpu_utilization"],
                "queue_depth": result["workloads"]["queued"],
            },
        )
        return result

    def control(self, action: str, *, speed: float | None = None) -> dict[str, Any]:
        """Apply a validated simulation clock action."""
        simulation = self.active_simulation(for_update=True)
        if action in {"start", "resume"}:
            simulation.status = SimulationStatus.RUNNING.value
        elif action == "pause":
            simulation.status = SimulationStatus.PAUSED.value
        elif action == "step":
            simulation.status = SimulationStatus.PAUSED.value
            return self.tick(1)
        elif action == "reset":
            simulation.status = SimulationStatus.READY.value
            simulation.current_minute = 0
            canonical_costs = {
                "NVIDIA H100 80GB": 4.75,
                "NVIDIA A100 80GB": 3.25,
                "NVIDIA L40S 48GB": 1.95,
            }
            for profile in self._all(GPUProfile, limit=None):
                if profile.name in canonical_costs:
                    profile.hourly_cost = canonical_costs[profile.name]
            for node in self._all(Node, limit=None):
                node.status = "ready"
                node.allocated_gpus = 0
                node.temperature_c = 38
            for workload in self._all(Workload, limit=None):
                base_name, separator, suffix = workload.name.rpartition(" #")
                seeded_name = (
                    separator == " #"
                    and base_name
                    in {
                        "Llm Training",
                        "Fine Tuning",
                        "Batch Inference",
                        "Real Time Inference",
                        "Embedding",
                        "Research Notebook",
                    }
                    and len(suffix) == 3
                    and suffix.isdigit()
                    and 1 <= int(suffix) <= 200
                )
                if (workload.constraints or {}).get("source") != "seed" and not seeded_name:
                    self.session.delete(workload)
                    continue
                workload.status = WorkloadStatus.PENDING.value
                workload.node_id = None
                workload.cluster_id = None
                workload.remaining_minutes = workload.duration_minutes
                workload.cost_accrued = 0
                workload.energy_kwh = 0
                workload.started_at = None
                workload.completed_at = None
                workload.attempts = 0
                if workload.constraints and "preempted_count" in workload.constraints:
                    cleaned = dict(workload.constraints)
                    cleaned.pop("preempted_count", None)
                    workload.constraints = cleaned
            for model in [
                MetricSample,
                Forecast,
                Risk,
                CandidatePlan,
                Decision,
                Incident,
                Checkpoint,
                Experiment,
            ]:
                self.session.execute(
                    delete(model).where(model.organization_id == self.organization_id)
                )
        elif action == "speed":
            simulation.speed = max(0.25, min(speed or 1, 64))
        else:
            raise ValueError(f"Unsupported simulation action: {action}")
        self.session.commit()
        result = self.summary()
        publish_event(
            self.organization_id,
            f"simulation.{action}",
            {
                "minute": result["simulation"]["current_minute"],
                "status": result["simulation"]["status"],
            },
        )
        return result

    def _resolve_cleared_risks(
        self,
        *,
        summary: dict[str, Any],
        active_risk_types: set[str],
    ) -> None:
        """Transition open or mitigated risks to resolved once conditions stabilize."""
        open_or_mitigated = [
            risk
            for risk in self._all(Risk, limit=200)
            if risk.status in {"open", "mitigated"}
        ]
        for risk in open_or_mitigated:
            if risk.risk_type not in active_risk_types and (
                risk.risk_type != "reliability" or summary["active_incidents"] == 0
            ):
                risk.status = "resolved"

    def refresh_intelligence(self, *, skip_if_pending: bool = False) -> dict[str, Any]:
        """Forecast current series, manage risk lifecycle, and generate a governed decision."""
        samples = list(
            reversed(
                self.session.scalars(
                    select(MetricSample)
                    .where(MetricSample.organization_id == self.organization_id)
                    .order_by(MetricSample.minute.desc())
                    .limit(80)
                ).all()
            )
        )
        if not samples:
            self._sample_metrics(self.active_simulation())
            samples = self._all(MetricSample, limit=1)
        forecasts: list[Forecast] = []
        forecast_specs: list[tuple[str, float | None]] = [
            ("gpu_utilization", 100.0),
            ("queue_depth", None),
            ("hourly_cost_rate", None),
            ("failure_probability", 1.0),
        ]
        existing_models = {
            model.task: model for model in self._all(ModelVersion, limit=None)
        }
        active_tasks = {metric for metric, _ in forecast_specs}
        for legacy_task, legacy_model in existing_models.items():
            if legacy_task not in active_tasks:
                legacy_model.status = "retired"

        for metric, max_val in forecast_specs:
            result = forecast_series(
                [float(sample.values.get(metric, 0)) for sample in samples],
                horizon=6,
                min_value=0.0,
                max_value=max_val,
            )
            forecast = Forecast(
                organization_id=self.organization_id,
                metric=metric,
                horizon_minutes=30,
                model_name=result.model_name,
                confidence=result.confidence,
                prediction=result.prediction,
                lower_bound=result.lower,
                upper_bound=result.upper,
                features={
                    "history_size": len(samples),
                    "mae": result.mae,
                    "rmse": result.rmse,
                    "coverage": result.coverage,
                },
            )
            self.session.add(forecast)
            forecasts.append(forecast)

            model_row = existing_models.get(metric)
            metrics_payload = {
                "mae": result.mae,
                "rmse": result.rmse,
                "coverage": result.coverage,
                "confidence": result.confidence,
                "history_size": float(len(samples)),
            }
            if model_row is None:
                self.session.add(
                    ModelVersion(
                        organization_id=self.organization_id,
                        name=f"{metric.replace('_', ' ').title()} Forecaster",
                        task=metric,
                        algorithm=result.model_name,
                        version="1.1.0",
                        status="active",
                        metrics=metrics_payload,
                        feature_names=list(result.feature_names),
                    )
                )
            else:
                model_row.algorithm = result.model_name
                model_row.status = "active"
                model_row.metrics = metrics_payload
                model_row.feature_names = list(result.feature_names)

        by_metric = {forecast.metric: forecast for forecast in forecasts}
        summary = self.summary()
        policy = self._policy_constraints()
        risk_specs: list[tuple[str, str, float, str, dict[str, object], str]] = []
        if summary["active_incidents"]:
            risk_specs.append(
                (
                    "reliability",
                    "critical",
                    0.96,
                    "Active infrastructure incident requires recovery",
                    {"active_incidents": summary["active_incidents"]},
                    "Evacuate checkpointable jobs and replan remaining capacity.",
                )
            )
        elif by_metric["failure_probability"].upper_bound >= 0.35:
            risk_specs.append(
                (
                    "reliability",
                    "high",
                    by_metric["failure_probability"].confidence,
                    "Elevated hardware or retry failure hazard detected",
                    {
                        "forecast_upper": by_metric["failure_probability"].upper_bound,
                        "current": summary["failure_probability"],
                    },
                    "Migrate workloads off high-temperature nodes and verify checkpoints.",
                )
            )
        if (
            policy.max_hourly_cost < 9000.0
            and summary["hourly_cost_rate"] > policy.max_hourly_cost * 0.9
        ):
            over_cap = summary["hourly_cost_rate"] > policy.max_hourly_cost
            risk_specs.append(
                (
                    "cost",
                    "high" if over_cap else "medium",
                    0.92 if over_cap else 0.78,
                    (
                        "Hourly compute spend exceeds active policy budget"
                        if over_cap
                        else "Hourly compute spend approaching policy ceiling"
                    ),
                    {
                        "hourly_cost_rate": summary["hourly_cost_rate"],
                        "max_hourly_cost": policy.max_hourly_cost,
                    },
                    (
                        "Shift workloads toward energy-efficient A100/L40S nodes "
                        "or cap non-urgent jobs."
                    ),
                )
            )
        if by_metric["gpu_utilization"].upper_bound >= 85 or summary["gpu_utilization"] >= 85:
            peak = max(by_metric["gpu_utilization"].upper_bound, summary["gpu_utilization"])
            risk_specs.append(
                (
                    "capacity",
                    "high" if peak < 95 else "critical",
                    min(0.98, by_metric["gpu_utilization"].confidence + 0.05),
                    "GPU saturation is forecast within 30 minutes",
                    {
                        "forecast_upper": by_metric["gpu_utilization"].upper_bound,
                        "current": summary["gpu_utilization"],
                    },
                    "Rebalance queued jobs toward efficient free capacity.",
                )
            )
        if by_metric["queue_depth"].upper_bound >= 8 or summary["workloads"]["queued"] >= 6:
            risk_specs.append(
                (
                    "queue",
                    "high",
                    by_metric["queue_depth"].confidence,
                    "Queue pressure threatens service objectives",
                    {
                        "forecast_upper": by_metric["queue_depth"].upper_bound,
                        "current": summary["workloads"]["queued"],
                    },
                    "Apply deadline-aware placement and protect urgent workloads.",
                )
            )
        if not risk_specs and summary["workloads"]["queued"] > 0:
            risk_specs.append(
                (
                    "efficiency",
                    "low",
                    0.72,
                    "Opportunity to consolidate queued workloads efficiently",
                    {
                        "gpu_utilization": summary["gpu_utilization"],
                        "queue_depth": summary["workloads"]["queued"],
                    },
                    "Use policy-weighted CP-SAT placement while retaining SLA headroom.",
                )
            )

        active_types = {spec[0] for spec in risk_specs}
        self._resolve_cleared_risks(summary=summary, active_risk_types=active_types)

        primary_risk: Risk | None = None
        if risk_specs:
            existing_open = {
                risk.risk_type: risk
                for risk in self._all(Risk, limit=100)
                if risk.status == "open"
            }
            for risk_type, severity, probability, title, evidence, recommendation in risk_specs:
                current = existing_open.get(risk_type)
                if current is not None:
                    current.severity = severity
                    current.probability = probability
                    current.title = title
                    current.evidence = evidence
                    current.recommended_action = recommendation
                    if primary_risk is None:
                        primary_risk = current
                else:
                    created = Risk(
                        organization_id=self.organization_id,
                        risk_type=risk_type,
                        severity=severity,
                        probability=probability,
                        horizon_minutes=30,
                        title=title,
                        evidence=evidence,
                        recommended_action=recommendation,
                    )
                    self.session.add(created)
                    self.session.flush()
                    if primary_risk is None:
                        primary_risk = created

        if skip_if_pending:
            existing_unresolved = self.session.scalar(
                select(Decision)
                .where(
                    Decision.organization_id == self.organization_id,
                    Decision.status.in_(["pending_approval", "recommended"]),
                )
                .order_by(Decision.created_at.desc())
            )
            if existing_unresolved is not None and summary["workloads"]["queued"] == 0:
                return {
                    "forecasts": [entity_dict(forecast) for forecast in forecasts],
                    "risk": entity_dict(primary_risk) if primary_risk else None,
                    "decision": entity_dict(existing_unresolved),
                }

        decision = self.generate_decision(primary_risk)
        self.session.flush()
        return {
            "forecasts": [entity_dict(forecast) for forecast in forecasts],
            "risk": entity_dict(primary_risk) if primary_risk else None,
            "decision": entity_dict(decision),
        }

    def validate_plan(
        self,
        metrics: dict[str, float],
        *,
        actions: list[dict[str, object]] | None = None,
    ) -> list[str]:
        """Return explicit policy violations for plan metrics and actions."""
        policy = self._active_policy()
        if policy is None:
            return ["No active policy"]
        constraints = parse_policy_constraints(policy.rules, policy.preset)
        violations: list[str] = []
        hourly_cost = float(
            metrics.get("hourly_cost_rate", metrics.get("estimated_cost", 0.0))
        )
        if hourly_cost > constraints.max_hourly_cost + 1e-6:
            violations.append(
                f"Projected hourly cost (${hourly_cost:.2f}/hr) exceeds "
                f"policy limit (${constraints.max_hourly_cost:.2f}/hr)"
            )
        power_kw = float(metrics.get("power_kw", 0.0))
        if power_kw > constraints.max_power_kw + 1e-6:
            violations.append(
                f"Projected fleet power ({power_kw:.1f} kW) exceeds "
                f"policy limit ({constraints.max_power_kw:.1f} kW)"
            )
        jobs_placed = float(metrics.get("jobs_placed", 1.0))
        deadline_success = float(metrics.get("deadline_success", 1.0))
        if jobs_placed > 0 and deadline_success < constraints.min_deadline_success - 1e-6:
            violations.append(
                f"Projected deadline success ({deadline_success:.2f}) is below "
                f"policy minimum ({constraints.min_deadline_success:.2f})"
            )
        preempt_count = float(metrics.get("jobs_preempted", 0.0))
        if not constraints.allow_preemption and (
            preempt_count > 0
            or any(action.get("action") == "preempt" for action in (actions or []))
        ):
            violations.append("Active policy forbids workload preemption")
        return violations

    def _record_decision_outcome(
        self,
        decision: Decision,
        *,
        exec_counts: dict[str, int],
        before_summary: dict[str, Any],
        after_summary: dict[str, Any],
    ) -> None:
        decision.actual_outcome = {
            "actions_executed": float(exec_counts["placed"]),
            "actions_preempted": float(exec_counts["preempted"]),
            "actions_skipped_stale": float(exec_counts["skipped_stale"]),
            "actions_rejected_capacity": float(exec_counts["rejected_capacity"]),
            "queue_depth_before": float(before_summary["workloads"]["queued"]),
            "queue_depth_after": float(after_summary["workloads"]["queued"]),
            "gpu_utilization_before": float(before_summary["gpu_utilization"]),
            "gpu_utilization_after": float(after_summary["gpu_utilization"]),
            "hourly_cost_before": float(before_summary["hourly_cost_rate"]),
            "hourly_cost_after": float(after_summary["hourly_cost_rate"]),
            "power_kw_before": float(before_summary["power_kw"]),
            "power_kw_after": float(after_summary["power_kw"]),
            "sla_success_before": float(before_summary["sla_success"]),
            "sla_success_after": float(after_summary["sla_success"]),
        }
        if decision.risk_id and (exec_counts["placed"] > 0 or exec_counts["preempted"] > 0):
            risk = self.get_entity(Risk, decision.risk_id)
            if risk and risk.status == "open":
                risk.status = "mitigated"
                publish_event(
                    self.organization_id,
                    "risk.updated",
                    {"risk_id": str(risk.id), "status": risk.status},
                )

    def generate_decision(self, risk: Risk | None = None) -> Decision:
        """Generate 2-6 real alternatives, validate against policy, and select the best plan."""
        simulation = self.active_simulation()
        policy = self._policy_constraints()
        jobs, capacities, baseline = self._planner_inputs(simulation.current_minute)
        alternatives: list[tuple[str, list[dict[str, object]], str]] = []
        for strategy in SCHEDULERS:
            alternatives.append(
                (
                    strategy,
                    heuristic_plan(jobs, capacities, strategy, baseline=baseline),
                    "heuristic",
                )
            )
        optimized, solver_status = cp_sat_plan(
            jobs,
            capacities,
            policy=policy,
            baseline=baseline,
        )
        alternatives.append(("arva_optimizer", optimized, solver_status))

        plans: list[CandidatePlan] = []
        for strategy, actions, solver in alternatives[:6]:
            metrics = score_plan(actions, jobs, capacities, baseline=baseline)
            violations = self.validate_plan(metrics, actions=actions)
            score = compute_composite_score(metrics, policy.weights, violations)
            plan = CandidatePlan(
                organization_id=self.organization_id,
                strategy=strategy,
                feasible=not violations,
                score=score,
                objective_values={**metrics, "solver_status": solver},
                actions=actions,
                violations=violations,
            )
            self.session.add(plan)
            plans.append(plan)
        self.session.flush()
        feasible_plans = [plan for plan in plans if plan.feasible]
        selected = max(feasible_plans or plans, key=lambda plan: plan.score)

        organization = self._organization()
        mode = organization.deployment_mode
        requires_approval = mode == DeploymentMode.APPROVAL
        status = "pending_approval" if requires_approval else "recommended"
        actual_outcome: dict[str, float] | None = None

        if mode == DeploymentMode.CONTROLLED_AUTONOMOUS:
            low_or_med_risk = risk is None or risk.severity in {"low", "medium"}
            can_auto = (
                policy.allow_autonomous_low_risk
                and selected.feasible
                and low_or_med_risk
                and not self._has_active_incidents()
                and not self._has_high_or_critical_risk()
            )
            if can_auto:
                before_summary = self.summary()
                exec_counts = self._execute_actions(
                    selected.actions, minute=simulation.current_minute
                )
                after_summary = self.summary()
                status = "executed"
                requires_approval = False
                actual_outcome = {
                    "actions_executed": float(exec_counts["placed"]),
                    "actions_preempted": float(exec_counts["preempted"]),
                    "actions_skipped_stale": float(exec_counts["skipped_stale"]),
                    "actions_rejected_capacity": float(exec_counts["rejected_capacity"]),
                    "queue_depth_before": float(before_summary["workloads"]["queued"]),
                    "queue_depth_after": float(after_summary["workloads"]["queued"]),
                    "gpu_utilization_before": float(before_summary["gpu_utilization"]),
                    "gpu_utilization_after": float(after_summary["gpu_utilization"]),
                    "hourly_cost_before": float(before_summary["hourly_cost_rate"]),
                    "hourly_cost_after": float(after_summary["hourly_cost_rate"]),
                    "power_kw_before": float(before_summary["power_kw"]),
                    "power_kw_after": float(after_summary["power_kw"]),
                }
                if risk and (exec_counts["placed"] > 0 or exec_counts["preempted"] > 0):
                    risk.status = "mitigated"
            else:
                # Escalate safely when policy or high/critical risk prohibits autonomy.
                status = "pending_approval"
                requires_approval = True

        placed_count = int(selected.objective_values.get("jobs_placed", 0))
        preempt_count = int(selected.objective_values.get("jobs_preempted", 0))
        hourly_rate = float(selected.objective_values.get("hourly_cost_rate", 0.0))
        power_kw = float(selected.objective_values.get("power_kw", 0.0))
        if jobs:
            solver_status = selected.objective_values.get("solver_status", "n/a")
            rationale = (
                f"Evaluated {len(plans)} alternatives under active policy "
                f"({len(feasible_plans)} feasible). Selected {selected.strategy} "
                f"(score {selected.score:.1f}, solver {solver_status}): "
                f"places {placed_count}/{len(jobs)} queued jobs"
                + (f" with {preempt_count} preemption(s)" if preempt_count else "")
                + f" at ${hourly_rate:.2f}/hr and {power_kw:.1f} kW."
            )
        else:
            rationale = (
                f"Evaluated {len(plans)} strategies with 0 queued workloads awaiting placement. "
                f"Current fleet burn is ${hourly_rate:.2f}/hr at {power_kw:.1f} kW."
            )

        decision = Decision(
            organization_id=self.organization_id,
            risk_id=risk.id if risk else None,
            selected_plan_id=selected.id,
            status=status,
            action_type=(
                "preempt_and_schedule" if preempt_count > 0 else "schedule_and_rebalance"
            ),
            title=f"Apply {selected.strategy.replace('_', ' ')} plan",
            rationale=rationale,
            confidence=0.91 if selected.feasible else 0.54,
            expected_outcome={
                key: float(value)
                for key, value in selected.objective_values.items()
                if isinstance(value, (int, float))
            },
            actual_outcome=actual_outcome,
            requires_approval=requires_approval,
        )
        self.session.add(decision)
        self.session.flush()
        for plan in plans:
            plan.decision_id = decision.id
        return decision

    def decide(self, decision: Decision, action: str, actor: User) -> Decision:
        """Approve, reject, or execute a persisted decision."""
        organization = self._organization()
        if action == "approve":
            if decision.status not in {"pending_approval", "recommended"}:
                raise ValueError("Only pending or recommended decisions can be approved")
            decision.status = "approved"
            decision.decided_by = actor.id
        elif action == "reject":
            if decision.status in {"executed", "rejected"}:
                raise ValueError("Executed or already rejected decisions cannot be rejected")
            decision.status = "rejected"
            decision.decided_by = actor.id
        elif action == "execute":
            allowed_statuses = (
                {"approved"}
                if organization.deployment_mode == DeploymentMode.APPROVAL
                else {"approved", "recommended"}
            )
            if decision.status not in allowed_statuses:
                raise ValueError(
                    "Decision must be approved before execution in approval mode"
                    if organization.deployment_mode == DeploymentMode.APPROVAL
                    else "Only approved or recommended decisions can execute"
                )
            if decision.selected_plan_id is None:
                raise ValueError("No candidate plan is attached to this decision")
            plan = self.get_entity(CandidatePlan, decision.selected_plan_id)
            if plan is None:
                raise ValueError("The selected plan could not be found")
            current_violations = self.validate_plan(
                {
                    k: float(v)
                    for k, v in plan.objective_values.items()
                    if isinstance(v, (int, float))
                },
                actions=plan.actions,
            )
            if not plan.feasible or current_violations:
                raise ValueError("The selected plan violates the active policy")

            before_summary = self.summary()
            exec_counts = self._execute_actions(plan.actions)
            after_summary = self.summary()
            decision.status = "executed"
            decision.decided_by = actor.id
            self._record_decision_outcome(
                decision,
                exec_counts=exec_counts,
                before_summary=before_summary,
                after_summary=after_summary,
            )
        else:
            raise ValueError("Unsupported decision action")
        audit(
            self.session,
            self.organization_id,
            actor=actor,
            action=f"decision.{action}",
            target_type="decision",
            target_id=str(decision.id),
            details={"status": decision.status, "actual_outcome": decision.actual_outcome},
        )
        self.session.commit()
        publish_event(
            self.organization_id,
            f"decision.{action}",
            {"decision_id": str(decision.id), "status": decision.status},
        )
        return decision

    def inject(self, incident_type: str, actor: User | None = None) -> Incident:
        """Inject a measured demo disruption into the digital twin."""
        simulation = self.active_simulation()
        details: dict[str, object] = {}
        target_type = "organization"
        target_id: uuid.UUID | None = None
        if incident_type == "node_failure":
            ready_nodes = [
                item for item in self._all(Node, limit=None) if item.status == "ready"
            ]
            node = next(
                (item for item in ready_nodes if item.allocated_gpus > 0),
                ready_nodes[0] if ready_nodes else None,
            )
            if node is None:
                raise ValueError("No healthy node is available to fail")
            target_type = "node"
            target_id = node.id
            affected = [
                item
                for item in self._all(Workload, limit=None)
                if item.node_id == node.id and item.status == WorkloadStatus.RUNNING.value
            ]
            recovered_from_checkpoint = 0
            failed_workloads = 0
            for workload in affected:
                max_retries = int((workload.constraints or {}).get("max_retries", 2))
                checkpoint = self.session.scalar(
                    select(Checkpoint)
                    .where(
                        Checkpoint.workload_id == workload.id,
                        Checkpoint.valid.is_(True),
                    )
                    .order_by(Checkpoint.minute.desc())
                )
                workload.node_id = None
                workload.cluster_id = None
                if workload.attempts > max_retries:
                    workload.status = WorkloadStatus.FAILED.value
                    constraints = dict(workload.constraints or {})
                    constraints["failure_reason"] = (
                        f"Exceeded max_retries ({max_retries}) after node failure on {node.name}"
                    )
                    workload.constraints = constraints
                    failed_workloads += 1
                    continue
                if checkpoint:
                    workload.remaining_minutes = checkpoint.remaining_minutes
                    recovered_from_checkpoint += 1
                else:
                    workload.remaining_minutes = workload.duration_minutes
                workload.status = WorkloadStatus.QUEUED.value
            details = {
                "node": node.name,
                "affected_workloads": len(affected),
                "recovered_from_checkpoint": recovered_from_checkpoint,
                "failed_workloads": failed_workloads,
            }
            node.status = "failed"
            node.allocated_gpus = 0
        elif incident_type == "demand_spike":
            teams = self._all(Team, limit=None)
            for index in range(36):
                self.session.add(
                    Workload(
                        organization_id=self.organization_id,
                        team_id=teams[index % len(teams)].id,
                        name=f"Demand spike urgent inference #{index + 1}",
                        workload_type="real_time_inference",
                        status=WorkloadStatus.QUEUED.value,
                        priority=55 + (index % 5) * 10,
                        requested_gpus=1 if index % 4 else 2,
                        min_gpu_memory_gb=24,
                        duration_minutes=25 + index * 2,
                        remaining_minutes=25 + index * 2,
                        arrival_minute=simulation.current_minute,
                        deadline_minute=simulation.current_minute + 45 + index * 2,
                        preemptible=False,
                        checkpointable=False,
                        constraints={"source": "incident"},
                    )
                )
            details = {
                "new_workloads": 36,
                "priority_range": [55, 95],
                "requested_gpus": [1, 2],
            }
        elif incident_type == "cost_spike":
            profiles = self._all(GPUProfile, limit=None)
            prior = {profile.name: profile.hourly_cost for profile in profiles}
            for profile in profiles:
                profile.hourly_cost = round(profile.hourly_cost * 1.45, 2)
            details = {"multiplier": 1.45, "prior_hourly_cost": prior}
        elif incident_type == "urgent_workload":
            team = self._all(Team, limit=None)[1]
            workload = Workload(
                organization_id=self.organization_id,
                team_id=team.id,
                name="Executive priority model validation",
                workload_type="fine_tuning",
                status=WorkloadStatus.QUEUED.value,
                priority=100,
                requested_gpus=4,
                min_gpu_memory_gb=80,
                duration_minutes=75,
                remaining_minutes=75,
                arrival_minute=simulation.current_minute,
                deadline_minute=simulation.current_minute + 90,
                preemptible=False,
                checkpointable=True,
                constraints={"source": "incident"},
            )
            self.session.add(workload)
            self.session.flush()
            target_type = "workload"
            target_id = workload.id
            details = {"priority": 100, "deadline_minutes": 90}
        else:
            raise ValueError("Unsupported incident type")
        incident = Incident(
            organization_id=self.organization_id,
            incident_type=incident_type,
            severity="critical" if incident_type == "node_failure" else "high",
            title=incident_type.replace("_", " ").title(),
            target_type=target_type,
            target_id=target_id,
            detected_minute=simulation.current_minute,
            details=details,
        )
        self.session.add(incident)
        audit(
            self.session,
            self.organization_id,
            actor=actor,
            action="simulation.incident.injected",
            target_type=target_type,
            target_id=str(target_id) if target_id else None,
            details={"incident_type": incident_type, **details},
        )
        self.session.flush()
        self.refresh_intelligence()
        self.session.commit()
        publish_event(
            self.organization_id,
            "incident.injected",
            {
                "incident_id": str(incident.id),
                "incident_type": incident.incident_type,
                "severity": incident.severity,
            },
        )
        return incident

    def recover(self, incident: Incident, actor: User) -> Incident:
        """Restore a failed target and trigger policy-governed checkpoint-aware replanning."""
        if incident.status == "resolved":
            raise ValueError("This incident has already been resolved")
        recovery_notes: dict[str, object] = {}
        if incident.incident_type == "node_failure" and incident.target_id:
            node = self.get_entity(Node, incident.target_id)
            if node:
                node.status = "ready"
                node.temperature_c = 40
                recovery_notes["restored_node"] = node.name
        elif incident.incident_type == "cost_spike":
            canonical_costs = {
                "NVIDIA H100 80GB": 4.75,
                "NVIDIA A100 80GB": 3.25,
                "NVIDIA L40S 48GB": 1.95,
            }
            for profile in self._all(GPUProfile, limit=None):
                if profile.name in canonical_costs:
                    profile.hourly_cost = canonical_costs[profile.name]
            recovery_notes["restored_pricing"] = True
        elif incident.incident_type in {"demand_spike", "urgent_workload"}:
            recovery_notes["mitigation"] = "Triggered policy-governed queue replanning"

        incident.status = "resolved"
        incident.recovered_minute = self.active_simulation().current_minute
        if self._can_auto_schedule_in_tick():
            exec_counts = self._schedule(self.active_simulation())
            recovery_notes["replanned_placed"] = exec_counts["placed"]
            recovery_notes["replanned_preempted"] = exec_counts["preempted"]
            intel = self.refresh_intelligence(skip_if_pending=True)
        else:
            intel = self.refresh_intelligence(skip_if_pending=False)
            recovery_notes["decision_id"] = str(intel["decision"]["id"])

        incident.details = {**(incident.details or {}), "recovery": recovery_notes}
        audit(
            self.session,
            self.organization_id,
            actor=actor,
            action="incident.recovered",
            target_type="incident",
            target_id=str(incident.id),
            details={
                "recovered_minute": incident.recovered_minute,
                **recovery_notes,
            },
        )
        self.session.commit()
        publish_event(
            self.organization_id,
            "incident.recovered",
            {
                "incident_id": str(incident.id),
                "incident_type": incident.incident_type,
            },
        )
        return incident

    def run_experiment(
        self,
        *,
        name: str,
        schedulers: list[str],
        seed: int,
        scenario: dict[str, object],
    ) -> Experiment:
        """Compare schedulers on the exact same snapshot using the active policy objective."""
        simulation = self.active_simulation()
        policy = self._policy_constraints()
        jobs, capacities, baseline = self._planner_inputs(
            simulation.current_minute,
            full_ready_capacity=True,
            include_running=True,
        )
        results: list[dict[str, object]] = []
        for strategy in schedulers:
            if strategy == "arva_optimizer":
                actions, status = cp_sat_plan(
                    jobs,
                    capacities,
                    policy=policy,
                    baseline=baseline,
                )
            else:
                actions = heuristic_plan(
                    jobs,
                    capacities,
                    strategy,
                    baseline=baseline,
                )
                status = "heuristic"
            metrics = score_plan(actions, jobs, capacities, baseline=baseline)
            violations = self.validate_plan(metrics, actions=actions)
            composite = compute_composite_score(metrics, policy.weights, violations)
            results.append(
                {
                    "scheduler": strategy,
                    "solver_status": status,
                    "feasible": not violations,
                    "violations": violations,
                    "score": composite,
                    **metrics,
                }
            )
        feasible_rows = [row for row in results if row["feasible"]]
        winner = max(feasible_rows or results, key=lambda row: float(row["score"]))[
            "scheduler"
        ]
        experiment = Experiment(
            organization_id=self.organization_id,
            name=name,
            status="completed",
            seed=seed,
            scenario={
                "source_minute": simulation.current_minute,
                "queued_jobs": len(jobs),
                "available_nodes": len(capacities),
                "capacity_model": "full_ready_fleet_replay",
                "demand_model": "running_and_queued_workloads",
                "policy": self._active_policy().name if self._active_policy() else "default",
                **scenario,
            },
            schedulers=schedulers,
            results=results,
            winner=str(winner),
        )
        self.session.add(experiment)
        self.session.commit()
        publish_event(
            self.organization_id,
            "experiment.completed",
            {
                "experiment_id": str(experiment.id),
                "winner": experiment.winner,
            },
        )
        return experiment

    def metric_series(
        self,
        *,
        metric: str,
        limit: int = 120,
    ) -> list[dict[str, float | int]]:
        """Return one bounded real series for frontend charts."""
        samples = list(
            reversed(
                self.session.scalars(
                    select(MetricSample)
                    .where(MetricSample.organization_id == self.organization_id)
                    .order_by(MetricSample.minute.desc())
                    .limit(max(1, min(limit, 1000)))
                ).all()
            )
        )
        return [
            {"minute": sample.minute, "value": float(sample.values.get(metric, 0))}
            for sample in samples
        ]
