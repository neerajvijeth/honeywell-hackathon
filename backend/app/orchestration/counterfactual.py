"""Shared helper: 'action taken' vs 'held instead', over the same short
fixed window, using only data available at decision time —
app.building.rc_thermal.RCThermalEngine.simulate_forward is a pure function
of current zone state + weather at call time, never anything from later in
a full run, so this comparison has no lookahead bias.

Used by Step 7's memory (actual vs. predicted deltas for the reflection
job) and Step 8's counterfactual decision log (the frontend's baseline/
actual series) — built once here so neither reimplements it.
"""
from app.building.rc_thermal import RCThermalEngine
from app.domain import ProposedAction


def _resolved_setpoint(action: ProposedAction, current_setpoint: float) -> float:
    if action.setpoint_absolute_c is not None:
        return action.setpoint_absolute_c
    if action.setpoint_delta_c is not None:
        return current_setpoint + action.setpoint_delta_c
    return current_setpoint


def simulate_action_vs_baseline(
    engine: RCThermalEngine,
    zone_id: int,
    action: ProposedAction,
    horizon_minutes: float = 15.0,
) -> tuple[list[dict], list[dict]]:
    """Returns (actual_series, baseline_series): {setpoint, energy, pmv,
    carbon} samples — the exact shape the frontend's Decision.baseline /
    Decision.actual expect."""
    current = engine.read_zone_state(zone_id)
    resolved_setpoint = _resolved_setpoint(action, current.setpoint_c)
    resolved_ventilation = action.ventilation_frac if action.ventilation_frac is not None else current.ventilation_frac

    actual_series = engine.simulate_forward(
        zone_id, horizon_minutes,
        setpoint_override=resolved_setpoint, ventilation_override=resolved_ventilation,
    )
    baseline_series = engine.simulate_forward(
        zone_id, horizon_minutes,
        setpoint_override=current.setpoint_c, ventilation_override=current.ventilation_frac,
    )
    return actual_series, baseline_series


def total_energy_kwh(series: list[dict], step_minutes: float = 3.0) -> float:
    """`series[i]["energy"]` from simulate_forward is a hourly-normalized
    rate (kWh/h during that step), not the kWh actually drawn in the step —
    multiply back by the step duration to recover total kWh consumed."""
    step_hours = step_minutes / 60.0
    return sum(s["energy"] for s in series) * step_hours


def total_energy_kwh_delta(actual_series: list[dict], baseline_series: list[dict], step_minutes: float = 3.0) -> float:
    """Total kWh impact over the whole window — negative = saved vs.
    holding, matching the frontend's Decision.netImpactKwh convention."""
    return total_energy_kwh(actual_series, step_minutes) - total_energy_kwh(baseline_series, step_minutes)


def aggregate_deltas(actual_series: list[dict], baseline_series: list[dict]) -> dict:
    """Collapses two trajectories into scalar deltas — comparable to an
    agent's own scalar estimate."""
    n = min(len(actual_series), len(baseline_series))
    if n == 0:
        return {"energy_delta_kwh": 0.0, "comfort_delta_pmv": 0.0, "carbon_delta_kg": 0.0}
    energy_delta = sum(actual_series[i]["energy"] - baseline_series[i]["energy"] for i in range(n)) / n
    comfort_delta = sum(abs(actual_series[i]["pmv"]) - abs(baseline_series[i]["pmv"]) for i in range(n)) / n
    carbon_delta = sum(actual_series[i]["carbon"] - baseline_series[i]["carbon"] for i in range(n)) / n
    return {"energy_delta_kwh": energy_delta, "comfort_delta_pmv": comfort_delta, "carbon_delta_kg": carbon_delta}
