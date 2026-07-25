"""Wires the memory store into the live control loop: factories producing
the exact callables app.orchestration.loop.ControlLoop already accepts
(memory_hint_provider, learned_offset_provider) plus an on_decision hook
that records each resolved decision."""
from datetime import datetime, timezone

from app.building import weather
from app.building.zone_defs import ZONES_BY_ID
from app.memory.store import find_similar_cases, format_memory_hint, record_decision_outcome
from app.models import ZoneLearnedOffset
from app.orchestration.counterfactual import aggregate_deltas, simulate_action_vs_baseline


def _hour_and_day_type(sim_time_s: float) -> tuple[int, str]:
    dt = datetime.fromtimestamp(sim_time_s, tz=timezone.utc)
    return dt.hour, ("weekend" if dt.weekday() >= 5 else "weekday")


def make_memory_hint_provider(engine, session_factory):
    def provider(zone_id: int) -> str:
        zone = ZONES_BY_ID[zone_id]
        state = engine.read_zone_state(zone_id)
        hour, day_type = _hour_and_day_type(engine.sim_time_s)
        outdoor_temp = weather.outdoor_temp_c(engine.sim_time_s)
        records = find_similar_cases(
            session_factory,
            zone_id=zone_id, zone_type=zone.type, outdoor_temp_c=outdoor_temp,
            occupancy_pct=state.occupancy_pct, hour_of_day=hour, day_type=day_type,
            top_k=2,
        )
        return format_memory_hint(records)
    return provider


def make_learned_offset_provider(session_factory):
    def provider(zone_id: int) -> float:
        with session_factory() as session:
            row = session.get(ZoneLearnedOffset, zone_id)
        return row.comfort_pmv_offset if row else 0.0
    return provider


def build_memory_recorder(engine, session_factory):
    """Returns an on_decision-shaped callable (see ControlLoop) that
    records a MemoryRecord for every resolved decision, predicted (agent's
    own estimate) vs actual (physics-simulated, via the same
    counterfactual helper Step 8 uses)."""

    def recorder(outcome) -> None:
        zone = ZONES_BY_ID[outcome.zone_id]
        state = engine.read_zone_state(outcome.zone_id)
        hour, day_type = _hour_and_day_type(engine.sim_time_s)
        outdoor_temp = weather.outdoor_temp_c(engine.sim_time_s)

        predicted = outcome.chosen_proposal
        predicted_energy = predicted.estimated_energy_delta_kwh if predicted else 0.0
        predicted_comfort = predicted.estimated_comfort_delta if predicted else 0.0
        predicted_carbon = predicted.estimated_carbon_delta if predicted else 0.0

        actual_series, baseline_series = simulate_action_vs_baseline(
            engine, outcome.zone_id, outcome.chosen_action, horizon_minutes=15.0,
        )
        actual = aggregate_deltas(actual_series, baseline_series)

        record_decision_outcome(
            session_factory,
            zone_id=outcome.zone_id, zone_type=zone.type, outdoor_temp_c=outdoor_temp,
            occupancy_pct=state.occupancy_pct, hour_of_day=hour, day_type=day_type,
            action=outcome.chosen_action.description,
            predicted_energy_delta_kwh=predicted_energy,
            predicted_comfort_delta_pmv=predicted_comfort,
            predicted_carbon_delta_kg=predicted_carbon,
            actual_energy_delta_kwh=actual["energy_delta_kwh"],
            actual_comfort_delta_pmv=actual["comfort_delta_pmv"],
            actual_carbon_delta_kg=actual["carbon_delta_kg"],
            t=engine.sim_time_s * 1000,
        )

    return recorder
