"""Step 9 acceptance tests: sensor fault injection + independent anomaly
detection + neighbor/last-known-good fallback (without corrupting true
physics), near-miss ledger capture of every SafetyValidator rejection, and
the REST surface."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine, select

from app.agents.schemas import AgentProposal
from app.agents.supervisor import ScoredCandidate
from app.building.rc_thermal import RCThermalEngine
from app.db import get_session, init_db
from app.domain import ProposedAction, ValidationResult
from app.fault.anomaly_detector import AnomalyDetector
from app.fault.near_miss import build_near_miss_logger
from app.fault.sensor_fault import FAULT_DURATION_S, SensorFaultSimulator
from app.fault.service import FaultInjectionService
from app.main import app
from app.models import NearMissEntry
from app.orchestration.tiers import DecisionOutcome

test_engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
init_db(test_engine)


def _session_factory():
    return Session(test_engine)


def _clear_near_misses():
    with Session(test_engine) as session:
        for r in session.exec(select(NearMissEntry)).all():
            session.delete(r)
        session.commit()


# ---------------- SensorFaultSimulator ----------------


def test_sensor_fault_simulator_stuck_freezes_reading(monkeypatch):
    engine = RCThermalEngine()
    sim = SensorFaultSimulator()
    true_state = engine.read_zone_state(1)
    sim.inject(1, true_state, pattern="stuck")

    reading = sim.corrupted_reading(1)
    assert reading["temp_c"] == true_state.temp_c
    assert reading["humidity_pct"] == true_state.humidity_pct
    assert reading["co2_ppm"] == true_state.co2_ppm
    assert sim.is_active(1)
    assert sim.corrupted_reading(2) is None  # untouched zone


def test_sensor_fault_simulator_missing_returns_none_values():
    engine = RCThermalEngine()
    sim = SensorFaultSimulator()
    sim.inject(1, engine.read_zone_state(1), pattern="missing")
    reading = sim.corrupted_reading(1)
    assert reading == {"temp_c": None, "humidity_pct": None, "co2_ppm": None}


def test_sensor_fault_simulator_expires_after_duration(monkeypatch):
    fake_now = [1_000_000.0]
    monkeypatch.setattr("app.fault.sensor_fault.time.time", lambda: fake_now[0])

    engine = RCThermalEngine()
    sim = SensorFaultSimulator()
    sim.inject(1, engine.read_zone_state(1))
    assert sim.is_active(1)

    fake_now[0] += FAULT_DURATION_S - 1
    assert sim.sweep_expired() == []
    assert sim.is_active(1)

    fake_now[0] += 2
    assert sim.sweep_expired() == [1]
    assert not sim.is_active(1)


# ---------------- AnomalyDetector ----------------


def test_anomaly_detector_no_detection_while_reading_keeps_changing():
    det = AnomalyDetector()
    for i in range(5):
        result = det.check(1, {"temp_c": 23.0 + i * 0.01, "humidity_pct": 50.0, "co2_ppm": 600.0}, {})
        assert not result.detected


def test_anomaly_detector_flags_stuck_after_identical_readings():
    det = AnomalyDetector()
    reading = {"temp_c": 23.0, "humidity_pct": 50.0, "co2_ppm": 600.0}
    results = [det.check(1, reading, {}) for _ in range(4)]
    assert not results[0].detected and not results[1].detected
    assert results[-1].detected
    assert results[-1].pattern == "stuck"


def test_anomaly_detector_flags_missing_immediately():
    det = AnomalyDetector()
    result = det.check(5, {"temp_c": None, "humidity_pct": None, "co2_ppm": None}, {})
    assert result.detected
    assert result.pattern == "missing"


def test_anomaly_detector_prefers_neighbor_over_last_known_good():
    det = AnomalyDetector()
    reading = {"temp_c": 23.0, "humidity_pct": 50.0, "co2_ppm": 600.0}
    for _ in range(3):
        det.check(1, reading, {})
    neighbor_reading = {"temp_c": 24.5, "humidity_pct": 48.0, "co2_ppm": 650.0}
    result = det.check(1, reading, {2: neighbor_reading})
    assert result.fallback_source == "neighbor:2"
    assert result.corrected_reading == neighbor_reading


def test_anomaly_detector_falls_back_to_last_known_good_with_no_healthy_neighbor():
    det = AnomalyDetector()
    healthy = {"temp_c": 22.0, "humidity_pct": 45.0, "co2_ppm": 500.0}
    det.check(1, healthy, {})
    stuck = {"temp_c": 30.0, "humidity_pct": 30.0, "co2_ppm": 900.0}
    for _ in range(3):
        det.check(1, stuck, {})
    result = det.check(1, stuck, {})
    assert result.fallback_source == "last_known_good"
    assert result.corrected_reading == healthy


# ---------------- FaultInjectionService + SensingEngine (no true-physics corruption) ----------------


@pytest.mark.asyncio
async def test_sensing_engine_exposes_corrected_reading_without_corrupting_true_physics():
    engine = RCThermalEngine()
    pushed = []

    async def fake_broadcast(msg_type, payload):
        pushed.append((msg_type, payload))

    service = FaultInjectionService(broadcast=fake_broadcast)
    await service.inject(1, engine, pattern="stuck")
    sensing = service.engine_view(engine)

    # advance true physics several ticks — the exposed reading should NOT track this
    for _ in range(4):
        engine.step(60)
        _ = sensing.read_zone_state(1)  # feeds the detector each tick, like a real decision loop would

    await service.flush_pending_notifications()

    exposed = sensing.read_zone_state(1)
    true_reading = engine.read_zone_state(1)  # bypassing the proxy -> real physics
    # No sibling zone exists in this single-zone system, so the fallback here
    # is last-known-good rather than a neighbor — either way, the exposed
    # reading should stop tracking true zone-1 physics (which kept evolving)
    # once the fault is confirmed, rather than corrupting the real engine.
    assert exposed.zone_id == 1
    assert exposed.temp_c != true_reading.temp_c or exposed.humidity_pct != true_reading.humidity_pct

    feed_pushes = [p for t, p in pushed if t == "feed"]
    assert any("Anomaly detector confirmed" in p["message"] for p in feed_pushes)


@pytest.mark.asyncio
async def test_sensing_engine_pass_through_for_everything_else():
    engine = RCThermalEngine()
    service = FaultInjectionService(broadcast=None)
    sensing = service.engine_view(engine)

    assert sensing.list_zones() == engine.list_zones()
    assert sensing.sim_time_s == engine.sim_time_s
    result = sensing.step(30)  # forwards straight to the real engine
    assert result.sim_time_s == engine.sim_time_s


@pytest.mark.asyncio
async def test_inject_and_sweep_push_feed_messages(monkeypatch):
    fake_now = [2_000_000.0]
    monkeypatch.setattr("app.fault.sensor_fault.time.time", lambda: fake_now[0])

    engine = RCThermalEngine()
    pushed = []

    async def fake_broadcast(msg_type, payload):
        pushed.append((msg_type, payload))

    service = FaultInjectionService(broadcast=fake_broadcast)
    await service.inject(1, engine, pattern="missing")
    assert any("SENSOR FAULT Zone 1" in p["message"] for t, p in pushed if t == "feed")

    fake_now[0] += FAULT_DURATION_S + 1
    await service.sweep_expirations()
    assert any("sensor recovered" in p["message"] for t, p in pushed if t == "feed")


# ---------------- near-miss logger ----------------


def _proposal(agent="EnergyAgent", zone_id=2):
    return AgentProposal(
        agent=agent, zone_id=zone_id, proposed_action="reduce_ventilation", magnitude=0.7,
        reasoning="test", estimated_energy_delta_kwh=-0.9, estimated_comfort_delta=0.0,
        estimated_carbon_delta=-0.1, confidence=0.8,
    )


@pytest.mark.asyncio
async def test_near_miss_logger_captures_a_losing_candidates_rejection():
    _clear_near_misses()
    engine = RCThermalEngine()
    pushed = []

    async def fake_broadcast(msg_type, payload):
        pushed.append((msg_type, payload))

    logger_fn = build_near_miss_logger(engine, _session_factory, broadcast=fake_broadcast)

    rejected_candidate = ScoredCandidate(
        proposal=_proposal(),
        action=ProposedAction(zone_id=2, source="EnergyAgent", description="Reduce ventilation 70%", ventilation_frac=0.3),
        validation=ValidationResult(approved=False, reason="FAIL — projected CO2 1080 ppm would exceed 1000 ppm limit", rule_triggered="CO2 ppm <= 1000"),
        score=12.0,
    )
    winning_candidate = ScoredCandidate(
        proposal=_proposal(agent="ComfortAgent"),
        action=ProposedAction(zone_id=2, source="ComfortAgent", description="Hold last setpoint", setpoint_delta_c=0.0),
        validation=ValidationResult(approved=True, reason="PASS — within temp/CO2/cycling bounds."),
        score=5.0,
    )
    outcome = DecisionOutcome(
        zone_id=2, tier="tier2", status="Executed",
        chosen_action=winning_candidate.action, chosen_proposal=winning_candidate.proposal,
        all_proposals=[rejected_candidate.proposal, winning_candidate.proposal],
        validation=winning_candidate.validation, explanation="test",
        score=5.0, candidates=[rejected_candidate, winning_candidate],
    )

    await logger_fn(outcome)

    with Session(test_engine) as session:
        rows = session.exec(select(NearMissEntry)).all()
    assert len(rows) == 1
    assert rows[0].reason == "FAIL — projected CO2 1080 ppm would exceed 1000 ppm limit"
    assert rows[0].rule_triggered == "CO2 ppm <= 1000"
    assert any(t == "near_miss" for t, _ in pushed)


@pytest.mark.asyncio
async def test_near_miss_logger_writes_nothing_when_everything_is_safe():
    _clear_near_misses()
    engine = RCThermalEngine()
    logger_fn = build_near_miss_logger(engine, _session_factory, broadcast=None)

    safe_candidate = ScoredCandidate(
        proposal=_proposal(), action=ProposedAction(zone_id=2, source="EnergyAgent", description="Hold", setpoint_delta_c=0.0),
        validation=ValidationResult(approved=True, reason="PASS — within temp/CO2/cycling bounds."), score=1.0,
    )
    outcome = DecisionOutcome(
        zone_id=2, tier="tier2", status="Executed", chosen_action=safe_candidate.action,
        chosen_proposal=safe_candidate.proposal, all_proposals=[safe_candidate.proposal],
        validation=safe_candidate.validation, explanation="test", score=1.0, candidates=[safe_candidate],
    )
    await logger_fn(outcome)

    with Session(test_engine) as session:
        rows = session.exec(select(NearMissEntry)).all()
    assert len(rows) == 0


@pytest.mark.asyncio
async def test_near_miss_logger_captures_tier1_rejection_with_no_candidates():
    _clear_near_misses()
    engine = RCThermalEngine()
    logger_fn = build_near_miss_logger(engine, _session_factory, broadcast=None)

    outcome = DecisionOutcome(
        zone_id=6, tier="tier1", status="Blocked",
        chosen_action=ProposedAction(zone_id=6, source="RuleBasedController", description="Hold last setpoint (rule-based safe default)", setpoint_delta_c=0.0),
        chosen_proposal=None, all_proposals=[],
        validation=ValidationResult(approved=False, reason="FAIL — setpoint outside bounds", rule_triggered="temp bound"),
        explanation="test", score=None, candidates=[],
    )
    await logger_fn(outcome)

    with Session(test_engine) as session:
        rows = session.exec(select(NearMissEntry)).all()
    assert len(rows) == 1
    assert rows[0].zone_id == 6


# ---------------- REST surface ----------------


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


def test_post_fault_inject_unknown_zone_404():
    r = client.post("/api/fault/inject", json={"zoneId": 999})
    assert r.status_code == 404


def test_post_fault_inject_bad_pattern_422():
    r = client.post("/api/fault/inject", json={"zoneId": 1, "pattern": "explode"})
    assert r.status_code == 422


def test_post_fault_inject_success():
    r = client.post("/api/fault/inject", json={"zoneId": 1, "pattern": "stuck"})
    assert r.status_code == 200
    body = r.json()
    assert body["zoneId"] == 1
    assert body["pattern"] == "stuck"


def test_get_near_misses_returns_seeded_rows():
    _clear_near_misses()
    with Session(test_engine) as session:
        session.add(NearMissEntry(id="nm-1", t=1000.0, zone_id=2, proposal="Disable ventilation Zone 2", reason="CO2 would exceed 1000 ppm limit"))
        session.commit()
    r = client.get("/api/near-misses")
    assert r.status_code == 200
    body = r.json()
    assert len(body) == 1
    assert body[0]["zoneId"] == 2
