"""EnergyPlusEngine — drives the REAL EnergyPlus co-simulation through the
MCP protocol, exposing the exact same surface as RCThermalEngine so nothing
downstream (agents, safety, tiers, memory, decision log, dashboard) changes.
Selected by PHYSICS_MODE=energyplus.

Building state (temp/RH/CO2/occupancy/energy) is READ from EnergyPlus via the
co-sim MCP server; setpoint control actions are INJECTED back into the active
EnergyPlus instance via the same MCP server. Grid carbon intensity is not an
EnergyPlus quantity, so it still comes from AEGIS's carbon model
(app.building.weather), and the counterfactual lookahead (simulate_forward,
used only for the "what-if-we-held" comparison) uses a fast RC projection
seeded from the live EnergyPlus reading — the ACTUAL executed trajectory is
always real EnergyPlus.
"""
import logging
from datetime import datetime, timezone

from app.building import weather
from app.building.mcp_cosim_client import McpCosimClient
from app.building.rc_thermal import RCThermalEngine, pmv_estimate
from app.building.schemas import (
    EnergyMeterReading,
    SetpointCommand,
    SimulationStepResult,
    ZoneDynamicState,
)
from app.building.zone_defs import ZONES, ZONES_BY_ID, ZoneStatic
from energyplus_cosim.zone_map import BY_AEGIS_ID

logger = logging.getLogger("aegis.ep_engine")

DEFAULT_COOLING_SETPOINT_C = 24.0
DEFAULT_HEATING_SETPOINT_C = 21.0
EP_TIMESTEP_SECONDS = 15 * 60  # model prepped at 4 timesteps/hour
ENERGY_ACTIVE_J = 1.0  # >this per step counts as actively conditioning
HISTORY_LEN = 24


class EnergyPlusEngine:
    mode = "energyplus"

    def __init__(self, cosim_url: str):
        self.client = McpCosimClient(cosim_url)
        self.client.start()
        started = self.client.call("start_session")
        if started is None or started.get("error"):
            raise RuntimeError(f"co-sim start_session failed: {started}")
        self.co2_simulated = bool(started.get("co2_simulated"))

        self._ep_by_aegis = {b.aegis_id: b.ep_zone for b in BY_AEGIS_ID.values()}
        self._aegis_by_ep = {v: k for k, v in self._ep_by_aegis.items()}

        self._commanded_cool = {z.id: DEFAULT_COOLING_SETPOINT_C for z in ZONES}
        self._commanded_heat = {z.id: DEFAULT_HEATING_SETPOINT_C for z in ZONES}
        self._faults: set[int] = set()
        self._history: dict[int, list[dict]] = {z.id: [] for z in ZONES}
        self._cumulative_kwh: dict[int, float] = {z.id: 0.0 for z in ZONES}
        self._interval_kwh: dict[int, float] = {z.id: 0.0 for z in ZONES}

        # internal RC engine used ONLY as the counterfactual-lookahead
        # projector (seeded from live EP readings before each call)
        self._rc_projector = RCThermalEngine()

        self._latest = started
        self.sim_time_s = self._epoch_from_sim_time(started.get("sim_time"))

    # ---------- sim time ----------

    def _epoch_from_sim_time(self, st: dict | None) -> float:
        if not st:
            return datetime.now(tz=timezone.utc).timestamp()
        try:
            minute = min(int(st["minute"]), 59)
            dt = datetime(int(st["year"]), int(st["month"]), int(st["day"]),
                          int(st["hour"]) % 24, minute, tzinfo=timezone.utc)
            return dt.timestamp()
        except Exception:
            return datetime.now(tz=timezone.utc).timestamp()

    # ---------- read side ----------

    def list_zones(self) -> list[ZoneStatic]:
        return ZONES

    def _zone_state(self, zone: ZoneStatic) -> ZoneDynamicState:
        ep = self._ep_by_aegis[zone.id]
        z = (self._latest.get("zones") or {}).get(ep, {})
        temp = z.get("temp_c")
        rh = z.get("rh_pct")
        co2 = z.get("co2_ppm")
        occ_count = z.get("occupancy") or 0.0
        cool_j = z.get("cool_j") or 0.0
        heat_j = z.get("heat_j") or 0.0

        occ_pct = 0.0 if zone.capacity <= 0 else max(0.0, min(100.0, occ_count / zone.capacity * 100.0))
        faulted = zone.id in self._faults
        if faulted:
            hvac = "fault"
        elif cool_j > ENERGY_ACTIVE_J:
            hvac = "cooling"
        elif heat_j > ENERGY_ACTIVE_J:
            hvac = "heating"
        else:
            hvac = "idle"

        return ZoneDynamicState(
            zone_id=zone.id,
            temp_c=temp if temp is not None else 22.0,
            humidity_pct=rh if rh is not None else 50.0,
            occupancy_pct=round(occ_pct),
            co2_ppm=co2 if co2 is not None else 500.0,
            setpoint_c=self._commanded_cool[zone.id],
            hvac_status=hvac,
            fault=faulted,
            ventilation_frac=1.0,
            history=list(self._history[zone.id]),
            interval_energy_kwh=self._interval_kwh[zone.id],
            cumulative_energy_kwh=self._cumulative_kwh[zone.id],
        )

    def read_zone_state(self, zone_id: int) -> ZoneDynamicState:
        return self._zone_state(ZONES_BY_ID[zone_id])

    def read_all_zone_states(self) -> dict[int, ZoneDynamicState]:
        return {z.id: self._zone_state(z) for z in ZONES}

    def read_energy_meters(self) -> list[EnergyMeterReading]:
        out = []
        for z in ZONES:
            st = self._zone_state(z)
            out.append(EnergyMeterReading(
                zone_id=z.id, interval_kwh=st.interval_energy_kwh,
                cumulative_kwh=st.cumulative_energy_kwh, hvac_status=st.hvac_status,
            ))
        return out

    # ---------- write side ----------

    def write_setpoint(self, cmd: SetpointCommand) -> None:
        zid = cmd.zone_id
        if cmd.setpoint_c is not None:
            delta = cmd.setpoint_c - self._commanded_cool[zid]
            self._commanded_cool[zid] = cmd.setpoint_c
        elif cmd.delta_c is not None:
            delta = cmd.delta_c
            self._commanded_cool[zid] = self._commanded_cool[zid] + cmd.delta_c
        else:
            delta = 0.0
        # Shift the heating setpoint by the same amount so a corrective move
        # can actually warm a too-cold zone, not just cool a too-hot one --
        # previously only cooling_c was ever sent to the co-sim below, so
        # heating_c stayed frozen at its IDF default forever regardless of
        # any decision AEGIS made (found 2026-07-25: zones drifted below
        # their safety floor with no possible corrective action, because
        # this was the only lever and it was never pulled).
        self._commanded_heat[zid] = self._commanded_heat[zid] + delta
        # inject into the active EnergyPlus instance via MCP
        ep = self._ep_by_aegis[zid]
        self.client.call("set_setpoint", {
            "ep_zone": ep,
            "cooling_c": self._commanded_cool[zid],
            "heating_c": self._commanded_heat[zid],
        })

    def inject_fault(self, zone_id: int) -> None:
        self._faults.add(zone_id)

    def clear_fault(self, zone_id: int) -> None:
        self._faults.discard(zone_id)

    # ---------- simulation ----------

    def step(self, dt_seconds: float) -> SimulationStepResult:
        steps = max(1, round(dt_seconds / EP_TIMESTEP_SECONDS))
        state = self.client.call("advance", {"steps": steps})
        if state and not state.get("error"):
            self._latest = state
            self.sim_time_s = self._epoch_from_sim_time(state.get("sim_time"))

        zones = {}
        for z in ZONES:
            ep = self._ep_by_aegis[z.id]
            zd = (self._latest.get("zones") or {}).get(ep, {})
            interval_kwh = ((zd.get("cool_j") or 0.0) + (zd.get("heat_j") or 0.0)) / 3.6e6
            self._interval_kwh[z.id] = interval_kwh
            self._cumulative_kwh[z.id] += interval_kwh
            st = self._zone_state(z)
            self._history[z.id] = [
                *self._history[z.id][-(HISTORY_LEN - 1):],
                {"t": self.sim_time_s * 1000, "temp": st.temp_c, "energy": interval_kwh},
            ]
            zones[z.id] = self._zone_state(z)

        return SimulationStepResult(
            sim_time_s=self.sim_time_s,
            zones=zones,
            outdoor_temp_c=weather.outdoor_temp_c(self.sim_time_s),
            outdoor_humidity_pct=weather.outdoor_humidity_pct(self.sim_time_s),
            grid_carbon_g_per_kwh=weather.grid_carbon_intensity_g_per_kwh(self.sim_time_s),
        )

    def simulate_forward(self, zone_id: int, horizon_minutes: float,
                         setpoint_override: float | None = None,
                         ventilation_override: float | None = None,
                         step_minutes: float = 3.0) -> list[dict]:
        # Seed the RC projector's matching zone with the live EnergyPlus
        # reading, then delegate to the tested RC lookahead. This is the
        # "what if we held vs. acted" counterfactual only; the executed
        # trajectory is always real EnergyPlus.
        live = self.read_zone_state(zone_id)
        proj_state = self._rc_projector.zones[zone_id]
        proj_state.temp_c = live.temp_c
        proj_state.humidity_pct = live.humidity_pct
        proj_state.occupancy_pct = live.occupancy_pct
        proj_state.co2_ppm = live.co2_ppm
        proj_state.setpoint_c = live.setpoint_c
        proj_state.ventilation_frac = live.ventilation_frac
        self._rc_projector.sim_time_s = self.sim_time_s
        return self._rc_projector.simulate_forward(
            zone_id, horizon_minutes, setpoint_override=setpoint_override,
            ventilation_override=ventilation_override, step_minutes=step_minutes,
        )
