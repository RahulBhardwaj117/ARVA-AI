"""Deterministic tests for the complete closed-loop MVP."""

import pytest
from app.models.domain import (
    AuditLog,
    Cluster,
    Decision,
    GPUProfile,
    ModelVersion,
    Node,
    Policy,
    Risk,
    Team,
    Workload,
    WorkloadStatus,
)
from app.models.organization import DeploymentMode, Organization
from app.models.user import User
from app.services.forecasting import forecast_series
from app.services.optimization import (
    Capacity,
    FleetBaseline,
    Job,
    ObjectiveWeights,
    PolicyConstraints,
    RunningJob,
    TeamBudget,
    compute_composite_score,
    cp_sat_plan,
)
from app.services.platform import PlatformService, seed_environment
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.websockets import WebSocketDisconnect


def seed(session: Session, organization: Organization) -> PlatformService:
    """Seed and return an organization-scoped service."""
    seed_environment(session, organization)
    session.commit()
    return PlatformService(session, organization.id)


def test_seed_builds_required_digital_twin(
    session: Session,
    organization: Organization,
) -> None:
    seed(session, organization)

    assert session.scalar(select(func.count(Cluster.id))) == 3
    assert session.scalar(select(func.count(Node.id))) == 15
    assert session.scalar(select(func.count(GPUProfile.id))) == 3
    assert session.scalar(select(func.count(Team.id))) == 3
    assert session.scalar(select(func.count(Workload.id))) == 200


def test_simulation_generates_real_telemetry_and_decisions(
    session: Session,
    organization: Organization,
) -> None:
    platform = seed(session, organization)

    summary = platform.tick(30)
    intelligence = platform.refresh_intelligence()
    session.commit()

    assert summary["workloads"]["running"] > 0
    assert len(platform.metric_series(metric="gpu_utilization")) >= 30
    assert len(intelligence["forecasts"]) == 4
    assert intelligence["decision"]["rationale"]


def test_failure_recovery_and_experiment_are_measured(
    session: Session,
    organization: Organization,
    administrator: User,
) -> None:
    platform = seed(session, organization)
    platform.tick(45)

    incident = platform.inject("node_failure", administrator)
    assert incident.details["node"]
    recovered = platform.recover(incident, administrator)
    platform.inject("urgent_workload", administrator)
    experiment = platform.run_experiment(
        name="Test comparison",
        schedulers=["fifo", "priority", "arva_optimizer"],
        seed=7,
        scenario={"test": True},
    )

    assert recovered.status == "resolved"
    assert len(experiment.results) == 3
    assert experiment.winner in {"fifo", "priority", "arva_optimizer"}
    assert max(result["jobs_placed"] for result in experiment.results) > 0
    assert all("estimated_cost" in result for result in experiment.results)


def test_cost_spike_recovery_restores_canonical_prices(
    session: Session,
    organization: Organization,
    administrator: User,
) -> None:
    platform = seed(session, organization)
    canonical = {
        profile.name: profile.hourly_cost
        for profile in session.scalars(select(GPUProfile)).all()
    }

    incident = platform.inject("cost_spike", administrator)
    spiked = {
        profile.name: profile.hourly_cost
        for profile in session.scalars(select(GPUProfile)).all()
    }
    platform.recover(incident, administrator)
    recovered = {
        profile.name: profile.hourly_cost
        for profile in session.scalars(select(GPUProfile)).all()
    }

    assert all(spiked[name] > price for name, price in canonical.items())
    assert recovered == canonical


def test_reset_removes_injected_workloads_and_restores_seed_baseline(
    session: Session,
    organization: Organization,
    administrator: User,
) -> None:
    platform = seed(session, organization)
    platform.inject("demand_spike", administrator)
    platform.inject("urgent_workload", administrator)

    assert session.scalar(select(func.count(Workload.id))) == 237

    summary = platform.control("reset")

    assert session.scalar(select(func.count(Workload.id))) == 200
    assert summary["simulation"]["current_minute"] == 0
    assert summary["workloads"]["queued"] == 0


def test_audit_records_are_immutable(
    session: Session,
    organization: Organization,
) -> None:
    entry = AuditLog(
        organization_id=organization.id,
        actor_email="system@arva.local",
        action="test.created",
        target_type="test",
        outcome="success",
        details={},
    )
    session.add(entry)
    session.commit()

    entry.outcome = "changed"
    with pytest.raises(ValueError, match="immutable"):
        session.commit()
    session.rollback()

    entry = session.get(AuditLog, entry.id)
    session.delete(entry)
    with pytest.raises(ValueError, match="immutable"):
        session.commit()
    session.rollback()


def test_forecasting_and_cp_sat_have_real_fallbacks() -> None:
    short = forecast_series([1, 2, 3])
    long = forecast_series([float(index % 7 + index / 4) for index in range(30)])
    actions, status = cp_sat_plan(
        [
            Job(
                id="job-1",
                requested_gpus=2,
                memory_gb=40,
                priority=90,
                duration=30,
                deadline=60,
                team="research",
                queued_for=10,
            )
        ],
        [
            Capacity(
                id="expensive-node",
                free_gpus=4,
                memory_gb=80,
                hourly_cost=8,
                power_watts=700,
            ),
            Capacity(
                id="efficient-node",
                free_gpus=4,
                memory_gb=80,
                hourly_cost=2,
                power_watts=350,
            ),
        ],
    )

    assert short.model_name == "last_value"
    assert long.model_name == "random_forest"
    assert status in {"optimal", "feasible"}
    assert actions[0]["workload_id"] == "job-1"
    assert actions[0]["node_id"] == "efficient-node"


def test_operational_api_is_tenant_scoped_and_actionable(
    client: TestClient,
    session: Session,
    organization: Organization,
    administrator: User,
) -> None:
    seed(session, organization)
    login = client.post(
        "/api/v1/auth/login",
        json={"email": administrator.email, "password": "ValidPassword!1"},
    )
    token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    clusters = client.get("/api/v1/clusters", headers=headers)
    tick = client.post("/api/v1/simulation/tick?minutes=5", headers=headers)
    summary = client.get("/api/v1/metrics/summary", headers=headers)

    assert clusters.status_code == 200
    assert len(clusters.json()) == 3
    assert tick.status_code == 200
    assert summary.json()["simulation"]["current_minute"] == 5


def test_deployment_modes_govern_tick_and_execution(
    session: Session,
    organization: Organization,
    administrator: User,
) -> None:
    platform = seed(session, organization)
    team = session.scalar(select(Team).where(Team.organization_id == organization.id))
    assert team is not None

    # Recommendation mode: tick must NOT auto-place queued work.
    organization.deployment_mode = DeploymentMode.RECOMMENDATION
    queued_job = Workload(
        organization_id=organization.id,
        team_id=team.id,
        name="Recommendation mode queued job",
        workload_type="fine_tuning",
        status=WorkloadStatus.QUEUED.value,
        priority=95,
        requested_gpus=2,
        min_gpu_memory_gb=24,
        duration_minutes=45,
        remaining_minutes=45,
        arrival_minute=0,
        constraints={"source": "test"},
    )
    session.add(queued_job)
    session.commit()

    platform.tick(3)
    session.refresh(queued_job)
    assert queued_job.status == WorkloadStatus.QUEUED.value

    intelligence = platform.refresh_intelligence()
    session.commit()
    decision_id = intelligence["decision"]["id"]
    decision = platform.get_entity(Decision, decision_id)
    assert decision is not None
    assert decision.status == "recommended"
    executed = platform.decide(decision, "execute", administrator)
    session.refresh(queued_job)
    assert executed.status == "executed"
    assert executed.actual_outcome is not None
    assert executed.actual_outcome["actions_executed"] >= 1.0
    assert (
        executed.actual_outcome["queue_depth_after"]
        < executed.actual_outcome["queue_depth_before"]
    )
    assert queued_job.status == WorkloadStatus.RUNNING.value

    # Approval mode: cannot execute before approving.
    organization.deployment_mode = DeploymentMode.APPROVAL
    approval_job = Workload(
        organization_id=organization.id,
        team_id=team.id,
        name="Approval mode queued job",
        workload_type="fine_tuning",
        status=WorkloadStatus.QUEUED.value,
        priority=95,
        requested_gpus=2,
        min_gpu_memory_gb=24,
        duration_minutes=45,
        remaining_minutes=45,
        arrival_minute=3,
        constraints={"source": "test"},
    )
    session.add(approval_job)
    session.commit()

    platform.tick(2)
    session.refresh(approval_job)
    assert approval_job.status == WorkloadStatus.QUEUED.value

    pending = platform.generate_decision()
    session.commit()
    assert pending.status == "pending_approval"
    assert pending.requires_approval is True
    with pytest.raises(ValueError, match="approved"):
        platform.decide(pending, "execute", administrator)
    platform.decide(pending, "approve", administrator)
    platform.decide(pending, "execute", administrator)
    session.refresh(approval_job)
    assert approval_job.status == WorkloadStatus.RUNNING.value

    # Controlled autonomous respects allow_autonomous_low_risk=False (SLA First policy).
    sla_policy = session.scalar(
        select(Policy).where(
            Policy.organization_id == organization.id,
            Policy.preset == "sla_first",
        )
    )
    assert sla_policy is not None
    for pol in session.scalars(
        select(Policy).where(Policy.organization_id == organization.id)
    ).all():
        pol.is_active = pol.id == sla_policy.id
    organization.deployment_mode = DeploymentMode.CONTROLLED_AUTONOMOUS
    session.commit()

    escalated = platform.generate_decision()
    assert escalated.status == "pending_approval"
    assert escalated.requires_approval is True


def test_policy_constraints_power_residency_quota_and_preemption_in_cp_sat() -> None:
    # Enforce data residency, cluster power limit, team quota, and preemption.
    jobs = [
        Job(
            id="urgent-eu",
            requested_gpus=4,
            memory_gb=80,
            priority=100,
            duration=30,
            deadline=45,
            team="research",
            queued_for=5,
            cpu_cores=16,
            host_memory_gb=64,
            data_residency="eu-north-1",
        )
    ]
    capacities = [
        Capacity(
            id="us-node",
            free_gpus=8,
            memory_gb=80,
            hourly_cost=2.0,
            power_watts=400,
            cluster_id="us",
            region="us-east-1",
            carbon_intensity=400,
            cluster_power_limit_kw=40.0,
            cluster_running_power_kw=0.0,
        ),
        Capacity(
            id="eu-node",
            free_gpus=0,
            memory_gb=80,
            hourly_cost=3.25,
            power_watts=400,
            cluster_id="eu",
            region="eu-north-1",
            carbon_intensity=82,
            cluster_power_limit_kw=10.0,
            cluster_running_power_kw=1.6,
        ),
    ]
    baseline = FleetBaseline(
        running_hourly_cost=13.0,
        running_power_kw=1.6,
        running_jobs=(
            RunningJob(
                id="low-prio-eu",
                node_id="eu-node",
                cluster_id="eu",
                requested_gpus=4,
                priority=20,
                remaining_minutes=60,
                deadline=None,
                team="research",
                hourly_cost=13.0,
                power_watts=1600.0,
                cpu_cores=16,
                host_memory_gb=64,
                preemptible=True,
                checkpointable=True,
            ),
        ),
        team_budgets={
            "research": TeamBudget(
                team="research",
                gpu_quota=4,
                running_gpus=4,
                monthly_budget=10000.0,
                spent=100.0,
            )
        },
    )

    actions, status = cp_sat_plan(
        jobs,
        capacities,
        policy=PolicyConstraints(allow_preemption=True),
        baseline=baseline,
    )
    assert status in {"optimal", "feasible"}
    assert any(a["action"] == "preempt" and a["workload_id"] == "low-prio-eu" for a in actions)
    assert any(
        a["action"] == "place" and a["workload_id"] == "urgent-eu" and a["node_id"] == "eu-node"
        for a in actions
    )

    # Disabling preemption prevents evicting low-prio-eu, so urgent-eu cannot fit on eu-node.
    no_preempt_actions, _ = cp_sat_plan(
        jobs,
        capacities,
        policy=PolicyConstraints(allow_preemption=False),
        baseline=baseline,
    )
    assert not any(a["action"] == "preempt" for a in no_preempt_actions)
    assert not any(a["workload_id"] == "urgent-eu" for a in no_preempt_actions)


def test_risk_lifecycle_and_unified_scoring(
    session: Session,
    organization: Organization,
    administrator: User,
) -> None:
    platform = seed(session, organization)
    platform.tick(30)
    incident = platform.inject("node_failure", administrator)

    open_risks = [
        r for r in session.scalars(select(Risk)).all() if r.status == "open"
    ]
    assert any(r.risk_type == "reliability" for r in open_risks)

    platform.recover(incident, administrator)
    platform.refresh_intelligence()
    session.commit()

    reliability_risks = [
        r for r in session.scalars(select(Risk)).all() if r.risk_type == "reliability"
    ]
    assert all(r.status == "resolved" for r in reliability_risks)

    # Verify double recovery is rejected cleanly.
    with pytest.raises(ValueError, match="already been resolved"):
        platform.recover(incident, administrator)

    # Verify unified score function shares deterministic formula across consumers.
    score = compute_composite_score(
        {
            "jobs_placed": 5,
            "queue_reduction": 20,
            "deadline_success": 1.0,
            "priority_coverage": 0.8,
            "team_fairness": 1.0,
            "estimated_cost": 10.0,
            "energy_kwh": 2.0,
            "carbon_kg": 0.5,
            "jobs_preempted": 0,
        },
        ObjectiveWeights(),
        [],
    )
    penalized = compute_composite_score(
        {
            "jobs_placed": 5,
            "queue_reduction": 20,
            "deadline_success": 1.0,
            "priority_coverage": 0.8,
            "team_fairness": 1.0,
            "estimated_cost": 10.0,
            "energy_kwh": 2.0,
            "carbon_kg": 0.5,
            "jobs_preempted": 0,
        },
        ObjectiveWeights(),
        ["Cost exceeded"],
    )
    assert score - penalized == pytest.approx(150.0)


def test_stationary_forecasting_and_live_model_registry(
    session: Session,
    organization: Organization,
) -> None:
    trend = forecast_series(
        [float(index * 2.0) for index in range(40)],
        horizon=3,
        min_value=0.0,
        max_value=100.0,
    )
    assert trend.model_name == "random_forest"
    assert trend.prediction > 78.0
    assert 0.0 <= trend.lower <= trend.prediction <= trend.upper <= 100.0
    assert trend.rmse >= 0.0
    assert 0.0 <= trend.coverage <= 1.0

    platform = seed(session, organization)
    platform.tick(30)
    intelligence = platform.refresh_intelligence()
    session.commit()

    forecast_metrics = {item["metric"] for item in intelligence["forecasts"]}
    assert forecast_metrics == {
        "gpu_utilization",
        "queue_depth",
        "hourly_cost_rate",
        "failure_probability",
    }

    models = [
        m
        for m in session.scalars(
            select(ModelVersion).where(ModelVersion.organization_id == organization.id)
        ).all()
        if m.status == "active"
    ]
    assert {m.task for m in models} == forecast_metrics
    for model in models:
        assert model.algorithm == "random_forest"
        assert model.metrics["history_size"] >= 30.0
        assert "rmse" in model.metrics
        assert "coverage" in model.metrics
        assert model.feature_names == [
            "last",
            "rolling_mean",
            "rolling_std",
            "delta_1",
            "local_slope",
        ]


def test_failure_checkpoint_noncheckpointable_reset_and_retry_api(
    client: TestClient,
    session: Session,
    organization: Organization,
    administrator: User,
) -> None:
    platform = seed(session, organization)
    team = session.scalar(select(Team).where(Team.organization_id == organization.id))
    node = session.scalar(
        select(Node).where(Node.organization_id == organization.id, Node.status == "ready")
    )
    assert team is not None and node is not None

    # Create one non-checkpointable running job and one retry-exhausted job on the same node.
    non_ckpt = Workload(
        organization_id=organization.id,
        team_id=team.id,
        node_id=node.id,
        cluster_id=node.cluster_id,
        name="Non-checkpointable inference",
        workload_type="real_time_inference",
        status=WorkloadStatus.RUNNING.value,
        priority=90,
        requested_gpus=1,
        min_gpu_memory_gb=24,
        duration_minutes=40,
        remaining_minutes=28,
        arrival_minute=0,
        preemptible=False,
        checkpointable=False,
        attempts=1,
        constraints={"source": "test", "max_retries": 2},
    )
    exhausted = Workload(
        organization_id=organization.id,
        team_id=team.id,
        node_id=node.id,
        cluster_id=node.cluster_id,
        name="Exhausted training run",
        workload_type="fine_tuning",
        status=WorkloadStatus.RUNNING.value,
        priority=70,
        requested_gpus=1,
        min_gpu_memory_gb=24,
        duration_minutes=60,
        remaining_minutes=35,
        arrival_minute=0,
        preemptible=True,
        checkpointable=True,
        attempts=3,
        constraints={"source": "test", "max_retries": 2},
    )
    node.allocated_gpus += 2
    session.add_all([non_ckpt, exhausted])
    session.commit()

    incident = platform.inject("node_failure", administrator)
    session.refresh(non_ckpt)
    session.refresh(exhausted)

    # No checkpoint existed -> no free partial progress on non-checkpointable job.
    assert incident.details["recovered_from_checkpoint"] == 0
    assert incident.details["failed_workloads"] >= 1
    assert non_ckpt.status == WorkloadStatus.QUEUED.value
    assert non_ckpt.remaining_minutes == non_ckpt.duration_minutes
    assert exhausted.status == WorkloadStatus.FAILED.value
    assert "max_retries" in str(exhausted.constraints.get("failure_reason", ""))

    # Retry failed workload via API.
    login = client.post(
        "/api/v1/auth/login",
        json={"email": administrator.email, "password": "ValidPassword!1"},
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    retried = client.post(f"/api/v1/workloads/{exhausted.id}/retry", headers=headers)
    assert retried.status_code == 200
    payload = retried.json()
    assert payload["status"] == WorkloadStatus.QUEUED.value
    assert payload["remaining_minutes"] == exhausted.duration_minutes
    assert "failure_reason" not in payload["constraints"]


def test_policy_rules_validation_rejects_invalid_types(
    client: TestClient,
    session: Session,
    organization: Organization,
    administrator: User,
) -> None:
    seed(session, organization)
    login = client.post(
        "/api/v1/auth/login",
        json={"email": administrator.email, "password": "ValidPassword!1"},
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    bad = client.post(
        "/api/v1/policies",
        headers=headers,
        json={
            "name": "Broken policy",
            "description": "Invalid numeric string",
            "rules": {"max_hourly_cost": "banana"},
        },
    )
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "VALIDATION_ERROR"

    good = client.post(
        "/api/v1/policies",
        headers=headers,
        json={
            "name": "Green strict policy",
            "description": "Valid typed guardrails",
            "rules": {
                "max_hourly_cost": 140,
                "max_power_kw": 60,
                "min_deadline_success": 0.92,
                "allow_preemption": True,
                "allow_autonomous_low_risk": False,
            },
        },
    )
    assert good.status_code == 201
    assert good.json()["rules"]["max_hourly_cost"] == 140.0


def test_websocket_cookie_auth_without_query_token(
    client: TestClient,
    session: Session,
    organization: Organization,
    administrator: User,
) -> None:
    seed(session, organization)

    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws/telemetry"):
        pass

    login = client.post(
        "/api/v1/auth/login",
        json={"email": administrator.email, "password": "ValidPassword!1"},
    )
    assert login.status_code == 200

    with client.websocket_connect("/ws/telemetry") as socket:
        message = socket.receive_json()
        assert message["type"] == "snapshot"
        assert message["data"]["clusters"] == 3
        assert "simulation" in message["data"]


def test_worker_require_running_skips_paused_simulation(
    session: Session,
    organization: Organization,
) -> None:
    platform = seed(session, organization)

    # Ready or paused simulation must NOT advance when worker requires running state.
    summary = platform.tick(5, require_running=True)
    assert summary["simulation"]["current_minute"] == 0

    platform.control("start")
    advanced = platform.tick(5, require_running=True)
    assert advanced["simulation"]["current_minute"] == 5

    platform.control("pause")
    after_pause = platform.tick(5, require_running=True)
    assert after_pause["simulation"]["current_minute"] == 5
