"""Tier 1 / Tier 2 dispatch (Step 6).

Tier 1 (ms): the zone is ALREADY in a hard-limit violation (or faulted) —
skip the LLM entirely, RuleBasedController + SafetyValidator act alone.
This is decided BEFORE any action is proposed, purely from current sensor
state vs. safety_limits.

Tier 2 (seconds): normal state -> the Step 5 LangGraph multi-agent flow.
If every agent proposal ends up SafetyValidator-rejected, SupervisorAgent's
own fallback already resolves to RuleBasedController (see app/agents/
supervisor.py) — so the executed action in that case is, correctly, also
LLM-free, even though the agents were consulted.
"""
import time
from dataclasses import dataclass, field
from typing import Literal

from app.agents.features import compute_zone_features
from app.agents.graph import build_decision_graph
from app.agents.schemas import AgentProposal
from app.agents.supervisor import ScoredCandidate, SupervisorAgent, proposal_to_action
from app.building.rc_thermal import RCThermalEngine
from app.building.schemas import SetpointCommand
from app.building.zone_defs import ZONES_BY_ID
from app.config import ROUTER_ENABLED
from app.domain import ProposedAction, ValidationResult
from app.orchestration import router
from app.safety.rule_based import RuleBasedController
from app.safety.validator import SafetyValidator

Tier = Literal["tier1", "tier2"]

_rule_based = RuleBasedController()
_graph_cache: dict[tuple[int, int], object] = {}


def _apply_if_approved(engine: RCThermalEngine, action: ProposedAction, validation: ValidationResult) -> None:
    """The one place a decision's chosen action actually reaches the physics
    engine. Found missing entirely (2026-07-25): decisions were computed,
    validated, and logged every tick, but never applied -- the engine kept
    running on whatever setpoint a manual command or the initial default
    left it at, completely disconnected from what was "decided". A blocked
    action must never reach the engine; that's the whole point of
    SafetyValidator running first."""
    if not validation.approved:
        return
    engine.write_setpoint(SetpointCommand(
        zone_id=action.zone_id,
        setpoint_c=action.setpoint_absolute_c,
        delta_c=action.setpoint_delta_c,
        ventilation_frac=action.ventilation_frac,
        hvac_mode=action.hvac_mode_hint,
    ))


def _cached_graph(engine: RCThermalEngine, supervisor: SupervisorAgent):
    key = (id(engine), id(supervisor))
    graph = _graph_cache.get(key)
    if graph is None:
        graph = build_decision_graph(engine, supervisor)
        _graph_cache[key] = graph
    return graph


RouteLabel = Literal["llm", "deterministic", "repeat_hold", ""]


@dataclass
class DecisionOutcome:
    zone_id: int
    tier: Tier
    status: str  # "Executed" | "Blocked"
    chosen_action: ProposedAction
    chosen_proposal: AgentProposal | None
    all_proposals: list[AgentProposal]
    validation: ValidationResult
    explanation: str
    score: float | None = None
    candidates: list[ScoredCandidate] = field(default_factory=list)
    elapsed_ms: float = 0.0
    # Additive Step-13 routing metadata. Only ever meaningful for tier2
    # decisions — tier1 (rule-based, LLM skipped by classify_tier) and the
    # ai_enabled=False path leave these at their defaults.
    route: RouteLabel = ""
    route_reason: str = ""
    significance: float | None = None
    # Deterministic proposals for comparison in frontend visualization
    deterministic_proposals: list[AgentProposal] = field(default_factory=list)


def classify_tier(zone_state, limits) -> Tier:
    if zone_state.fault:
        return "tier1"
    if not (limits.temp_min_c <= zone_state.temp_c <= limits.temp_max_c):
        return "tier1"
    if zone_state.co2_ppm > limits.co2_max_ppm:
        return "tier1"
    return "tier2"


async def run_zone_decision(
    zone_id: int,
    engine: RCThermalEngine,
    safety: SafetyValidator,
    supervisor: SupervisorAgent,
    memory_hint: str = "",
    learned_comfort_offset: float = 0.0,
    ai_enabled: bool = True,
    session_factory=None,
    force_llm: bool = False,
    route_verdict: "router.RouteVerdict | None" = None,
) -> DecisionOutcome:
    """`session_factory`/`force_llm`/`route_verdict` are additive and all
    opt-in: the router (Step 13) only runs when a session_factory is
    supplied, so any existing direct caller that doesn't pass one keeps
    today's "always call the LLM for tier2" behavior byte-for-byte.
    `route_verdict`, when given, is a verdict already computed by
    app.orchestration.loop's batch ranking pass for this exact zone/tick —
    skips redoing that work here. `force_llm` (used by Tier 3 forecast
    escalation) always skips the router entirely."""
    t0 = time.perf_counter()
    zone = ZONES_BY_ID[zone_id]
    zone_state = engine.read_zone_state(zone_id)
    limits = safety._limits_for(zone.type)
    tier = classify_tier(zone_state, limits)

    if tier == "tier1" or not ai_enabled:
        # limits only passed for a genuine Tier-1 violation, so
        # RuleBasedController actively corrects toward the safety band —
        # the ai_enabled=False path (zone may currently be perfectly fine,
        # just operator-disabled) stays a pure hold.
        action = _rule_based.propose(zone, zone_state, limits if tier == "tier1" else None)
        validation = safety.validate(action, zone, zone_state)
        _apply_if_approved(engine, action, validation)
        if tier == "tier1":
            explanation = (
                f"Tier-1 hard-limit response: {action.description} "
                f"(zone already outside safety bounds — LLM skipped)."
            )
        else:
            explanation = (
                f"AI mode disabled for this zone (operator setting, or no dedicated Groq API "
                f"key configured for it — see GROQ_API_KEY_BY_ZONE): {action.description} "
                f"(rule-based control only — LLM never consulted)."
            )
        return DecisionOutcome(
            zone_id=zone_id,
            tier="tier1",
            status="Executed" if validation.approved else "Blocked",
            chosen_action=action,
            chosen_proposal=None,
            all_proposals=[],
            validation=validation,
            explanation=explanation,
            candidates=[],
            elapsed_ms=(time.perf_counter() - t0) * 1000,
        )

    verdict: "router.RouteVerdict | None" = None
    if not force_llm and ROUTER_ENABLED and session_factory is not None:
        if route_verdict is not None:
            verdict = route_verdict
        else:
            features = compute_zone_features(engine, zone_id, memory_hint, learned_comfort_offset)
            verdict = await router.evaluate(
                zone, engine, supervisor, session_factory, features, zone_state, engine.sim_time_s,
            )

    if verdict is not None and not verdict.use_llm:
        action = proposal_to_action(verdict.best_proposal, zone_state, limits)
        validation = safety.validate(action, zone, zone_state)
        _apply_if_approved(engine, action, validation)
        return DecisionOutcome(
            zone_id=zone_id,
            tier="tier2",
            status="Executed" if validation.approved else "Blocked",
            chosen_action=action,
            chosen_proposal=verdict.best_proposal,
            all_proposals=verdict.proposals,
            validation=validation,
            explanation=f"{verdict.reason} — executing deterministic best action: {action.description}.",
            candidates=[],
            elapsed_ms=(time.perf_counter() - t0) * 1000,
            route=verdict.route,
            route_reason=verdict.reason,
            significance=verdict.significance,
            deterministic_proposals=verdict.proposals,
        )

    graph = _cached_graph(engine, supervisor)
    result_state = await graph.ainvoke({
        "zone_id": zone_id,
        "memory_hint": memory_hint,
        "learned_comfort_offset": learned_comfort_offset,
    })
    decision = result_state["decision"]
    _apply_if_approved(engine, decision.chosen_action, decision.validation)
    if session_factory is not None:
        router.mark_llm_decision(zone_id)
    if verdict is not None:
        route_reason = verdict.reason
    elif force_llm:
        route_reason = "forced (e.g. Tier 3 forecast escalation) — router intentionally bypassed"
    else:
        route_reason = "router inactive (no session_factory supplied) — always-LLM path"
    return DecisionOutcome(
        zone_id=zone_id,
        tier="tier2",
        status=decision.status,
        chosen_action=decision.chosen_action,
        chosen_proposal=decision.chosen_proposal,
        all_proposals=decision.all_proposals,
        validation=decision.validation,
        explanation=result_state["explanation"],
        score=decision.score,
        candidates=decision.candidates,
        elapsed_ms=(time.perf_counter() - t0) * 1000,
        route="llm",
        route_reason=route_reason,
        significance=(verdict.significance if verdict is not None else None),
    )
