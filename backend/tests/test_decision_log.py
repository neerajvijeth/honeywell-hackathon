"""Step 8 acceptance tests: counterfactual decision log persistence, the
Executed and Blocked narrative paths, and the REST surface (summary list,
detail, running totals)."""
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine, select

from app.agents.schemas import AgentProposal
from app.agents.supervisor import ScoredCandidate, SupervisorAgent
from app.building.rc_thermal import RCThermalEngine
from app.db import get_session, init_db
from app.decision_log.builder import build_decision_logger
from app.domain import ProposedAction, ValidationResult
from app.main import app
from app.models import DecisionLogEntry, RunningTotals
from app.orchestration.counterfactual import total_energy_kwh_delta
from app.orchestration.loop import ControlLoop
from app.orchestration.tiers import DecisionOutcome
from app.safety.validator import SafetyValidator

test_engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
init_db(test_engine)


def _session_factory():
    return Session(test_engine)


def _clear():
    with Session(test_engine) as session:
        for r in session.exec(select(DecisionLogEntry)).all():
            session.delete(r)
        totals = session.get(RunningTotals, 1)
        totals.kwh_saved_total = 0.0
        totals.cost_saved_total_inr = 0.0
        totals.co2_avoided_kg_total = 0.0
        totals.autonomous_decisions_count = 0
        totals.decisions_total = 0
        totals.sum_response_ms = 0.0
        session.add(totals)
        session.commit()


# ---------------- total_energy_kwh_delta math ----------------


def test_total_energy_kwh_delta_math():
    # rate-form "energy" fields (kWh/h during a 3-min step); step_minutes default 3.0
    actual = [{"energy": 2.0, "setpoint": 22, "pmv": 0.1, "carbon": 1.0}] * 5
    baseline = [{"energy": 4.0, "setpoint": 23, "pmv": 0.2, "carbon": 1.0}] * 5
    delta = total_energy_kwh_delta(actual, baseline, step_minutes=3.0)
    # actual total = 2.0*5*0.05 = 0.5 kWh; baseline total = 4.0*5*0.05 = 1.0 kWh; delta = -0.5
    assert abs(delta - (-0.5)) < 1e-9


# ---------------- Executed path, via a real tier2 decision ----------------


@pytest.mark.asyncio
async def test_decision_logger_persists_executed_decision():
    _clear()
    engine = RCThermalEngine()
    safety = SafetyValidator(_session_factory)
    supervisor = SupervisorAgent(safety, _session_factory)
    logger_fn = build_decision_logger(engine, _session_factory)

    loop = ControlLoop(engine, safety, supervisor, on_decision=logger_fn)
    await loop.tick_decisions()

    with Session(test_engine) as session:
        rows = session.exec(select(DecisionLogEntry)).all()
    assert len(rows) == 1
    row = rows[0]
    assert row.status in ("Executed", "Blocked")
    baseline = json.loads(row.baseline_json)
    actual = json.loads(row.actual_json)
    assert len(baseline) > 0 and len(actual) > 0
    assert {"setpoint", "energy", "pmv", "carbon"} <= baseline[0].keys()
    agents = json.loads(row.agents_json)
    assert "Supervisor" in agents

    with Session(test_engine) as session:
        totals = session.get(RunningTotals, 1)
    assert totals.decisions_total == 1
    assert totals.autonomous_decisions_count == 1


# ---------------- Blocked path, with a hand-built DecisionOutcome ----------------


@pytest.mark.asyncio
async def test_decision_logger_broadcasts_full_detail_after_session_closes():
    """Regression test: the broadcast branch used to read attributes off the
    just-committed `entry` ORM object AFTER its session had already closed,
    which raises sqlalchemy.orm.exc.DetachedInstanceError (expire_on_commit
    is on by default) — silently breaking the live "decision" WS message on
    every single tick, with the exception swallowed by ControlLoop/LiveRunner's
    try/except-and-continue. Broadcast must be built from plain local values,
    never from the ORM instance post-commit."""
    _clear()
    engine = RCThermalEngine()
    safety = SafetyValidator(_session_factory)
    supervisor = SupervisorAgent(safety, _session_factory)

    seen: list[tuple[str, dict]] = []

    async def fake_broadcast(msg_type: str, payload: dict) -> None:
        seen.append((msg_type, payload))

    logger_fn = build_decision_logger(engine, _session_factory, broadcast=fake_broadcast)

    loop = ControlLoop(engine, safety, supervisor, on_decision=logger_fn)
    await loop.tick_decisions()

    assert len(seen) == 1
    for msg_type, payload in seen:
        assert msg_type == "decision"
        assert payload["id"]
        assert payload["zoneId"] == 1
        assert "route" in payload
        assert "zoneFeatures" in payload


@pytest.mark.asyncio
async def test_decision_logger_persists_blocked_decision_with_fallback_narrative():
    _clear()
    engine = RCThermalEngine()
    logger_fn = build_decision_logger(engine, _session_factory)

    rejected_proposal = AgentProposal(
        agent="EnergyAgent", zone_id=1, proposed_action="reduce_ventilation", magnitude=0.7,
        reasoning="Cut fresh air to save fan power during low occupancy.",
        estimated_energy_delta_kwh=-0.9, estimated_comfort_delta=0.0, estimated_carbon_delta=-0.1,
        confidence=0.8,
    )
    rejected_action = ProposedAction(zone_id=1, source="EnergyAgent", description="Reduce ventilation 70%", ventilation_frac=0.3)
    rejected_validation = ValidationResult(approved=False, reason="FAIL — projected CO2 1080 ppm would exceed 1000 ppm limit", rule_triggered="CO2 ppm <= 1000")
    candidate = ScoredCandidate(proposal=rejected_proposal, action=rejected_action, validation=rejected_validation, score=12.5)

    fallback_action = ProposedAction(zone_id=1, source="RuleBasedController", description="Hold last setpoint (rule-based safe default)", setpoint_delta_c=0.0)
    fallback_validation = ValidationResult(approved=True, reason="PASS — within temp/CO2/cycling bounds.")

    outcome = DecisionOutcome(
        zone_id=1, tier="tier2", status="Blocked",
        chosen_action=fallback_action, chosen_proposal=None,
        all_proposals=[rejected_proposal], validation=fallback_validation,
        explanation="Blocked — falling back to safe hold.",
        score=None, candidates=[candidate], elapsed_ms=42.0,
    )

    await logger_fn(outcome)

    with Session(test_engine) as session:
        rows = session.exec(select(DecisionLogEntry)).all()
    assert len(rows) == 1
    row = rows[0]
    assert row.status == "Blocked"
    assert "(proposed)" in row.decision
    assert row.blocked_rule == "CO2 ppm <= 1000"
    assert row.fallback == "Hold last setpoint (rule-based safe default)"
    assert row.missed_savings_kwh == pytest.approx(0.9)
    assert row.net_impact_kwh == pytest.approx(0.0, abs=1e-6)  # holding vs. holding -> ~no delta


# ---------------- REST surface ----------------


def _seed_summary_row(session_factory=_session_factory):
    with Session(test_engine) as session:
        session.add(DecisionLogEntry(
            id="d-test-1", t=1000.0, zone_id=3, zone_name="Zone 3 · Conference Room",
            decision="Pre-cool -1.5°C", status="Executed", net_impact_kwh=-1.8,
            reasoning="Booking soon, pre-cooling during a clean grid window.",
            agents_json=json.dumps(["Energy Agent", "Comfort Agent", "Carbon Agent", "Supervisor"]),
            safety_check="PASS — within temp/CO2/cycling bounds.",
            baseline_json=json.dumps([{"setpoint": 23, "energy": 4.0, "pmv": 0.3, "carbon": 1.0}]),
            actual_json=json.dumps([{"setpoint": 21.5, "energy": 3.0, "pmv": 0.1, "carbon": 0.8}]),
            proposals_json=json.dumps([{
                "agent": "CarbonAgent", "proposed_action": "precool", "magnitude": 1.5,
                "reasoning": "Grid is clean now.", "estimated_energy_delta_kwh": -1.8,
                "estimated_comfort_delta": -0.1, "estimated_carbon_delta": -0.3, "confidence": 0.75,
            }]),
        ))
        session.commit()


def _override_get_session():
    with Session(test_engine) as session:
        yield session


client = TestClient(app)


@pytest.fixture(autouse=True)
def _use_this_files_db():
    # See the identical comment in tests/test_config_router.py — several
    # test files share the same `app` singleton's dependency_overrides
    # dict, so this must be set/cleared per-test, not once at import time.
    app.dependency_overrides[get_session] = _override_get_session
    yield
    app.dependency_overrides.pop(get_session, None)


def test_list_decisions_summary_excludes_heavy_arrays():
    _clear()
    _seed_summary_row()
    r = client.get("/api/decisions")
    assert r.status_code == 200
    body = r.json()
    assert len(body) == 1
    assert body[0]["id"] == "d-test-1"
    assert "baseline" not in body[0]
    assert "actual" not in body[0]
    assert body[0]["netImpactKwh"] == -1.8


def test_get_decision_detail_includes_trajectories_and_proposals():
    _clear()
    _seed_summary_row()
    r = client.get("/api/decisions/d-test-1")
    assert r.status_code == 200
    body = r.json()
    assert len(body["baseline"]) == 1
    assert len(body["actual"]) == 1
    assert body["agentProposals"][0]["agent"] == "CarbonAgent"


def test_get_decision_detail_404_for_unknown_id():
    r = client.get("/api/decisions/does-not-exist")
    assert r.status_code == 404


def test_running_totals_endpoint_computes_avg_response_ms():
    with Session(test_engine) as session:
        totals = session.get(RunningTotals, 1)
        totals.kwh_saved_total = 128.4
        totals.cost_saved_total_inr = 1284.0
        totals.co2_avoided_kg_total = 62.3
        totals.autonomous_decisions_count = 143
        totals.decisions_total = 143
        totals.sum_response_ms = 143 * 184.0
        session.add(totals)
        session.commit()

    r = client.get("/api/metrics/running-totals")
    assert r.status_code == 200
    body = r.json()
    assert body["kwhSavedToday"] == 128.4
    assert body["costSaved"] == 1284.0
    assert body["co2Avoided"] == 62.3
    assert body["avgResponseMs"] == pytest.approx(184.0)
