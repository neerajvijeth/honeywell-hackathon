"""FeatureEngineering (Step 5): compresses raw zone state into the compact
per-zone bundle agents actually receive. Agents never see raw sensor dumps
(full history arrays, etc.) — only this."""
from dataclasses import dataclass, field
from datetime import datetime, timezone

from app.building import weather
from app.building.rc_thermal import (
    RCThermalEngine,
    next_conference_booking_minutes,
    occupancy_forecast_pct,
    pmv_estimate,
)
from app.building.zone_defs import ZONES_BY_ID


@dataclass
class ZoneFeatures:
    zone_id: int
    zone_type: str
    pmv: float
    cooling_demand_frac: float  # 0..1, saturates at 2°C over setpoint
    occupancy_now_pct: float
    occupancy_forecast_30min_pct: float
    energy_intensity_wh_per_m2: float
    setpoint_c: float
    temp_c: float
    co2_ppm: float
    outdoor_temp_c: float
    grid_carbon_now_g_per_kwh: float
    carbon_forecast_3h: list[dict] = field(default_factory=list)  # [{t, carbon_g_per_kwh}]
    minutes_to_next_booking: float | None = None
    memory_hint: str = ""  # populated by Step 7 once it exists; empty until then
    learned_comfort_offset: float = 0.0  # populated by Step 7's daily reflection job


def compute_zone_features(
    engine: RCThermalEngine,
    zone_id: int,
    memory_hint: str = "",
    learned_comfort_offset: float = 0.0,
) -> ZoneFeatures:
    zone = ZONES_BY_ID[zone_id]
    state = engine.read_zone_state(zone_id)
    sim_time_s = engine.sim_time_s

    error_over_setpoint = state.temp_c - state.setpoint_c
    cooling_demand_frac = max(0.0, min(1.0, error_over_setpoint / 2.0))

    future_dt = datetime.fromtimestamp(sim_time_s + 30 * 60, tz=timezone.utc)
    occupancy_forecast = occupancy_forecast_pct(zone, future_dt)

    energy_intensity = (state.interval_energy_kwh * 1000.0) / max(zone.area_m2, 1.0)

    minutes_to_booking = (
        next_conference_booking_minutes(sim_time_s) if zone.type == "Conference Room" else None
    )

    return ZoneFeatures(
        zone_id=zone_id,
        zone_type=zone.type,
        pmv=pmv_estimate(state.temp_c, state.humidity_pct) + learned_comfort_offset,
        cooling_demand_frac=cooling_demand_frac,
        occupancy_now_pct=state.occupancy_pct,
        occupancy_forecast_30min_pct=occupancy_forecast,
        energy_intensity_wh_per_m2=energy_intensity,
        setpoint_c=state.setpoint_c,
        temp_c=state.temp_c,
        co2_ppm=state.co2_ppm,
        outdoor_temp_c=weather.outdoor_temp_c(sim_time_s),
        grid_carbon_now_g_per_kwh=weather.grid_carbon_intensity_g_per_kwh(sim_time_s),
        carbon_forecast_3h=weather.forecast_grid_carbon(sim_time_s, horizon_hours=3.0, step_minutes=30),
        minutes_to_next_booking=minutes_to_booking,
        memory_hint=memory_hint,
        learned_comfort_offset=learned_comfort_offset,
    )


def format_features_prompt(features: ZoneFeatures) -> str:
    """Compact text block fed to all three agents — never the raw
    ZoneDynamicState / history arrays."""
    lines = [
        f"Zone {features.zone_id} ({features.zone_type}):",
        f"  temp={features.temp_c:.1f}C setpoint={features.setpoint_c:.1f}C outdoor={features.outdoor_temp_c:.1f}C",
        f"  PMV={features.pmv:+.2f} (comfort band is -0.5..+0.5)",
        f"  cooling_demand_frac={features.cooling_demand_frac:.2f} (0=none, 1=at capacity)",
        f"  occupancy_now={features.occupancy_now_pct:.0f}% occupancy_in_30min={features.occupancy_forecast_30min_pct:.0f}%",
        f"  co2={features.co2_ppm:.0f}ppm energy_intensity={features.energy_intensity_wh_per_m2:.1f}Wh/m2",
        f"  grid_carbon_now={features.grid_carbon_now_g_per_kwh:.0f}gCO2/kWh",
    ]
    if features.carbon_forecast_3h:
        peak = max(features.carbon_forecast_3h, key=lambda p: p["carbon_g_per_kwh"])
        trough = min(features.carbon_forecast_3h, key=lambda p: p["carbon_g_per_kwh"])
        lines.append(
            f"  next 3h grid carbon: low {trough['carbon_g_per_kwh']:.0f} / high {peak['carbon_g_per_kwh']:.0f} gCO2/kWh"
        )
    if features.minutes_to_next_booking is not None:
        lines.append(f"  next booking in {features.minutes_to_next_booking:.0f} min")
    if features.memory_hint:
        lines.append(f"  similar past cases: {features.memory_hint}")
    else:
        lines.append("  similar past cases: none on record yet")
    return "\n".join(lines)
