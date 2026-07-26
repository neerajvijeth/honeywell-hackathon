"""RC-thermal-model physics approximation (fallback used when the real
EnergyPlus co-sim server is unreachable — see app/building/engine.py). One
lumped 1R1C node per zone:

    dT/dt = [ (T_out - T)/R_env + Q_internal + Q_hvac ] / C_thermal

driven by a synthetic weather trace (app/building/weather.py) and an
occupancy schedule. HVAC is a capacity-limited proportional controller
tracking each zone's setpoint; CO2 is a first-order lag toward an
occupancy/ventilation-dependent target. This is intentionally simple —
it is a believable stand-in for a real BEM, not a certified IAQ/thermal
comfort simulator.
"""
import copy
import time
from datetime import datetime, timezone

from app.building import weather
from app.building.schemas import (
    EnergyMeterReading,
    SetpointCommand,
    SimulationStepResult,
    ZoneDynamicState,
)
from app.building.zone_defs import (
    OUTDOOR_CO2_PPM,
    THERMAL_PARAMS,
    ZONES,
    ZONES_BY_ID,
    ZoneStatic,
)

DEFAULT_SETPOINT_C = {
    "Perimeter Office": 23.0,
    "Conference Room": 22.5,
    "Open Floor / Core": 23.5,
    "Reception / Lobby": 23.5,
    "Server / Equipment Room": 20.0,
    "Storage / Back Office": 24.0,
}

DEADBAND_C = 0.3


def _zone_jitter_pct(zone: ZoneStatic) -> float:
    """Small deterministic per-zone offset so same-type zones (e.g. the
    three Perimeter Offices) don't evolve in perfect lockstep — real
    neighboring rooms never read bit-identical occupancy/temperature even
    under otherwise-identical conditions. Stable across runs (no RNG)."""
    return ((zone.id * 37) % 11 - 5) * 0.6  # roughly -3..+3 percentage points


def _occupancy_pct(zone: ZoneStatic, dt: datetime) -> float:
    if zone.type == "Server / Equipment Room":
        return 0.0
    weekday = dt.weekday() < 5
    hour = dt.hour + dt.minute / 60.0
    jitter = _zone_jitter_pct(zone)
    if not weekday:
        return max(0.0, (4.0 if zone.type == "Reception / Lobby" else 0.0) + jitter)
    if hour < 7.5 or hour > 19.5:
        return max(0.0, 2.0 + jitter)
    # office bell curve, peaks midday, lunch dip
    ramp = max(0.0, 1.0 - abs(hour - 13.0) / 7.0)
    lunch_dip = 0.25 if 12.5 <= hour <= 13.5 else 0.0
    base = max(0.0, ramp - lunch_dip)
    if zone.type == "Conference Room":
        # bursty: mostly empty, occasionally fully booked
        bucket = int(dt.timestamp() // 1800)
        return max(0.0, (85.0 if bucket % 5 == 0 and 8 <= hour <= 18 else 5.0) + jitter)
    return round(max(0.0, min(95.0, base * 100 + 5 + jitter)))


def occupancy_forecast_pct(zone: ZoneStatic, dt) -> float:
    """Public wrapper so feature engineering (Step 5) can preview
    occupancy at a future timestamp using the same schedule the physics
    engine itself drives from — kept as one function so they can never
    silently diverge."""
    return _occupancy_pct(zone, dt)


CONFERENCE_BUCKET_SECONDS = 1800


def next_conference_booking_minutes(sim_time_s: float, horizon_hours: float = 6.0) -> float | None:
    """Minutes until the next occupied 30-min booking bucket for a
    Conference Room zone, using the exact same bucket rule _occupancy_pct
    uses (bucket % 5 == 0, business hours) so this can never drift out of
    sync with what will actually happen physically. None if nothing is
    booked within the horizon."""
    horizon_s = horizon_hours * 3600
    t = sim_time_s
    end = sim_time_s + horizon_s
    while t <= end:
        dt = datetime.fromtimestamp(t, tz=timezone.utc)
        hour = dt.hour + dt.minute / 60.0
        bucket = int(dt.timestamp() // CONFERENCE_BUCKET_SECONDS)
        bucket_start_s = bucket * CONFERENCE_BUCKET_SECONDS
        if bucket % 5 == 0 and 8 <= hour <= 18 and bucket_start_s > sim_time_s:
            return (bucket_start_s - sim_time_s) / 60.0
        t += CONFERENCE_BUCKET_SECONDS
    return None


def pmv_estimate(temp_c: float, humidity_pct: float) -> float:
    v = 0.25 * (temp_c - 23.0) + 0.02 * (humidity_pct - 50.0)
    return max(-2.0, min(2.0, v))


def _seed_zone_state(zone: ZoneStatic, dt: datetime) -> ZoneDynamicState:
    setpoint = DEFAULT_SETPOINT_C[zone.type]
    temp = setpoint + 0.3
    hum = 50.0
    now_ms = dt.timestamp() * 1000
    history = [
        {"t": now_ms - (24 - i) * 60_000, "temp": temp, "energy": 1.5}
        for i in range(24)
    ]
    return ZoneDynamicState(
        zone_id=zone.id,
        temp_c=temp,
        humidity_pct=hum,
        occupancy_pct=_occupancy_pct(zone, dt),
        co2_ppm=500.0,
        setpoint_c=setpoint,
        hvac_status="idle",
        fault=False,
        ventilation_frac=1.0,
        history=history,
    )


def _advance_zone(
    state: ZoneDynamicState,
    zone: ZoneStatic,
    outdoor_temp: float,
    outdoor_hum: float,
    dt_hours: float,
    sim_dt: datetime,
    force_occupancy: bool = True,
) -> float:
    """Mutates `state` in place one physics step forward. Returns the
    electrical energy (kWh) drawn during this interval."""
    params = THERMAL_PARAMS[zone.type]

    if force_occupancy:
        state.occupancy_pct = _occupancy_pct(zone, sim_dt)
    occupant_count = state.occupancy_pct / 100.0 * zone.capacity

    q_internal_kw = params.gain_per_occupant_kw * occupant_count + params.base_load_kw
    q_env_kw = (outdoor_temp - state.temp_c) / params.r_env

    error = state.setpoint_c - state.temp_c
    if state.fault:
        q_hvac_kw = 0.0
        hvac_status = "fault"
    elif error < -DEADBAND_C:
        k = params.cooling_capacity_kw / 2.0
        q_hvac_kw = max(-params.cooling_capacity_kw, k * error)
        hvac_status = "cooling"
    elif error > DEADBAND_C:
        k = params.heating_capacity_kw / 2.0
        q_hvac_kw = min(params.heating_capacity_kw, k * error)
        hvac_status = "heating"
    else:
        q_hvac_kw = 0.0
        hvac_status = "idle"

    d_temp = (q_env_kw + q_internal_kw + q_hvac_kw) / params.c_thermal * dt_hours
    state.temp_c = state.temp_c + d_temp

    d_hum = (outdoor_hum - state.humidity_pct) * min(1.0, dt_hours * 1.5)
    state.humidity_pct = max(20.0, min(90.0, state.humidity_pct + d_hum))

    vent = max(0.05, state.ventilation_frac)
    gain_per_occ_ppm = 3000.0 / max(zone.area_m2, 10.0)
    co2_target = OUTDOOR_CO2_PPM + occupant_count * gain_per_occ_ppm / vent
    state.co2_ppm = state.co2_ppm + (co2_target - state.co2_ppm) * min(1.0, dt_hours * 4.0)

    if state.hvac_status == "pre-cool" and hvac_status == "cooling":
        # honor an upstream pre-cool label for this tick if still cooling
        pass
    else:
        state.hvac_status = hvac_status

    hvac_elec_kw = abs(q_hvac_kw) / (params.cooling_cop if q_hvac_kw < 0 else params.heating_cop) if q_hvac_kw != 0 else 0.0
    interval_kwh = (hvac_elec_kw + params.base_load_kw) * dt_hours
    state.interval_energy_kwh = interval_kwh
    state.cumulative_energy_kwh += interval_kwh
    return interval_kwh


class RCThermalEngine:
    """Implements the same surface a real EnergyPlus-MCP wrapper would:
    list_zones / read_zone_state / read_energy_meters / write_setpoint /
    step (advance simulation)."""

    mode = "rc_thermal"

    def __init__(self, sim_start_epoch: float | None = None):
        self.sim_time_s = sim_start_epoch if sim_start_epoch is not None else time.time()
        dt0 = datetime.fromtimestamp(self.sim_time_s, tz=timezone.utc)
        self.zones: dict[int, ZoneDynamicState] = {
            z.id: _seed_zone_state(z, dt0) for z in ZONES
        }

    # ---- read side ----
    def list_zones(self) -> list[ZoneStatic]:
        return ZONES

    def read_zone_state(self, zone_id: int) -> ZoneDynamicState:
        return self.zones[zone_id]

    def read_all_zone_states(self) -> dict[int, ZoneDynamicState]:
        return self.zones

    def read_energy_meters(self) -> list[EnergyMeterReading]:
        return [
            EnergyMeterReading(
                zone_id=z.id,
                interval_kwh=self.zones[z.id].interval_energy_kwh,
                cumulative_kwh=self.zones[z.id].cumulative_energy_kwh,
                hvac_status=self.zones[z.id].hvac_status,
            )
            for z in ZONES
        ]

    # ---- write side ----
    def write_setpoint(self, cmd: SetpointCommand) -> None:
        state = self.zones[cmd.zone_id]
        if cmd.setpoint_c is not None:
            state.setpoint_c = cmd.setpoint_c
        if cmd.delta_c is not None:
            state.setpoint_c += cmd.delta_c
        if cmd.ventilation_frac is not None:
            state.ventilation_frac = max(0.0, min(1.0, cmd.ventilation_frac))
        if cmd.hvac_mode is not None:
            state.hvac_status = cmd.hvac_mode

    def inject_fault(self, zone_id: int) -> None:
        self.zones[zone_id].fault = True
        self.zones[zone_id].hvac_status = "fault"

    def clear_fault(self, zone_id: int) -> None:
        self.zones[zone_id].fault = False

    # ---- simulation ----
    def step(self, dt_seconds: float) -> SimulationStepResult:
        self.sim_time_s += dt_seconds
        dt_hours = dt_seconds / 3600.0
        sim_dt = datetime.fromtimestamp(self.sim_time_s, tz=timezone.utc)
        outdoor_temp = weather.outdoor_temp_c(self.sim_time_s)
        outdoor_hum = weather.outdoor_humidity_pct(self.sim_time_s)
        carbon = weather.grid_carbon_intensity_g_per_kwh(self.sim_time_s)

        for z in ZONES:
            state = self.zones[z.id]
            _advance_zone(state, z, outdoor_temp, outdoor_hum, dt_hours, sim_dt)
            state.history = [
                *state.history[1:],
                {"t": self.sim_time_s * 1000, "temp": state.temp_c, "energy": state.interval_energy_kwh},
            ]

        return SimulationStepResult(
            sim_time_s=self.sim_time_s,
            zones=self.zones,
            outdoor_temp_c=outdoor_temp,
            outdoor_humidity_pct=outdoor_hum,
            grid_carbon_g_per_kwh=carbon,
        )

    # ---- lookahead (Step 8 counterfactual + Step 5 agent estimates) ----
    def simulate_forward(
        self,
        zone_id: int,
        horizon_minutes: float,
        setpoint_override: float | None = None,
        ventilation_override: float | None = None,
        step_minutes: float = 3.0,
    ) -> list[dict]:
        """Clones the given zone's current state and rolls it forward
        `horizon_minutes` under a fixed action, WITHOUT mutating live state
        or depending on anything past the current sim_time_s. Returns a
        series of {setpoint, energy, pmv, carbon} samples matching the
        frontend's Decision.baseline / Decision.actual shape."""
        zone = ZONES_BY_ID[zone_id]
        state = copy.deepcopy(self.zones[zone_id])
        if setpoint_override is not None:
            state.setpoint_c = setpoint_override
        if ventilation_override is not None:
            state.ventilation_frac = ventilation_override

        t = self.sim_time_s
        dt_seconds = step_minutes * 60.0
        dt_hours = dt_seconds / 3600.0
        n_steps = max(1, int(horizon_minutes / step_minutes))

        series = []
        for _ in range(n_steps):
            sim_dt = datetime.fromtimestamp(t, tz=timezone.utc)
            outdoor_temp = weather.outdoor_temp_c(t)
            outdoor_hum = weather.outdoor_humidity_pct(t)
            carbon = weather.grid_carbon_intensity_g_per_kwh(t)
            energy_kwh = _advance_zone(
                state, zone, outdoor_temp, outdoor_hum, dt_hours, sim_dt,
                force_occupancy=True,
            )
            series.append({
                "setpoint": state.setpoint_c,
                "energy": energy_kwh / dt_hours if dt_hours else 0.0,  # normalize to kW-ish rate
                "pmv": pmv_estimate(state.temp_c, state.humidity_pct),
                "carbon": carbon / 100.0,  # scale down to match frontend's small-number chart series
            })
            t += dt_seconds
        return series
