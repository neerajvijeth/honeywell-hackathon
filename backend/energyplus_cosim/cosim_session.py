"""Real-time EnergyPlus co-simulation session (runs INSIDE the EnergyPlus
container — requires the pyenergyplus API on sys.path).

This is the heart of the closed loop the hackathon requires: EnergyPlus runs
in a background thread and PAUSES inside an end-of-timestep callback, handing
control to AEGIS. AEGIS reads live sensors (zone temp/RH/CO2/occupancy/energy),
computes new setpoints, injects them via `set_setpoint`, then calls `advance`
to release EnergyPlus for exactly one more timestep — "forward injection into
the active EnergyPlus instance."

Robustness (the 30%-weighted criterion) is the priority here:
- every callback body is wrapped so a Python error can NEVER abort the native
  EnergyPlus run (an unhandled exception in a callback crashes E+);
- all cross-thread handoffs use bounded waits, never an unbounded block;
- setpoint writes and state reads are mutex-guarded against the E+ thread.
"""
import logging
import os
import threading
import time

logger = logging.getLogger("aegis.cosim")

# Sensor output variables requested per zone.
_ZONE_VARS = (
    "Zone Mean Air Temperature",
    "Zone Air Relative Humidity",
    "Zone Air System Sensible Cooling Energy",
    "Zone Air System Sensible Heating Energy",
    "Zone People Occupant Count",
    "Zone Air CO2 Concentration",  # only populated if ZoneAirContaminantBalance is on
)
OUTDOOR_CO2_PPM = 420.0
# EnergyPlus KindOfSim: 3 == RunPeriodWeather. Autosized models run
# DesignDay/sizing environments FIRST (needed so HVAC capacities autosize
# correctly); we only sense/actuate/pause during the real weather run.
KIND_RUN_PERIOD_WEATHER = 3


class CoSimSession:
    def __init__(self, idf_path: str, epw_path: str, ep_zones: list[str], zone_capacity: dict[str, int],
                 zone_area: dict[str, float], output_dir: str = "/tmp/aegis_cosim_run"):
        from pyenergyplus.api import EnergyPlusAPI  # container-only import
        self.api = EnergyPlusAPI()
        self.state = self.api.state_manager.new_state()
        self.idf_path = idf_path
        self.epw_path = epw_path
        self.zones = list(ep_zones)
        self.zone_capacity = zone_capacity
        self.zone_area = zone_area
        self.output_dir = output_dir

        self._resume = threading.Event()
        self._paused = threading.Event()
        self._advance_lock = threading.Lock()
        self._data_lock = threading.Lock()

        self._handles: dict[str, dict] = {}
        self._pending_sp: dict[str, tuple] = {}      # ep_zone -> (cool_c, heat_c)
        self._applied_sp: dict[str, tuple] = {}      # last actually-injected
        self._snapshot: dict[str, dict] = {}
        self._sim_time = None
        self._step_count = 0
        self._finished = False
        self._error: str | None = None
        self._thread: threading.Thread | None = None
        self._co2_available = None

    # ---------- callbacks (run on the EnergyPlus thread) ----------

    def _ensure_handles(self, s):
        if self._handles:
            return
        ex = self.api.exchange
        for z in self.zones:
            self._handles[z] = {
                "temp": ex.get_variable_handle(s, "Zone Mean Air Temperature", z),
                "rh": ex.get_variable_handle(s, "Zone Air Relative Humidity", z),
                "cool": ex.get_variable_handle(s, "Zone Air System Sensible Cooling Energy", z),
                "heat": ex.get_variable_handle(s, "Zone Air System Sensible Heating Energy", z),
                "occ": ex.get_variable_handle(s, "Zone People Occupant Count", z),
                "co2": ex.get_variable_handle(s, "Zone Air CO2 Concentration", z),
                "cool_sp_act": ex.get_actuator_handle(s, "Zone Temperature Control", "Cooling Setpoint", z),
                "heat_sp_act": ex.get_actuator_handle(s, "Zone Temperature Control", "Heating Setpoint", z),
            }
        self._co2_available = any(self._handles[z]["co2"] >= 0 for z in self.zones)
        logger.info("co-sim handles registered; co2_available=%s", self._co2_available)

    def _in_run_period(self, s) -> bool:
        try:
            return self.api.exchange.kind_of_sim(s) == KIND_RUN_PERIOD_WEATHER
        except Exception:
            return True  # if the API lacks kind_of_sim, don't gate

    def _predict_cb(self, s):
        try:
            ex = self.api.exchange
            if not ex.api_data_fully_ready(s) or ex.warmup_flag(s) or not self._in_run_period(s):
                return
            self._ensure_handles(s)
            with self._data_lock:
                pending = dict(self._pending_sp)
            for z, (cool, heat) in pending.items():
                hz = self._handles.get(z)
                if not hz:
                    continue
                if cool is not None and hz["cool_sp_act"] >= 0:
                    ex.set_actuator_value(s, hz["cool_sp_act"], float(cool))
                if heat is not None and hz["heat_sp_act"] >= 0:
                    ex.set_actuator_value(s, hz["heat_sp_act"], float(heat))
            with self._data_lock:
                self._applied_sp = pending
        except Exception as e:  # never let a callback error abort E+
            self._error = f"predict_cb: {e}"
            logger.exception("predict_cb error")

    def _report_cb(self, s):
        try:
            ex = self.api.exchange
            if not ex.api_data_fully_ready(s) or ex.warmup_flag(s) or not self._in_run_period(s):
                return
            self._ensure_handles(s)
            snap = {}
            for z in self.zones:
                hz = self._handles[z]
                temp = ex.get_variable_value(s, hz["temp"]) if hz["temp"] >= 0 else None
                rh = ex.get_variable_value(s, hz["rh"]) if hz["rh"] >= 0 else None
                cool_j = ex.get_variable_value(s, hz["cool"]) if hz["cool"] >= 0 else 0.0
                heat_j = ex.get_variable_value(s, hz["heat"]) if hz["heat"] >= 0 else 0.0
                occ = ex.get_variable_value(s, hz["occ"]) if hz["occ"] >= 0 else 0.0
                if hz["co2"] >= 0:
                    co2 = ex.get_variable_value(s, hz["co2"])
                else:
                    co2 = self._derive_co2(z, occ)
                applied = self._applied_sp.get(z, (None, None))
                snap[z] = {
                    "temp_c": temp,
                    "rh_pct": rh,
                    "co2_ppm": co2,
                    "occupancy": occ,
                    "cool_j": cool_j,
                    "heat_j": heat_j,
                    "elec_j": cool_j + heat_j,  # HVAC sensible energy proxy for this step
                    "cooling_setpoint_c": applied[0],
                    "heating_setpoint_c": applied[1],
                }
            y = ex.year(s); mo = ex.month(s); d = ex.day_of_month(s)
            hr = ex.hour(s); mn = ex.minutes(s)
            with self._data_lock:
                self._snapshot = snap
                self._sim_time = {"year": y, "month": mo, "day": d, "hour": hr, "minute": mn}
                self._step_count += 1
            # hand control to the client and block until advance() (bounded)
            self._paused.set()
            # long wait — client may take seconds between steps (LLM calls);
            # bounded so a dead client can't wedge the E+ thread forever.
            if not self._resume.wait(timeout=120):
                logger.warning("co-sim resume timeout — continuing to avoid deadlock")
            self._resume.clear()
        except Exception as e:
            self._error = f"report_cb: {e}"
            logger.exception("report_cb error")

    def _derive_co2(self, ep_zone: str, occ: float) -> float:
        # Fallback when the IDF has no ZoneAirContaminantBalance: a simple
        # steady-state mass-balance proxy from live occupancy, same shape as
        # the RC model's, so AEGIS's CO2 safety checks behave consistently.
        cap = max(self.zone_capacity.get(ep_zone, 1), 1)
        area = max(self.zone_area.get(ep_zone, 50.0), 10.0)
        gain_per_occ = 3000.0 / area
        return OUTDOOR_CO2_PPM + occ * gain_per_occ

    # ---------- run / lifecycle (EnergyPlus thread) ----------

    def _run(self):
        try:
            ex = self.api.exchange
            for z in self.zones:
                for v in _ZONE_VARS:
                    ex.request_variable(self.state, v, z)
            self.api.runtime.callback_begin_system_timestep_before_predictor(self.state, self._predict_cb)
            self.api.runtime.callback_end_zone_timestep_after_zone_reporting(self.state, self._report_cb)
            os.makedirs(self.output_dir, exist_ok=True)
            rc = self.api.runtime.run_energyplus(
                self.state, ["-w", self.epw_path, "-d", self.output_dir, self.idf_path]
            )
            logger.info("EnergyPlus run finished rc=%s steps=%d", rc, self._step_count)
        except Exception as e:
            self._error = f"run: {e}"
            logger.exception("co-sim run error")
        finally:
            self._finished = True
            self._paused.set()  # release any waiter

    def start(self, warmup_timeout: float = 180.0) -> dict:
        self._thread = threading.Thread(target=self._run, name="energyplus-cosim", daemon=True)
        self._thread.start()
        # wait for the first post-warmup pause
        if not self._paused.wait(timeout=warmup_timeout):
            raise RuntimeError("EnergyPlus did not reach first timestep within warmup timeout")
        self._paused.clear()
        return self.get_state()

    # ---------- client-facing API (called from the server thread pool) ----------

    def get_state(self) -> dict:
        with self._data_lock:
            return {
                "sim_time": self._sim_time,
                "step_count": self._step_count,
                "finished": self._finished,
                "error": self._error,
                "co2_simulated": bool(self._co2_available),
                "zones": {z: dict(v) for z, v in self._snapshot.items()},
            }

    def set_setpoint(self, ep_zone: str, cooling_c: float | None = None, heating_c: float | None = None) -> dict:
        if ep_zone not in self.zones:
            return {"ok": False, "error": f"unknown zone {ep_zone}"}
        with self._data_lock:
            cur = self._pending_sp.get(ep_zone, (None, None))
            self._pending_sp[ep_zone] = (
                cooling_c if cooling_c is not None else cur[0],
                heating_c if heating_c is not None else cur[1],
            )
        return {"ok": True, "zone": ep_zone, "cooling_c": cooling_c, "heating_c": heating_c}

    def advance(self, steps: int = 1) -> dict:
        with self._advance_lock:
            for _ in range(max(1, steps)):
                if self._finished:
                    break
                self._paused.clear()
                self._resume.set()
                if not self._paused.wait(timeout=120):
                    self._error = self._error or "advance timeout"
                    break
                self._paused.clear()
            return self.get_state()

    def stop(self):
        # Let the E+ thread finish naturally by releasing it repeatedly until
        # the run completes; daemon thread will be reclaimed on process exit.
        self._resume.set()
