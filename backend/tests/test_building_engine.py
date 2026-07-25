"""Step 2 acceptance test: list zones, read zone state, read energy meters,
write a setpoint change, run a simulation step and get results — same
checklist the spec asks for against EnergyPlus-MCP, run here against the
RC-thermal fallback engine."""
from app.building.engine import get_engine, physics_status
from app.building.schemas import SetpointCommand


def test_physics_mode_is_flagged_rc_thermal():
    status = physics_status()
    assert status["mode"] == "rc_thermal"
    assert "EnergyPlus" in status["reason"]


def test_list_zones_matches_the_single_managed_zone():
    engine = get_engine()
    zones = engine.list_zones()
    assert len(zones) == 1
    assert zones[0].id == 1
    assert zones[0].type == "Perimeter Office"


def test_read_zone_state_has_expected_fields():
    engine = get_engine()
    state = engine.read_zone_state(1)
    assert 10 < state.temp_c < 40
    assert 0 <= state.humidity_pct <= 100
    assert 0 <= state.occupancy_pct <= 100
    assert state.co2_ppm > 0
    assert state.hvac_status in {"cooling", "heating", "idle", "pre-cool", "fault"}


def test_read_energy_meters():
    engine = get_engine()
    engine.step(60)  # warm up one interval so interval_kwh is nonzero-ish
    meters = engine.read_energy_meters()
    assert len(meters) == 1
    assert all(m.cumulative_kwh >= 0 for m in meters)


def test_write_setpoint_changes_state_and_affects_next_step():
    engine = get_engine()
    before = engine.read_zone_state(1).setpoint_c
    engine.write_setpoint(SetpointCommand(zone_id=1, delta_c=2.0))
    after = engine.read_zone_state(1).setpoint_c
    assert after == before + 2.0

    engine.write_setpoint(SetpointCommand(zone_id=1, setpoint_c=18.0))
    assert engine.read_zone_state(1).setpoint_c == 18.0
    result = engine.step(300)
    # setpoint far below current temp -> zone must be actively cooling
    assert result.zones[1].hvac_status == "cooling"


def test_run_simulation_step_returns_results():
    engine = get_engine()
    t0 = engine.sim_time_s
    result = engine.step(300)
    assert result.sim_time_s == t0 + 300
    assert len(result.zones) == 1
    assert isinstance(result.outdoor_temp_c, float)
    assert isinstance(result.grid_carbon_g_per_kwh, float)


def test_simulate_forward_does_not_mutate_live_state():
    engine = get_engine()
    live_before = engine.read_zone_state(1).temp_c
    series = engine.simulate_forward(1, horizon_minutes=30, setpoint_override=17.0)
    assert len(series) > 0
    assert all({"setpoint", "energy", "pmv", "carbon"} <= s.keys() for s in series)
    live_after = engine.read_zone_state(1).temp_c
    assert live_before == live_after


def test_fault_injection_and_clear():
    engine = get_engine()
    engine.inject_fault(1)
    assert engine.read_zone_state(1).fault is True
    result = engine.step(60)
    assert result.zones[1].hvac_status == "fault"
    engine.clear_fault(1)
    assert engine.read_zone_state(1).fault is False
