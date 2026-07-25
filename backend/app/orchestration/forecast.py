"""Tier 3 (Step 6): background predictive scheduler. Independent of the
live per-zone control loop's timing — polled on its own cadence
(app.config.TIER3_FORECAST_POLL_SECONDS) and, when a predicted event
crosses a threshold within the lookahead horizon, proactively triggers a
Tier-2 decision for the affected zones NOW, ahead of when they'd normally
be revisited."""
from dataclasses import dataclass

from app.building import weather
from app.building.rc_thermal import RCThermalEngine
from app.building.zone_defs import ZONES

FORECAST_HORIZON_HOURS = 4.0
FORECAST_STEP_MINUTES = 15
MIN_LEAD_HOURS = 0.5  # don't fire an alert for something about to happen in the next few minutes anyway
HEATWAVE_OUTDOOR_C = 33.0
CARBON_SPIKE_G_PER_KWH = 480.0


@dataclass
class ForecastAlert:
    id: str
    text: str
    zone_ids: list[int]
    trigger_reason: str  # "heatwave_forecast" | "carbon_spike_forecast"
    lead_hours: float


def check_tier3_forecast(engine: RCThermalEngine) -> ForecastAlert | None:
    t0 = engine.sim_time_s
    temp_forecast = weather.forecast_outdoor_temp(t0, FORECAST_HORIZON_HOURS, FORECAST_STEP_MINUTES)
    carbon_forecast = weather.forecast_grid_carbon(t0, FORECAST_HORIZON_HOURS, FORECAST_STEP_MINUTES)

    hot_points = [p for p in temp_forecast if p["temp_c"] >= HEATWAVE_OUTDOOR_C]
    if hot_points:
        lead_hours = (hot_points[0]["t"] - t0) / 3600.0
        if lead_hours >= MIN_LEAD_HOURS:
            perimeter_zones = [z.id for z in ZONES if "Perimeter" in z.type or z.type == "Reception / Lobby"]
            return ForecastAlert(
                id=f"heatwave-{int(t0)}",
                text=(
                    f"Heatwave forecast in {lead_hours:.0f} hours — pre-cooling Zones "
                    f"{', '.join(str(z) for z in perimeter_zones)} using low-carbon morning energy."
                ),
                zone_ids=perimeter_zones,
                trigger_reason="heatwave_forecast",
                lead_hours=lead_hours,
            )

    spike_points = [p for p in carbon_forecast if p["carbon_g_per_kwh"] >= CARBON_SPIKE_G_PER_KWH]
    if spike_points:
        lead_hours = (spike_points[0]["t"] - t0) / 3600.0
        if lead_hours >= MIN_LEAD_HOURS:
            zone_ids = [z.id for z in ZONES if z.type != "Server / Equipment Room"]
            return ForecastAlert(
                id=f"carbon-spike-{int(t0)}",
                text=(
                    f"Grid carbon spike forecast in {lead_hours:.0f} hours — shifting "
                    f"load into the current low-carbon window across {len(zone_ids)} zones."
                ),
                zone_ids=zone_ids,
                trigger_reason="carbon_spike_forecast",
                lead_hours=lead_hours,
            )

    return None
