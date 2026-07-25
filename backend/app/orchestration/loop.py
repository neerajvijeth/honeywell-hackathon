"""Ties Tier 1/2 (app.orchestration.tiers) and Tier 3 (app.orchestration.
forecast) into one control loop with three independent cadences: physics
ticks (fast), per-zone decisions (seconds), and forecast polling
(background, its own schedule per spec — "independent of the live control
loop's timing").

Persistence (Step 8 decision log / Step 9 near-miss ledger) and live push
(WebSocket, Step 9/11) are NOT done here — this class only calls the
on_decision/on_alert hooks it's given, so those steps attach without this
file changing."""
import asyncio
import logging
import time
from typing import Awaitable, Callable

from app.agents.features import compute_zone_features
from app.building.rc_thermal import RCThermalEngine
from app.building.zone_defs import ZONES, ZONES_BY_ID
from app.config import (
    DECISION_TICK_SECONDS,
    LLM_BUDGET_TOKENS_PER_TICK,
    LLM_TOKENS_PER_DECISION_ESTIMATE,
    ROUTER_ENABLED,
    SCHEDULER_POLL_SECONDS,
    TIER3_FORECAST_POLL_SECONDS,
    ZONE_DISPATCH_STAGGER_SECONDS,
    ZONE_TICK_SECONDS,
)
from app.orchestration import llm_budget, router
from app.orchestration.forecast import ForecastAlert, check_tier3_forecast
from app.orchestration.tiers import DecisionOutcome, classify_tier, run_zone_decision
from app.safety.validator import SafetyValidator
from app.agents.supervisor import SupervisorAgent

logger = logging.getLogger("aegis.loop")

OnDecision = Callable[[DecisionOutcome], Awaitable[None] | None]
OnAlert = Callable[[ForecastAlert], Awaitable[None] | None]


async def _maybe_await(result):
    if asyncio.iscoroutine(result):
        await result


class ControlLoop:
    def __init__(
        self,
        engine: RCThermalEngine,
        safety: SafetyValidator,
        supervisor: SupervisorAgent,
        on_decision: OnDecision | None = None,
        on_alert: OnAlert | None = None,
        memory_hint_provider: Callable[[int], str] | None = None,
        learned_offset_provider: Callable[[int], float] | None = None,
        ai_mode_provider: Callable[[int], bool] | None = None,
        fault_service=None,
        session_factory=None,
    ):
        self.engine = engine
        self.safety = safety
        self.supervisor = supervisor
        self.on_decision = on_decision
        self.on_alert = on_alert
        self._memory_hint_provider = memory_hint_provider or (lambda zone_id: "")
        self._learned_offset_provider = learned_offset_provider or (lambda zone_id: 0.0)
        self._ai_mode_provider = ai_mode_provider or (lambda zone_id: True)
        self._fault_service = fault_service  # app.fault.service.FaultInjectionService
        # Step 13: the intelligent LLM router (app.orchestration.router) only
        # runs when this is supplied — omitting it (as every pre-existing
        # test/caller does) keeps today's "always call the LLM for tier2"
        # behavior byte-for-byte.
        self._session_factory = session_factory
        self._active_alert_ids: set[str] = set()
        self._running = False

    def tick_physics(self, dt_seconds: float = ZONE_TICK_SECONDS):
        return self.engine.step(dt_seconds)

    async def _dispatch_zone(self, zone_id: int, force_llm: bool = False, route_verdict=None) -> DecisionOutcome:
        outcome = await run_zone_decision(
            zone_id,
            self.engine,
            self.safety,
            self.supervisor,
            memory_hint=self._memory_hint_provider(zone_id),
            learned_comfort_offset=self._learned_offset_provider(zone_id),
            ai_enabled=self._ai_mode_provider(zone_id),
            session_factory=self._session_factory,
            force_llm=force_llm,
            route_verdict=route_verdict,
        )
        if outcome.tier == "tier2":
            logger.info(
                "zone=%d tier2 route=%s significance=%s reason=%s",
                zone_id, outcome.route,
                f"{outcome.significance:.3f}" if outcome.significance is not None else "n/a",
                outcome.route_reason,
            )
        if self.on_decision:
            await _maybe_await(self.on_decision(outcome))
        return outcome

    async def tick_decisions(self) -> list[DecisionOutcome]:
        if self._session_factory is not None and ROUTER_ENABLED:
            outcomes = await self._tick_decisions_routed()
        else:
            outcomes = await self._tick_decisions_unrouted()
        if self._fault_service:
            await self._fault_service.sweep_expirations()
            await self._fault_service.flush_pending_notifications()
        return outcomes

    async def _tick_decisions_unrouted(self) -> list[DecisionOutcome]:
        """Zones are dispatched one at a time with a stagger delay between
        them (see ZONE_DISPATCH_STAGGER_SECONDS) rather than back-to-back —
        Groq's per-minute rate limit is a rolling window, so N zones' agent
        calls landing as one tight burst can exceed it even when the gap
        BETWEEN ticks is generous; spacing zones out within a tick keeps
        sustained load under the budget instead."""
        outcomes = []
        for i, zone in enumerate(ZONES):
            if i > 0 and ZONE_DISPATCH_STAGGER_SECONDS > 0:
                await asyncio.sleep(ZONE_DISPATCH_STAGGER_SECONDS)
            outcomes.append(await self._dispatch_zone(zone.id))
        return outcomes

    async def _tick_decisions_routed(self) -> list[DecisionOutcome]:
        """Two-pass: rank every zone's significance first (no LLM calls —
        classify_tier's own tier1/ai-disabled zones are skipped entirely,
        since they'll never reach the router anyway), allocate the tick's
        shared LLM budget across whatever's actually eligible, then dispatch
        everyone. The stagger delay (ZONE_DISPATCH_STAGGER_SECONDS) only
        applies BETWEEN zones that are actually about to call Groq — most
        zones on most ticks take the free deterministic path and need no
        delay at all, which is the whole point of ranking ahead of time."""
        sim_time_s = self.engine.sim_time_s
        ranks: dict[int, router.RankResult] = {}
        for zone in ZONES:
            zone_state = self.engine.read_zone_state(zone.id)
            limits = self.safety._limits_for(zone.type)
            ai_enabled = self._ai_mode_provider(zone.id)
            if classify_tier(zone_state, limits) == "tier1" or not ai_enabled:
                continue
            features = compute_zone_features(
                self.engine, zone.id,
                memory_hint=self._memory_hint_provider(zone.id),
                learned_comfort_offset=self._learned_offset_provider(zone.id),
            )
            ranks[zone.id] = await router.rank_zone(
                ZONES_BY_ID[zone.id], self.engine, self.supervisor, self._session_factory,
                features, zone_state, sim_time_s,
            )

        eligible = [r for r in ranks.values() if router.is_eligible(r)]
        rank_infos = [
            llm_budget.ZoneRankInfo(zone_id=r.zone_id, significance=r.significance, staleness_s=r.staleness_s, forced=r.forced)
            for r in eligible
        ]
        granted = llm_budget.allocate(rank_infos, LLM_BUDGET_TOKENS_PER_TICK, LLM_TOKENS_PER_DECISION_ESTIMATE)

        outcomes = []
        llm_dispatched_already = False
        for zone in ZONES:
            rank = ranks.get(zone.id)
            verdict = router.finalize(rank, granted_llm=(zone.id in granted)) if rank is not None else None
            if verdict is not None and verdict.use_llm:
                if llm_dispatched_already and ZONE_DISPATCH_STAGGER_SECONDS > 0:
                    await asyncio.sleep(ZONE_DISPATCH_STAGGER_SECONDS)
                llm_dispatched_already = True
            outcomes.append(await self._dispatch_zone(zone.id, route_verdict=verdict))
        return outcomes

    async def tick_forecast(self) -> ForecastAlert | None:
        alert = check_tier3_forecast(self.engine)
        if alert is None or alert.id in self._active_alert_ids:
            return None
        self._active_alert_ids.add(alert.id)
        if self.on_alert:
            await _maybe_await(self.on_alert(alert))
        # Proactively trigger Tier 2 for affected zones NOW, ahead of the
        # predicted event — independent of the normal decision cadence, and
        # always a real LLM call (force_llm) regardless of the router's
        # significance/budget verdict: a forecast escalation must never be
        # silently downgraded to the cheap path by budget pressure.
        for zone_id in alert.zone_ids:
            await self._dispatch_zone(zone_id, force_llm=True)
        return alert

    async def run_forever(self):
        """Confirmed dead code in production (LiveRunner.run() is the real
        scheduler, app/orchestration/live_runner.py) but fixed here too so
        the two don't diverge further. Poll/gate split matches
        LiveRunner.run()'s — see its docstring for why: sleeping
        ZONE_TICK_SECONDS (900s) as one unit meant tick_decisions could
        never fire faster than 900s regardless of DECISION_TICK_SECONDS,
        since the loop itself only woke up that often. Polling at
        SCHEDULER_POLL_SECONDS and gating each concern independently
        against its own last-run timestamp fixes that without changing
        tick_physics's cadence or sim/real-time ratio at all."""
        self._running = True
        last_physics = 0.0
        last_decision = 0.0
        last_forecast = 0.0
        while self._running:
            now = time.time()
            if now - last_physics >= ZONE_TICK_SECONDS:
                self.tick_physics()
                last_physics = now
            if now - last_decision >= DECISION_TICK_SECONDS:
                await self.tick_decisions()
                last_decision = now
            if now - last_forecast >= TIER3_FORECAST_POLL_SECONDS:
                await self.tick_forecast()
                last_forecast = now
            await asyncio.sleep(SCHEDULER_POLL_SECONDS)

    def stop(self):
        self._running = False
