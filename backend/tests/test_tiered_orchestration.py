"""Step 6 acceptance tests: Tier 1 (instant, LLM-free) vs Tier 2 (LangGraph
multi-agent flow) dispatch, and Tier 3 (background predictive scheduler),
tied together by ControlLoop."""
import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine

from app.agents.supervisor import SupervisorAgent
from app.building.rc_thermal import RCThermalEngine
from app.building.zone_defs import ZONES_BY_ID
from app.db import init_db
from app.orchestration import forecast as forecast_mod
from app.orchestration.loop import ControlLoop
from app.orchestration.tiers import classify_tier, run_zone_decision
from app.safety.validator import SafetyValidator

test_engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
init_db(test_engine)


def _session_factory():
    return Session(test_engine)


def _fresh_stack():
    engine = RCThermalEngine()
    safety = SafetyValidator(_session_factory)
    supervisor = SupervisorAgent(safety, _session_factory)
    return engine, safety, supervisor


# ---------------- classify_tier ----------------


def test_classify_tier_normal_state_is_tier2():
    engine, safety, _ = _fresh_stack()
    zone = ZONES_BY_ID[1]
    state = engine.read_zone_state(1)
    limits = safety._limits_for(zone.type)
    assert classify_tier(state, limits) == "tier2"


def test_classify_tier_fault_is_tier1():
    engine, safety, _ = _fresh_stack()
    zone = ZONES_BY_ID[1]
    engine.inject_fault(1)
    state = engine.read_zone_state(1)
    limits = safety._limits_for(zone.type)
    assert classify_tier(state, limits) == "tier1"


def test_classify_tier_temp_out_of_bounds_is_tier1():
    engine, safety, _ = _fresh_stack()
    zone = ZONES_BY_ID[1]
    state = engine.read_zone_state(1)
    state.temp_c = 40.0
    limits = safety._limits_for(zone.type)
    assert classify_tier(state, limits) == "tier1"


def test_classify_tier_co2_over_limit_is_tier1():
    engine, safety, _ = _fresh_stack()
    zone = ZONES_BY_ID[1]
    state = engine.read_zone_state(1)
    limits = safety._limits_for(zone.type)
    state.co2_ppm = limits.co2_max_ppm + 1
    assert classify_tier(state, limits) == "tier1"


# ---------------- run_zone_decision dispatch ----------------


@pytest.mark.asyncio
async def test_tier1_zone_skips_llm_and_uses_rule_based():
    engine, safety, supervisor = _fresh_stack()
    engine.inject_fault(1)
    outcome = await run_zone_decision(1, engine, safety, supervisor)
    assert outcome.tier == "tier1"
    assert outcome.all_proposals == []
    assert outcome.chosen_proposal is None
    assert outcome.chosen_action.source == "RuleBasedController"


@pytest.mark.asyncio
async def test_tier2_zone_runs_full_agent_flow():
    engine, safety, supervisor = _fresh_stack()
    outcome = await run_zone_decision(1, engine, safety, supervisor)
    assert outcome.tier == "tier2"
    assert len(outcome.all_proposals) == 3
    assert outcome.status in ("Executed", "Blocked")


# ---------------- write_setpoint actually applied (2026-07-25 fix) ----------------
# Found: run_zone_decision computed/validated/logged a decision every tick but
# never called engine.write_setpoint at all -- an approved action had zero
# physical effect. These pin the fix down so it can't silently regress.


@pytest.mark.asyncio
async def test_approved_tier1_correction_is_applied_to_the_engine():
    engine, safety, supervisor = _fresh_stack()
    zone = ZONES_BY_ID[1]
    limits = safety._limits_for(zone.type)
    state = engine.read_zone_state(1)
    state.temp_c = limits.temp_min_c - 5.0  # force a genuine tier-1 violation
    setpoint_before = state.setpoint_c

    outcome = await run_zone_decision(1, engine, safety, supervisor)

    assert outcome.tier == "tier1"
    assert outcome.status == "Executed"
    assert outcome.chosen_action.setpoint_delta_c > 0.0  # actively corrects, not a passive hold
    # The whole point of the fix: the correction reached the engine, not just the log.
    assert engine.read_zone_state(1).setpoint_c > setpoint_before


@pytest.mark.asyncio
async def test_ai_disabled_zone_still_gets_pure_hold_not_a_correction():
    engine, safety, supervisor = _fresh_stack()
    setpoint_before = engine.read_zone_state(1).setpoint_c

    outcome = await run_zone_decision(1, engine, safety, supervisor, ai_enabled=False)

    assert outcome.tier == "tier1"
    assert outcome.chosen_action.setpoint_delta_c == 0.0
    assert engine.read_zone_state(1).setpoint_c == setpoint_before


def test_blocked_action_never_reaches_the_engine():
    from app.domain import ProposedAction, ValidationResult
    from app.orchestration.tiers import _apply_if_approved

    engine, _, _ = _fresh_stack()
    setpoint_before = engine.read_zone_state(1).setpoint_c
    action = ProposedAction(zone_id=1, source="test", description="test", setpoint_delta_c=5.0)
    rejected = ValidationResult(approved=False, reason="test rejection")

    _apply_if_approved(engine, action, rejected)

    assert engine.read_zone_state(1).setpoint_c == setpoint_before


# ---------------- Tier 3 forecast detection ----------------


def test_check_tier3_forecast_detects_heatwave(monkeypatch):
    engine, _, _ = _fresh_stack()
    t0 = engine.sim_time_s

    monkeypatch.setattr(
        forecast_mod.weather, "forecast_outdoor_temp",
        lambda t, horizon_hours, step_minutes=15: [
            {"t": t0, "temp_c": 26.0},
            {"t": t0 + 3 * 3600, "temp_c": 35.0},  # heatwave 3h out
        ],
    )
    monkeypatch.setattr(
        forecast_mod.weather, "forecast_grid_carbon",
        lambda t, horizon_hours, step_minutes=15: [{"t": t0, "carbon_g_per_kwh": 300.0}],
    )

    alert = forecast_mod.check_tier3_forecast(engine)
    assert alert is not None
    assert alert.trigger_reason == "heatwave_forecast"
    assert 2.5 <= alert.lead_hours <= 3.5
    assert all(ZONES_BY_ID[z].type in ("Perimeter Office", "Reception / Lobby") for z in alert.zone_ids)


def test_check_tier3_forecast_detects_carbon_spike(monkeypatch):
    engine, _, _ = _fresh_stack()
    t0 = engine.sim_time_s

    monkeypatch.setattr(
        forecast_mod.weather, "forecast_outdoor_temp",
        lambda t, horizon_hours, step_minutes=15: [{"t": t0, "temp_c": 26.0}],
    )
    monkeypatch.setattr(
        forecast_mod.weather, "forecast_grid_carbon",
        lambda t, horizon_hours, step_minutes=15: [
            {"t": t0, "carbon_g_per_kwh": 300.0},
            {"t": t0 + 2 * 3600, "carbon_g_per_kwh": 500.0},
        ],
    )

    alert = forecast_mod.check_tier3_forecast(engine)
    assert alert is not None
    assert alert.trigger_reason == "carbon_spike_forecast"
    assert 6 not in alert.zone_ids  # Server / Equipment Room excluded


def test_check_tier3_forecast_returns_none_when_nothing_predicted(monkeypatch):
    engine, _, _ = _fresh_stack()
    t0 = engine.sim_time_s
    monkeypatch.setattr(
        forecast_mod.weather, "forecast_outdoor_temp",
        lambda t, horizon_hours, step_minutes=15: [{"t": t0, "temp_c": 26.0}],
    )
    monkeypatch.setattr(
        forecast_mod.weather, "forecast_grid_carbon",
        lambda t, horizon_hours, step_minutes=15: [{"t": t0, "carbon_g_per_kwh": 300.0}],
    )
    assert forecast_mod.check_tier3_forecast(engine) is None


# ---------------- ControlLoop ----------------


@pytest.mark.asyncio
async def test_control_loop_tick_physics_advances_sim_time():
    engine, safety, supervisor = _fresh_stack()
    loop = ControlLoop(engine, safety, supervisor)
    t0 = engine.sim_time_s
    loop.tick_physics(60)
    assert engine.sim_time_s == t0 + 60


@pytest.mark.asyncio
async def test_control_loop_tick_decisions_covers_every_managed_zone():
    engine, safety, supervisor = _fresh_stack()
    seen = []
    loop = ControlLoop(engine, safety, supervisor, on_decision=lambda o: seen.append(o.zone_id))
    outcomes = await loop.tick_decisions()
    assert len(outcomes) == 1
    assert sorted(seen) == [1]


@pytest.mark.asyncio
async def test_control_loop_tick_forecast_triggers_alert_and_extra_decisions(monkeypatch):
    engine, safety, supervisor = _fresh_stack()
    decided_zones = []
    alerts_fired = []
    loop = ControlLoop(
        engine, safety, supervisor,
        on_decision=lambda o: decided_zones.append(o.zone_id),
        on_alert=lambda a: alerts_fired.append(a.id),
    )

    fake_alert = forecast_mod.ForecastAlert(
        id="test-alert-1", text="test", zone_ids=[1], trigger_reason="heatwave_forecast", lead_hours=3.0,
    )
    calls = {"n": 0}

    def fake_check(engine_arg):
        calls["n"] += 1
        return fake_alert if calls["n"] == 1 else None

    monkeypatch.setattr("app.orchestration.loop.check_tier3_forecast", fake_check)

    result1 = await loop.tick_forecast()
    assert result1 is fake_alert
    assert alerts_fired == ["test-alert-1"]
    assert decided_zones == [1]

    # a second poll that returns the SAME alert id should not re-fire or re-decide
    loop._active_alert_ids.add("test-alert-1")  # simulate normal poll finding it still active
    result2 = await loop.tick_forecast()
    assert result2 is None
    assert alerts_fired == ["test-alert-1"]
