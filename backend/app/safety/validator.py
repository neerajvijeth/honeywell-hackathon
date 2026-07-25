"""Deterministic, zero-LLM safety gate. Every check must complete well
under app.config.SAFETY_CHECK_BUDGET_MS (10ms). Reads ONLY the
safety_limits table — never policy_weights. This is the HARD RULE from
Step 3: no code path may let policy_weights affect what SafetyValidator
permits (see tests/test_safety_and_rules.py::test_100pct_energy_weight_...).
"""
import time
from collections import defaultdict, deque

from app.building.schemas import ZoneDynamicState
from app.building.zone_defs import THERMAL_PARAMS, OUTDOOR_CO2_PPM, ZoneStatic
from app.domain import ProposedAction, ValidationResult
from app.models import SafetyLimits


class SafetyValidator:
    def __init__(self, session_factory):
        """session_factory: zero-arg callable returning a context-manager
        Session, e.g. `lambda: Session(engine)`. Injected rather than
        importing app.db directly so tests can point this at an isolated
        in-memory DB."""
        self._session_factory = session_factory
        # HVAC on/off timestamps per zone, for the cycling-limit check.
        # In-memory only — this is real-time control-loop bookkeeping, not
        # an audit record (that's the decision log, Step 8).
        self._hvac_history: dict[int, deque] = defaultdict(lambda: deque(maxlen=128))

    def _limits_for(self, zone_type: str) -> SafetyLimits:
        with self._session_factory() as session:
            row = session.get(SafetyLimits, zone_type)
        if row is None:
            raise ValueError(f"no safety_limits configured for zone_type={zone_type!r}")
        return row

    @staticmethod
    def _resulting_setpoint(action: ProposedAction, current_setpoint: float) -> float:
        if action.setpoint_absolute_c is not None:
            return action.setpoint_absolute_c
        if action.setpoint_delta_c is not None:
            return current_setpoint + action.setpoint_delta_c
        return current_setpoint

    @staticmethod
    def _projected_co2_ppm(zone: ZoneStatic, zone_state: ZoneDynamicState, ventilation_frac: float) -> float:
        """Fast analytical steady-state estimate — NOT a physics simulation
        call. Same functional form as rc_thermal's co2_target so the
        validator's judgment stays consistent with the engine, but this
        must stand on its own: SafetyValidator cannot depend on whichever
        physics engine happens to be active (RC-thermal today, maybe a
        real EnergyPlusEngine later)."""
        occupant_count = zone_state.occupancy_pct / 100.0 * zone.capacity
        vent = max(0.05, ventilation_frac)
        gain_per_occ_ppm = 3000.0 / max(zone.area_m2, 10.0)
        return OUTDOOR_CO2_PPM + occupant_count * gain_per_occ_ppm / vent

    def _would_exceed_cycling(self, zone_id: int, limits: SafetyLimits, will_toggle: bool, now: float) -> bool:
        if not will_toggle:
            return False
        recent = [t for t in self._hvac_history[zone_id] if t >= now - 3600]
        return len(recent) >= limits.cycling_max_per_hour

    def validate(self, action: ProposedAction, zone: ZoneStatic, zone_state: ZoneDynamicState) -> ValidationResult:
        t0 = time.perf_counter()
        now = time.time()
        limits = self._limits_for(zone.type)  # `active` is a display-only status flag (see
        # app/routers/config.py) — safety bounds are always enforced, with no
        # way to switch them off through the API, matching the frontend's
        # own copy ("cannot be overridden ... regardless of priority mode").

        resulting_setpoint = self._resulting_setpoint(action, zone_state.setpoint_c)
        if not (limits.temp_min_c <= resulting_setpoint <= limits.temp_max_c):
            return self._reject(
                t0,
                f"setpoint {resulting_setpoint:.1f}°C outside [{limits.temp_min_c:g}, {limits.temp_max_c:g}]°C bound",
                f"temp {limits.temp_min_c:g}-{limits.temp_max_c:g}°C",
            )

        ventilation_frac = action.ventilation_frac if action.ventilation_frac is not None else zone_state.ventilation_frac
        projected_co2 = self._projected_co2_ppm(zone, zone_state, ventilation_frac)
        if projected_co2 > limits.co2_max_ppm:
            return self._reject(
                t0,
                f"projected CO2 {projected_co2:.0f} ppm would exceed {limits.co2_max_ppm:.0f} ppm limit",
                f"CO2 ppm <= {limits.co2_max_ppm:.0f}",
            )

        # A "cycle" is the physical unit turning ON from OFF (idle -> active).
        # Compared against the actual current status of the zone (as read
        # from the physics engine), not any state remembered here — this
        # class must stay a pure function of (action, current zone state)
        # plus its own trailing-hour cycle-count bookkeeping, nothing else.
        implied_status = action.hvac_mode_hint or zone_state.hvac_status
        will_toggle = implied_status in ("cooling", "heating") and implied_status != zone_state.hvac_status
        if self._would_exceed_cycling(zone.id, limits, will_toggle, now):
            return self._reject(
                t0,
                f"zone {zone.id} would exceed {limits.cycling_max_per_hour} HVAC cycles/hour",
                f"cycling <= {limits.cycling_max_per_hour}/hr",
            )

        if will_toggle:
            self._hvac_history[zone.id].append(now)

        return ValidationResult(
            approved=True,
            reason="PASS — within temp/CO2/cycling bounds.",
            elapsed_ms=(time.perf_counter() - t0) * 1000,
        )

    def _reject(self, t0: float, reason: str, rule: str) -> ValidationResult:
        return ValidationResult(
            approved=False,
            reason=f"FAIL — {reason}",
            rule_triggered=rule,
            elapsed_ms=(time.perf_counter() - t0) * 1000,
        )
