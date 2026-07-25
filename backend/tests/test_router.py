"""Step 13 acceptance tests: the intelligent LLM-routing layer
(app.orchestration.router / app.orchestration.llm_budget) that decides
whether a Tier-2-eligible zone's decision actually needs a real LLM call."""
import app.orchestration.router as router_mod
import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine

from app.agents.features import compute_zone_features
from app.agents.schemas import AgentProposal
from app.agents.supervisor import SupervisorAgent
from app.building.rc_thermal import RCThermalEngine
from app.building.zone_defs import ZONES_BY_ID
from app.config import ROUTER_SIGNIFICANCE_THRESHOLD, ROUTER_STALENESS_CEILING_S
from app.db import init_db
from app.orchestration import llm_budget
from app.orchestration import loop as loop_mod
from app.orchestration.loop import ControlLoop
from app.orchestration.tiers import run_zone_decision
from app.safety.validator import SafetyValidator

test_engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
init_db(test_engine)


def _session_factory():
    return Session(test_engine)


def _fresh_stack():
    engine = RCThermalEngine()
    safety = SafetyValidator(_session_factory)
    supervisor = SupervisorAgent(safety, _session_factory)
    return engine, safety, supervisor


@pytest.fixture(autouse=True)
def _clear_staleness_tracker():
    """router._last_llm_decision_wall_time is process-lifetime, module-level
    state — reset it between tests so one test's bookkeeping can't leak
    into another's staleness/forced computation."""
    router_mod._last_llm_decision_wall_time.clear()
    yield
    router_mod._last_llm_decision_wall_time.clear()


def _hold_propose(agent_name):
    async def _propose(engine, features):
        return AgentProposal(
            agent=agent_name, zone_id=features.zone_id, proposed_action="hold", magnitude=0.0,
            reasoning="test: always hold", estimated_energy_delta_kwh=0.0,
            estimated_comfort_delta=0.0, estimated_carbon_delta=0.0, confidence=0.9,
        )
    return _propose


def _setback_propose(agent_name):
    async def _propose(engine, features):
        return AgentProposal(
            agent=agent_name, zone_id=features.zone_id, proposed_action="setback_cooling", magnitude=2.0,
            reasoning="test: aggressive setback", estimated_energy_delta_kwh=-0.2,
            estimated_comfort_delta=0.05, estimated_carbon_delta=-0.05, confidence=0.9,
        )
    return _propose


def _patch_all_deterministic_agents(monkeypatch, propose_factory):
    monkeypatch.setattr(router_mod._det_energy, "propose", propose_factory("EnergyAgent"))
    monkeypatch.setattr(router_mod._det_comfort, "propose", propose_factory("ComfortAgent"))
    monkeypatch.setattr(router_mod._det_carbon, "propose", propose_factory("CarbonAgent"))


# ---------------- router.rank_zone: significance + staleness (unit-level) ----------------


@pytest.mark.asyncio
async def test_insignificant_zone_is_not_eligible(monkeypatch):
    """Steady-state scenario: the zone HAS a prior real decision (so it's
    not a cold-start case) and simply hasn't moved enough since to justify
    another one."""
    _patch_all_deterministic_agents(monkeypatch, _hold_propose)
    engine, safety, supervisor = _fresh_stack()
    zone = ZONES_BY_ID[1]
    zone_state = engine.read_zone_state(1)
    features = compute_zone_features(engine, 1)
    router_mod.mark_llm_decision(1)

    rank = await router_mod.rank_zone(zone, engine, supervisor, _session_factory, features, zone_state, engine.sim_time_s)

    assert rank.significance < ROUTER_SIGNIFICANCE_THRESHOLD
    assert rank.forced is False
    assert rank.never_observed is False
    assert router_mod.is_eligible(rank) is False
    verdict = router_mod.finalize(rank, granted_llm=False)
    assert verdict.route == "repeat_hold"
    assert verdict.use_llm is False


@pytest.mark.asyncio
async def test_never_observed_zone_is_eligible_but_not_forced(monkeypatch):
    """Cold-start scenario: a zone with no prior real decision at all is
    still eligible to compete for the tick's LLM budget (so it isn't
    permanently stuck on the deterministic path), but does NOT unconditionally
    bypass the budget the way a genuinely stale, previously-observed zone
    does — otherwise every zone would force its way through on the very
    first tick after server startup regardless of budget."""
    _patch_all_deterministic_agents(monkeypatch, _hold_propose)
    engine, safety, supervisor = _fresh_stack()
    zone = ZONES_BY_ID[1]
    zone_state = engine.read_zone_state(1)
    features = compute_zone_features(engine, 1)

    rank = await router_mod.rank_zone(zone, engine, supervisor, _session_factory, features, zone_state, engine.sim_time_s)

    assert rank.never_observed is True
    assert rank.forced is False
    assert router_mod.is_eligible(rank) is True


@pytest.mark.asyncio
async def test_significant_zone_is_eligible(monkeypatch):
    _patch_all_deterministic_agents(monkeypatch, _setback_propose)
    engine, safety, supervisor = _fresh_stack()
    zone = ZONES_BY_ID[1]
    zone_state = engine.read_zone_state(1)
    features = compute_zone_features(engine, 1)
    router_mod.mark_llm_decision(1)

    rank = await router_mod.rank_zone(zone, engine, supervisor, _session_factory, features, zone_state, engine.sim_time_s)

    assert rank.significance >= ROUTER_SIGNIFICANCE_THRESHOLD
    assert router_mod.is_eligible(rank) is True
    verdict = router_mod.finalize(rank, granted_llm=True)
    assert verdict.route == "llm"
    assert verdict.use_llm is True


@pytest.mark.asyncio
async def test_staleness_ceiling_forces_llm_even_when_insignificant(monkeypatch):
    """Staleness is measured in real wall-clock time (app.orchestration.
    router uses time.time(), not engine.sim_time_s) — see the module
    docstring on _last_llm_decision_wall_time for why: the live EnergyPlus
    engine's sim clock jumps in large fixed steps unrelated to real time, so
    a sim-time-based ceiling would be hit almost immediately regardless of
    real elapsed time. Control time.time() directly here for determinism."""
    _patch_all_deterministic_agents(monkeypatch, _hold_propose)
    engine, safety, supervisor = _fresh_stack()
    zone = ZONES_BY_ID[1]
    zone_state = engine.read_zone_state(1)
    features = compute_zone_features(engine, 1)

    t0 = 1_000_000.0
    monkeypatch.setattr(router_mod.time, "time", lambda: t0)
    router_mod.mark_llm_decision(1)

    # Well within the staleness ceiling: still not forced.
    monkeypatch.setattr(router_mod.time, "time", lambda: t0 + ROUTER_STALENESS_CEILING_S - 100)
    rank_fresh = await router_mod.rank_zone(
        zone, engine, supervisor, _session_factory, features, zone_state, engine.sim_time_s,
    )
    assert rank_fresh.forced is False
    assert router_mod.is_eligible(rank_fresh) is False

    # Past the staleness ceiling: forced regardless of significance.
    monkeypatch.setattr(router_mod.time, "time", lambda: t0 + ROUTER_STALENESS_CEILING_S + 100)
    rank_stale = await router_mod.rank_zone(
        zone, engine, supervisor, _session_factory, features, zone_state, engine.sim_time_s,
    )
    assert rank_stale.forced is True
    assert router_mod.is_eligible(rank_stale) is True
    verdict = router_mod.finalize(rank_stale, granted_llm=True)
    assert verdict.route == "llm"


# ---------------- llm_budget.allocate (pure) ----------------


def test_allocate_grants_forced_zones_first_then_ranks_by_significance():
    ranked = [
        llm_budget.ZoneRankInfo(zone_id=1, significance=0.9, staleness_s=0, forced=False),
        llm_budget.ZoneRankInfo(zone_id=2, significance=0.8, staleness_s=0, forced=False),
        llm_budget.ZoneRankInfo(zone_id=3, significance=0.1, staleness_s=9999, forced=True),
        llm_budget.ZoneRankInfo(zone_id=4, significance=0.05, staleness_s=0, forced=False),
    ]
    granted = llm_budget.allocate(ranked, budget_tokens=2 * 2800.0, tokens_per_decision=2800.0)
    # Forced zone 3 always granted; remaining 1 slot goes to the highest
    # significance among the non-forced candidates (zone 1).
    assert granted == {3, 1}


def test_allocate_starvation_tiebreak_prefers_staler_zone():
    ranked = [
        llm_budget.ZoneRankInfo(zone_id=1, significance=0.5, staleness_s=10, forced=False),
        llm_budget.ZoneRankInfo(zone_id=2, significance=0.5, staleness_s=500, forced=False),
    ]
    granted = llm_budget.allocate(ranked, budget_tokens=2800.0, tokens_per_decision=2800.0)
    assert granted == {2}


# ---------------- run_zone_decision integration: router opt-in + tier1 unaffected ----------------


@pytest.mark.asyncio
async def test_router_inactive_without_session_factory_keeps_old_always_llm_behavior():
    engine, safety, supervisor = _fresh_stack()
    outcome = await run_zone_decision(1, engine, safety, supervisor)  # no session_factory passed
    assert outcome.tier == "tier2"
    assert outcome.route == "llm"
    assert len(outcome.all_proposals) == 3


@pytest.mark.asyncio
async def test_tier1_zone_never_consults_router(monkeypatch):
    def _boom(*args, **kwargs):
        raise AssertionError("router.evaluate must not be called for a tier1 zone")

    monkeypatch.setattr("app.orchestration.tiers.router.evaluate", _boom)
    engine, safety, supervisor = _fresh_stack()
    engine.inject_fault(1)
    outcome = await run_zone_decision(1, engine, safety, supervisor, session_factory=_session_factory)
    assert outcome.tier == "tier1"
    assert outcome.route == ""


@pytest.mark.asyncio
async def test_insignificant_zone_skips_llm_call_entirely(monkeypatch):
    """ROUTER_ENABLED defaults to False in app.config (per-zone dedicated
    Groq keys removed the need to protect a shared budget) — this test
    exercises the "router IS active" path directly by opting in locally,
    rather than relying on a global default that no longer holds."""
    monkeypatch.setattr("app.orchestration.tiers.ROUTER_ENABLED", True)
    _patch_all_deterministic_agents(monkeypatch, _hold_propose)

    def _boom(*args, **kwargs):
        raise AssertionError("the LangGraph LLM pipeline must not be invoked for an insignificant zone")

    monkeypatch.setattr("app.orchestration.tiers._cached_graph", _boom)

    engine, safety, supervisor = _fresh_stack()
    router_mod.mark_llm_decision(1)  # steady-state: not a cold-start zone
    outcome = await run_zone_decision(1, engine, safety, supervisor, session_factory=_session_factory)

    assert outcome.tier == "tier2"
    assert outcome.route == "repeat_hold"
    assert len(outcome.all_proposals) == 3


@pytest.mark.asyncio
async def test_forced_llm_bypasses_router_evaluation(monkeypatch):
    def _boom(*args, **kwargs):
        raise AssertionError("router.evaluate must not be called when force_llm=True")

    monkeypatch.setattr("app.orchestration.tiers.router.evaluate", _boom)
    engine, safety, supervisor = _fresh_stack()
    outcome = await run_zone_decision(1, engine, safety, supervisor, session_factory=_session_factory, force_llm=True)
    assert outcome.tier == "tier2"
    assert outcome.route == "llm"


# ---------------- ControlLoop: budget allocation + Tier 3 bypass ----------------


@pytest.mark.asyncio
async def test_tick_decisions_budget_exhaustion_routes_only_top_ranked_to_llm(monkeypatch):
    """With a single managed zone there's no cross-zone competition to
    demonstrate, but the same budget-gating logic still applies: a
    significant zone gets the LLM call when the tick's budget covers it,
    and is routed deterministically instead when the budget is fully
    drained."""
    # loop.py and tiers.py each imported their OWN copy of ROUTER_ENABLED at
    # module load time — loop.py's copy picks _tick_decisions_routed over
    # _tick_decisions_unrouted, but tiers.py's copy separately gates whether
    # run_zone_decision actually USES the route_verdict it's handed instead
    # of ignoring it and always taking the LLM path. Both need patching.
    monkeypatch.setattr("app.orchestration.loop.ROUTER_ENABLED", True)
    monkeypatch.setattr("app.orchestration.tiers.ROUTER_ENABLED", True)
    engine, safety, supervisor = _fresh_stack()

    def _fake_rank_zone(zone, engine_arg, supervisor_arg, session_factory_arg, features, zone_state, sim_time_s):
        best = AgentProposal(
            agent="EnergyAgent", zone_id=zone.id, proposed_action="setback_cooling", magnitude=1.0,
            reasoning="test", estimated_energy_delta_kwh=-0.1, estimated_comfort_delta=0.0,
            estimated_carbon_delta=0.0, confidence=0.9,
        )

        async def _inner():
            return router_mod.RankResult(
                zone_id=zone.id, significance=1.0, staleness_s=0.0, forced=False,
                never_observed=False, proposals=[best], best_proposal=best,
            )
        return _inner()

    monkeypatch.setattr(router_mod, "rank_zone", _fake_rank_zone)
    monkeypatch.setattr("app.orchestration.loop.ZONE_DISPATCH_STAGGER_SECONDS", 0.0)
    monkeypatch.setattr("app.orchestration.loop.LLM_TOKENS_PER_DECISION_ESTIMATE", 2800.0)

    # Budget covers exactly one decision -> the single zone gets a real LLM call.
    monkeypatch.setattr("app.orchestration.loop.LLM_BUDGET_TOKENS_PER_TICK", 2800.0)
    control_loop = ControlLoop(engine, safety, supervisor, session_factory=_session_factory)
    outcomes = await control_loop.tick_decisions()
    assert len(outcomes) == 1
    assert outcomes[0].route == "llm"

    # Budget fully drained -> routed deterministically instead.
    monkeypatch.setattr("app.orchestration.loop.LLM_BUDGET_TOKENS_PER_TICK", 0.0)
    outcomes = await control_loop.tick_decisions()
    assert len(outcomes) == 1
    assert outcomes[0].route == "deterministic"


@pytest.mark.asyncio
async def test_tick_forecast_bypasses_router_even_with_budget_fully_drained(monkeypatch):
    from app.orchestration import forecast as forecast_mod

    engine, safety, supervisor = _fresh_stack()
    monkeypatch.setattr("app.orchestration.loop.LLM_BUDGET_TOKENS_PER_TICK", 0.0)

    fake_alert = forecast_mod.ForecastAlert(
        id="test-router-alert", text="test", zone_ids=[1], trigger_reason="heatwave_forecast", lead_hours=3.0,
    )
    monkeypatch.setattr("app.orchestration.loop.check_tier3_forecast", lambda engine_arg: fake_alert)

    decided = {}
    control_loop = ControlLoop(
        engine, safety, supervisor, session_factory=_session_factory,
        on_decision=lambda o: decided.__setitem__(o.zone_id, o),
    )
    alert = await control_loop.tick_forecast()

    assert alert is fake_alert
    assert decided[1].route == "llm"
