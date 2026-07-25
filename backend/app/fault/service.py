"""Wires SensorFaultSimulator + AnomalyDetector into the live system.

FaultInjectionService.engine_view() returns a SensingEngine — a
transparent proxy that every existing consumer (features.py, tiers.py,
memory, decision_log — all of which only ever call methods/attributes on
"engine") can use exactly like a raw RCThermalEngine. Only read_zone_state
is intercepted; step/simulate_forward/list_zones/etc. pass straight
through untouched, so TRUE physics is never affected by a sensor-layer
fault — only what the control loop perceives is.
"""
import copy
import logging

from app.building.zone_defs import ZONES_BY_ID
from app.fault.anomaly_detector import AnomalyDetector
from app.fault.sensor_fault import SensorFaultSimulator

logger = logging.getLogger("aegis.fault")


def _reading_dict(state) -> dict:
    return {"temp_c": state.temp_c, "humidity_pct": state.humidity_pct, "co2_ppm": state.co2_ppm}


class FaultInjectionService:
    def __init__(self, broadcast=None):
        """broadcast: optional async callable(msg_type: str, payload: dict)
        — app.ws.manager.broadcast in production, a recording stub in tests."""
        self.simulator = SensorFaultSimulator()
        self.detector = AnomalyDetector()
        self._broadcast = broadcast
        self._notified_faults: set[int] = set()  # avoid re-pushing the same detection every tick

    def engine_view(self, real_engine) -> "SensingEngine":
        return SensingEngine(real_engine, self)

    async def inject(self, zone_id: int, real_engine, pattern: str = "stuck") -> None:
        true_state = real_engine.read_zone_state(zone_id)
        self.simulator.inject(zone_id, true_state, pattern=pattern)
        self._notified_faults.discard(zone_id)
        zone = ZONES_BY_ID[zone_id]
        await self._push_feed(
            source="Safety Validator",
            message=f"SENSOR FAULT Zone {zone_id} ({zone.name}) — {pattern} value pattern injected, engaging fallback control profile",
            rejected=True,
            zone_id=zone_id,
        )

    async def sweep_expirations(self) -> None:
        for zone_id in self.simulator.sweep_expired():
            self._notified_faults.discard(zone_id)
            zone = ZONES_BY_ID[zone_id]
            await self._push_feed(
                source="Supervisor",
                message=f"Zone {zone_id} ({zone.name}) sensor recovered — resuming normal control",
                rejected=False,
                zone_id=zone_id,
            )

    def effective_state(self, zone_id: int, real_engine):
        true_state = real_engine.read_zone_state(zone_id)
        if not self.simulator.is_active(zone_id):
            self.detector.check(zone_id, _reading_dict(true_state), {})
            return true_state

        reading = self.simulator.corrupted_reading(zone_id)
        siblings = self._sibling_readings(zone_id, real_engine)
        result = self.detector.check(zone_id, reading, siblings)

        if result.detected and zone_id not in self._notified_faults:
            self._notified_faults.add(zone_id)
            self._schedule_detection_push(zone_id, result)

        corrected = copy.copy(true_state)
        corrected.temp_c = result.corrected_reading["temp_c"]
        corrected.humidity_pct = result.corrected_reading["humidity_pct"]
        corrected.co2_ppm = result.corrected_reading["co2_ppm"]
        # The frontend's Zone type has a single boolean `fault` (and an
        # hvac_status "fault" icon) covering both the Step-2 HVAC actuator
        # fault and this sensor-layer fault — it has no separate field for
        # each, so surface this one the same way so the UI actually shows it.
        corrected.fault = True
        corrected.hvac_status = "fault"
        return corrected

    def _sibling_readings(self, zone_id: int, real_engine) -> dict[int, dict]:
        zone = ZONES_BY_ID[zone_id]
        siblings = {}
        for other in real_engine.list_zones():
            if other.id == zone_id or other.type != zone.type:
                continue
            if self.simulator.is_active(other.id):
                continue
            siblings[other.id] = _reading_dict(real_engine.read_zone_state(other.id))
        return siblings

    def _schedule_detection_push(self, zone_id: int, result) -> None:
        # Best-effort: called from a sync context (effective_state is sync,
        # called by every non-async consumer too); actual push happens via
        # the async sweep/inject paths and via pending_notifications() for
        # callers that can await.
        self._pending = getattr(self, "_pending", [])
        self._pending.append((zone_id, result))

    async def flush_pending_notifications(self) -> None:
        pending = getattr(self, "_pending", [])
        self._pending = []
        for zone_id, result in pending:
            zone = ZONES_BY_ID[zone_id]
            await self._push_feed(
                source="Safety Validator",
                message=(
                    f"Anomaly detector confirmed {result.pattern}-value pattern in Zone {zone_id} "
                    f"({zone.name}) — falling back to {result.fallback_source.replace('_', ' ')}"
                ),
                rejected=True,
                zone_id=zone_id,
            )

    async def _push_feed(self, *, source: str, message: str, rejected: bool, zone_id: int) -> None:
        logger.info("[fault] %s: %s", source, message)
        if self._broadcast is None:
            return
        import time as _time
        await self._broadcast("feed", {
            "id": f"fault-{_time.time()}",
            "t": _time.time() * 1000,
            "source": source,
            "message": message,
            "rejected": rejected,
            "zoneId": zone_id,
        })


class SensingEngine:
    def __init__(self, real_engine, service: FaultInjectionService):
        self._engine = real_engine
        self._service = service

    def read_zone_state(self, zone_id: int):
        return self._service.effective_state(zone_id, self._engine)

    def __getattr__(self, name):
        return getattr(self._engine, name)


_service_instance: FaultInjectionService | None = None


def get_fault_service() -> FaultInjectionService:
    """Process-wide singleton, mirroring app.building.engine.get_engine()."""
    global _service_instance
    if _service_instance is None:
        from app.ws import manager
        _service_instance = FaultInjectionService(broadcast=manager.broadcast)
    return _service_instance
