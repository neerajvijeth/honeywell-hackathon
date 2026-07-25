"""Deterministic synthetic weather + grid-carbon-intensity drivers.

No real EPW file / live carbon API is wired in (see app/building/energyplus_probe.py
for why we're in RC-thermal mode). Instead this models a subtropical climate
(diurnal + mild seasonal cycle) and a solar-heavy grid's carbon curve
(midday dip, evening peak) with deterministic hash-based jitter so that
repeated calls for the same minute bucket are reproducible — required by
Step 8's counterfactual replay, which re-simulates the same window twice
(baseline vs actual) and must see identical weather both times.
"""
import hashlib
import math
from datetime import datetime, timezone


def _jitter(seed_key: str, spread: float) -> float:
    h = hashlib.sha256(seed_key.encode()).hexdigest()
    frac = int(h[:8], 16) / 0xFFFFFFFF  # 0..1
    return (frac * 2 - 1) * spread


def _minute_bucket(t_epoch_s: float) -> int:
    return int(t_epoch_s // 60)


def outdoor_temp_c(t_epoch_s: float) -> float:
    dt = datetime.fromtimestamp(t_epoch_s, tz=timezone.utc)
    hour_frac = dt.hour + dt.minute / 60.0
    day_of_year = dt.timetuple().tm_yday

    seasonal = 28.0 + 4.0 * math.sin(2 * math.pi * (day_of_year - 110) / 365.0)
    diurnal = 6.0 * math.sin(2 * math.pi * (hour_frac - 9.5) / 24.0)
    jitter = _jitter(f"temp:{_minute_bucket(t_epoch_s)}", 0.6)
    return seasonal + diurnal + jitter


def outdoor_humidity_pct(t_epoch_s: float) -> float:
    dt = datetime.fromtimestamp(t_epoch_s, tz=timezone.utc)
    hour_frac = dt.hour + dt.minute / 60.0
    base = 60.0 - 12.0 * math.sin(2 * math.pi * (hour_frac - 9.5) / 24.0)
    jitter = _jitter(f"hum:{_minute_bucket(t_epoch_s)}", 3.0)
    return max(25.0, min(90.0, base + jitter))


def grid_carbon_intensity_g_per_kwh(t_epoch_s: float) -> float:
    """Solar-heavy grid proxy: dips midday, peaks morning/evening ramp."""
    dt = datetime.fromtimestamp(t_epoch_s, tz=timezone.utc)
    hour_frac = dt.hour + dt.minute / 60.0
    base = 400.0
    solar_dip = -140.0 * math.exp(-((hour_frac - 13.0) ** 2) / (2 * 3.2 ** 2))
    evening_peak = 130.0 * math.exp(-((hour_frac - 19.5) ** 2) / (2 * 1.8 ** 2))
    jitter = _jitter(f"carbon:{_minute_bucket(t_epoch_s)}", 12.0)
    return max(80.0, base + solar_dip + evening_peak + jitter)


def forecast_grid_carbon(t_epoch_s: float, horizon_hours: float, step_minutes: int = 15) -> list[dict]:
    """Used by Tier-3 predictive scheduler (Step 6) and CarbonAgent (Step 5)."""
    points = []
    steps = int(horizon_hours * 60 / step_minutes)
    for i in range(steps + 1):
        t = t_epoch_s + i * step_minutes * 60
        points.append({"t": t, "carbon_g_per_kwh": grid_carbon_intensity_g_per_kwh(t)})
    return points


def forecast_outdoor_temp(t_epoch_s: float, horizon_hours: float, step_minutes: int = 15) -> list[dict]:
    points = []
    steps = int(horizon_hours * 60 / step_minutes)
    for i in range(steps + 1):
        t = t_epoch_s + i * step_minutes * 60
        points.append({"t": t, "temp_c": outdoor_temp_c(t)})
    return points
