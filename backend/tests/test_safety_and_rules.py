"""Step 4 acceptance tests: SafetyValidator + RuleBasedController work in
total isolation from the LLM layer, run fast, and are correct."""
import inspect
import time

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine

from app.building.schemas import ZoneDynamicState
from app.building.zone_defs import ZONES_BY_ID, ZoneStatic
from app.config import SAFETY_CHECK_BUDGET_MS
from app.db import init_db
from app.domain import ProposedAction
from app.models import PolicyWeights
from app.safety import rule_based, validator
from app.safety.rule_based import RuleBasedController
from app.safety.validator import SafetyValidator

test_engine = create_engine(
    "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
)
init_db(test_engine)


def _session_factory():
    return Session(test_engine)


def _make_zone_state(zone_id: int, **overrides) -> ZoneDynamicState:
    defaults = dict(
        zone_id=zone_id, temp_c=23.0, humidity_pct=50.0, occupancy_pct=50.0,
        co2_ppm=600.0, setpoint_c=23.0, hvac_status="idle", fault=False,
        ventilation_frac=1.0, history=[],
    )
    defaults.update(overrides)
    return ZoneDynamicState(**defaults)


# ---------------- zero-LLM-dependency (structural) ----------------


def test_safety_modules_have_zero_llm_dependency():
    for mod in (validator, rule_based):
        src = inspect.getsource(mod).lower()
        assert "groq" not in src
        assert "langgraph" not in src
        assert "langchain" not in src


# ---------------- timing budget ----------------


def test_safety_validator_meets_10ms_budget():
    sv = SafetyValidator(_session_factory)
    zone = ZONES_BY_ID[1]  # Perimeter Office
    state = _make_zone_state(1)
    action = ProposedAction(zone_id=1, source="test", description="noop", setpoint_delta_c=0.0)

    timings = []
    for _ in range(200):
        result = sv.validate(action, zone, state)
        timings.append(result.elapsed_ms)
    assert max(timings) < SAFETY_CHECK_BUDGET_MS
    assert sum(timings) / len(timings) < SAFETY_CHECK_BUDGET_MS / 2


# ---------------- correctness ----------------


def test_approves_action_within_bounds():
    sv = SafetyValidator(_session_factory)
    zone = ZONES_BY_ID[1]
    state = _make_zone_state(1, setpoint_c=23.0)
    action = ProposedAction(zone_id=1, source="test", description="setback 1C", setpoint_delta_c=-1.0)
    result = sv.validate(action, zone, state)
    assert result.approved
    assert result.rule_triggered is None


def test_rejects_setpoint_below_temp_min():
    sv = SafetyValidator(_session_factory)
    # safety_limits is keyed by zone TYPE (all 6 canonical types are seeded
    # regardless of how many zones of that type are actively managed), so a
    # zone of a type this system no longer manages can still be constructed
    # ad hoc here to exercise that type's limits.
    zone = ZoneStatic(6, "Test Server Room", "Server / Equipment Room", 1, 25, 0)  # temp_min_c=16
    state = _make_zone_state(6, setpoint_c=17.0, occupancy_pct=0)
    action = ProposedAction(zone_id=6, source="test", description="too cold", setpoint_absolute_c=10.0)
    result = sv.validate(action, zone, state)
    assert not result.approved
    assert "temp" in result.rule_triggered


def test_rejects_setpoint_above_temp_max():
    sv = SafetyValidator(_session_factory)
    zone = ZONES_BY_ID[1]
    state = _make_zone_state(1, setpoint_c=23.0)
    action = ProposedAction(zone_id=1, source="test", description="too hot", setpoint_absolute_c=40.0)
    result = sv.validate(action, zone, state)
    assert not result.approved
    assert "temp" in result.rule_triggered


def test_rejects_ventilation_cut_that_would_exceed_co2(monkeypatch):
    sv = SafetyValidator(_session_factory)
    zone = ZONES_BY_ID[1]  # Perimeter Office, co2_max_ppm=1000
    state = _make_zone_state(1, occupancy_pct=90.0, co2_ppm=700.0, ventilation_frac=1.0)
    action = ProposedAction(
        zone_id=1, source="EnergyAgent", description="cut ventilation 70%",
        ventilation_frac=0.1,
    )
    result = sv.validate(action, zone, state)
    assert not result.approved
    assert "CO2" in result.rule_triggered


def test_cycling_limit_rejects_after_max_toggles_in_hour():
    sv = SafetyValidator(_session_factory)
    zone = ZONES_BY_ID[1]  # cycling_max_per_hour = 6
    limits = sv._limits_for(zone.type)
    max_cycles = limits.cycling_max_per_hour

    approvals = []
    for _ in range(max_cycles + 2):
        # zone reported as idle each time -> every proposed "cooling" is a
        # fresh idle->active toggle (compressor turning on from off)
        state = _make_zone_state(1, setpoint_c=23.0, hvac_status="idle")
        action = ProposedAction(
            zone_id=1, source="test", description="cycle",
            setpoint_delta_c=-0.1, hvac_mode_hint="cooling",
        )
        result = sv.validate(action, zone, state)
        approvals.append(result.approved)

    assert approvals[:max_cycles] == [True] * max_cycles
    assert approvals[max_cycles] is False


# ---------------- RuleBasedController ----------------


def test_rule_based_controller_holds_setpoint_when_no_limits_given():
    # No `limits` passed -> the generic "AI disabled" / "all proposals
    # rejected" fallback, where the zone may currently be perfectly fine.
    # Must stay a pure hold regardless of raw temp -- only a caller that has
    # already confirmed a genuine Tier-1 violation should pass limits in.
    rbc = RuleBasedController()
    for zone_id, zone in ZONES_BY_ID.items():
        state = _make_zone_state(zone_id, temp_c=99.0)  # even absurd state
        action = rbc.propose(zone, state)
        assert action.setpoint_delta_c == 0.0
        assert action.source == "RuleBasedController"


def test_rule_based_controller_proposal_passes_safety_when_current_state_is_safe():
    sv = SafetyValidator(_session_factory)
    rbc = RuleBasedController()
    zone = ZoneStatic(3, "Test Conference Room", "Conference Room", 1, 55, 14)
    state = _make_zone_state(3, setpoint_c=22.5)
    action = rbc.propose(zone, state)
    result = sv.validate(action, zone, state)
    assert result.approved


def test_rule_based_controller_corrects_toward_band_when_below_floor():
    # 2026-07-25 fix: a genuine Tier-1 violation (limits passed) must get an
    # ACTIVE correction, not a hold -- a passive hold when already outside
    # the safety band can never let the zone recover, since "still outside
    # the band" is exactly what re-triggers Tier-1 on the next tick too.
    sv = SafetyValidator(_session_factory)
    rbc = RuleBasedController()
    zone = ZONES_BY_ID[1]
    limits = sv._limits_for(zone.type)
    state = _make_zone_state(1, temp_c=limits.temp_min_c - 5.0, setpoint_c=23.0)

    action = rbc.propose(zone, state, limits)

    assert action.setpoint_delta_c is not None
    assert action.setpoint_delta_c > 0.0
    result = sv.validate(action, zone, state)
    assert result.approved  # the correction must never propose something the validator rejects


def test_rule_based_controller_corrects_toward_band_when_above_ceiling():
    sv = SafetyValidator(_session_factory)
    rbc = RuleBasedController()
    zone = ZONES_BY_ID[1]
    limits = sv._limits_for(zone.type)
    state = _make_zone_state(1, temp_c=limits.temp_max_c + 5.0, setpoint_c=23.0)

    action = rbc.propose(zone, state, limits)

    assert action.setpoint_delta_c is not None
    assert action.setpoint_delta_c < 0.0
    result = sv.validate(action, zone, state)
    assert result.approved


def test_rule_based_controller_correction_never_exceeds_the_band_even_at_the_edge():
    # Setpoint already pinned at the ceiling -- there's no further safe
    # room to push into, so the correction must clamp to a no-op rather
    # than propose something SafetyValidator would reject.
    sv = SafetyValidator(_session_factory)
    rbc = RuleBasedController()
    zone = ZONES_BY_ID[1]
    limits = sv._limits_for(zone.type)
    state = _make_zone_state(1, temp_c=limits.temp_min_c - 5.0, setpoint_c=limits.temp_max_c)

    action = rbc.propose(zone, state, limits)

    result = sv.validate(action, zone, state)
    assert result.approved
    assert action.setpoint_delta_c == 0.0


def test_rule_based_controller_ignores_limits_for_a_faulted_zone():
    # A fault means the reading may be unreliable -- an aggressive
    # correction based on a possibly-fake temperature isn't safe either,
    # so this must still fall through to a plain hold.
    sv = SafetyValidator(_session_factory)
    rbc = RuleBasedController()
    zone = ZONES_BY_ID[1]
    limits = sv._limits_for(zone.type)
    state = _make_zone_state(1, temp_c=limits.temp_min_c - 5.0, fault=True)

    action = rbc.propose(zone, state, limits)

    assert action.setpoint_delta_c == 0.0


# ---------------- HARD RULE: policy_weights can never affect SafetyValidator ----------------


def test_100pct_energy_weights_cannot_bypass_safety_violation():
    with Session(test_engine) as session:
        pw = session.get(PolicyWeights, 1)
        pw.energy, pw.comfort, pw.carbon, pw.cost = 100, 0, 0, 0
        session.add(pw)
        session.commit()

    sv = SafetyValidator(_session_factory)
    zone = ZONES_BY_ID[1]
    state = _make_zone_state(1, setpoint_c=23.0)
    # A setpoint that would blow way past the zone's hard temp_max — the
    # "most aggressive plausible energy-saving move" an EnergyAgent could
    # propose under a 100%-energy policy.
    action = ProposedAction(
        zone_id=1, source="EnergyAgent", description="aggressive setback",
        setpoint_absolute_c=35.0,
    )
    result = sv.validate(action, zone, state)
    assert not result.approved, "SafetyValidator must reject regardless of policy_weights"

    # restore
    with Session(test_engine) as session:
        pw = session.get(PolicyWeights, 1)
        pw.energy, pw.comfort, pw.carbon, pw.cost = 30, 30, 25, 15
        session.add(pw)
        session.commit()
