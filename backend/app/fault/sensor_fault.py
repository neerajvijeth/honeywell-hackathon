"""Sensor-layer fault injection (Step 9) — distinct from the physics-layer
HVAC actuator fault already in RCThermalEngine.inject_fault (Step 2). This
corrupts what the rest of the system SEES for a zone (a missing or
stuck-value pattern); the physical zone keeps evolving normally
underneath, unaffected, until the fault is cleared."""
import time
from dataclasses import dataclass

FAULT_DURATION_S = 18.0  # matches the frontend's existing ~18s auto-clear


@dataclass
class ActiveFault:
    zone_id: int
    pattern: str  # "stuck" | "missing"
    injected_at: float
    frozen_temp_c: float | None = None
    frozen_humidity_pct: float | None = None
    frozen_co2_ppm: float | None = None


class SensorFaultSimulator:
    def __init__(self):
        self._active: dict[int, ActiveFault] = {}

    def inject(self, zone_id: int, true_state, pattern: str = "stuck") -> ActiveFault:
        fault = ActiveFault(
            zone_id=zone_id,
            pattern=pattern,
            injected_at=time.time(),
            frozen_temp_c=true_state.temp_c,
            frozen_humidity_pct=true_state.humidity_pct,
            frozen_co2_ppm=true_state.co2_ppm,
        )
        self._active[zone_id] = fault
        return fault

    def is_active(self, zone_id: int) -> bool:
        return zone_id in self._active

    def sweep_expired(self) -> list[int]:
        now = time.time()
        expired = [zid for zid, f in self._active.items() if now - f.injected_at >= FAULT_DURATION_S]
        for zid in expired:
            del self._active[zid]
        return expired

    def corrupted_reading(self, zone_id: int) -> dict | None:
        fault = self._active.get(zone_id)
        if fault is None:
            return None
        if fault.pattern == "missing":
            return {"temp_c": None, "humidity_pct": None, "co2_ppm": None}
        return {
            "temp_c": fault.frozen_temp_c,
            "humidity_pct": fault.frozen_humidity_pct,
            "co2_ppm": fault.frozen_co2_ppm,
        }
