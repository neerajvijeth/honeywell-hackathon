"""The actual live runner used by main.py's lifespan: wraps ControlLoop
with WebSocket broadcasts for zone state + full metrics, on their own
cadence. Kept OUTSIDE ControlLoop itself so Step 12's benchmark (which
needs the same tick methods but no WebSocket / no wall-clock sleeping) can
drive ControlLoop directly without dragging this in."""
import asyncio
import logging
import time

from app.config import (
    DECISION_TICK_SECONDS,
    SCHEDULER_POLL_SECONDS,
    TIER3_FORECAST_POLL_SECONDS,
    ZONE_TICK_SECONDS,
)
from app.db import session_factory
from app.orchestration.ai_mode import get_ai_modes
from app.orchestration.loop import ControlLoop
from app.orchestration.zone_payload import zone_payload

logger = logging.getLogger("aegis.live_runner")


class LiveRunner:
    def __init__(self, loop: ControlLoop, broadcast, metrics_provider):
        self.loop = loop
        self.broadcast = broadcast
        self.metrics_provider = metrics_provider  # zero-arg async callable -> dict
        self._running = False
        self._task: asyncio.Task | None = None

    async def _broadcast_zones(self) -> None:
        ai_modes = get_ai_modes(session_factory)
        zones = [
            zone_payload(self.loop.engine, z, ai_modes.get(z.id, True))
            for z in self.loop.engine.list_zones()
        ]
        await self.broadcast("zones", zones)

    async def run(self) -> None:
        """Poll/gate split (2026-07-25): this loop used to sleep
        ZONE_TICK_SECONDS (900s) as one unit and gate every concern off that
        same wake-up, so tick_decisions could never fire faster than 900s
        regardless of DECISION_TICK_SECONDS -- the loop itself only checked
        that often. Now it polls every SCHEDULER_POLL_SECONDS but gates each
        concern independently against its OWN last-run timestamp:
        tick_physics still only fires every ZONE_TICK_SECONDS (untouched
        cadence, untouched sim/real-time ratio -- this is the one thing that
        must not change), while tick_decisions can honor a shorter
        DECISION_TICK_SECONDS for a faster-cadence deployment. Zone
        broadcasts are gated to fire only when physics or a decision
        actually ran this iteration -- a naive unconditional broadcast at
        the new poll rate would multiply WebSocket traffic for no new
        information most of the time."""
        self._running = True
        last_physics = 0.0
        last_decision = 0.0
        last_forecast = 0.0
        last_metrics = 0.0
        while self._running:
            try:
                now = time.time()
                physics_ran = False
                if now - last_physics >= ZONE_TICK_SECONDS:
                    # tick_physics blocks on an MCP round-trip in EnergyPlus
                    # mode (one EnergyPlus timestep); offload it so the
                    # async server / WebSocket stay responsive. Instant
                    # no-op cost in RC mode.
                    await asyncio.to_thread(self.loop.tick_physics)
                    last_physics = now
                    physics_ran = True

                decisions_ran = False
                if now - last_decision >= DECISION_TICK_SECONDS:
                    await self.loop.tick_decisions()
                    last_decision = now
                    decisions_ran = True

                if physics_ran or decisions_ran:
                    await self._broadcast_zones()

                if now - last_forecast >= TIER3_FORECAST_POLL_SECONDS:
                    await self.loop.tick_forecast()
                    last_forecast = now
                if now - last_metrics >= DECISION_TICK_SECONDS:
                    await self.broadcast("metrics", await self.metrics_provider())
                    last_metrics = now
            except Exception:  # noqa: BLE001 — the live loop must never die from one bad tick
                logger.exception("live loop tick failed; continuing")
            await asyncio.sleep(SCHEDULER_POLL_SECONDS)

    def start(self) -> None:
        self._task = asyncio.create_task(self.run())

    def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
