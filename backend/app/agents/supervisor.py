"""SupervisorAgent: the decision itself is NOT an LLM call — a deterministic
weighted scoring function reading ONLY policy_weights (Tier 1). Safety
gating reads ONLY SafetyValidator (Tier 2, pass/fail). HARD RULE: this
module must never let policy_weights influence what SafetyValidator
permits, and must never let safety_limits leak into the scoring math beyond
the boolean pass/fail SafetyValidator already returned."""
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone

from app.agents.llm_client import LLMCallFailed, call_free_text, call_free_text_local
from app.agents.schemas import AgentProposal
from app.building.rc_thermal import pmv_estimate
from app.building.schemas import ZoneDynamicState
from app.building.zone_defs import ZoneStatic
from app.config import GROQ_API_KEY, GROQ_API_KEY_BY_ZONE, GROQ_MODEL_FAST, LLM_PROVIDER, OLLAMA_MODEL
from app.domain import ProposedAction, ValidationResult
from app.models import PolicyWeights, SafetyLimits
from app.safety.rule_based import RuleBasedController
from app.safety.validator import SafetyValidator

logger = logging.getLogger("aegis.supervisor")

BASE_ELECTRICITY_PRICE_PER_KWH = 8.0  # INR, matches the frontend's currency
PEAK_PRICE_MULTIPLIER = 1.6
PEAK_HOURS = (18, 22)  # 18:00-22:00 evening peak, matches weather.py's carbon evening peak

# Normalization scales for score_proposal — see its docstring for why these
# exist. Each is the empirically-observed TYPICAL magnitude of that delta
# over a single zone-decision's short counterfactual window (measured via
# Step 12's benchmark: app.orchestration.counterfactual simulates ~15
# simulated minutes, over which even an aggressive setback only moves
# energy by ~0.02-0.15 kWh and PMV by ~0.01-0.02 — an order of magnitude
# smaller than a naive guess based on the *band widths* themselves, e.g.
# the 0.5 PMV comfort band, would suggest. Calibrating against the comfort
# band directly was tried first and still left the Tier-1 sliders inert
# (Balanced/Comfort-First/Max Savings produced identical outcomes); these
# values were tuned against actual observed deltas until Comfort-First
# visibly changed which proposal wins.
ENERGY_NORM_KWH = 0.05
COMFORT_NORM_PMV = 0.015
CARBON_NORM_KG = 0.02
COST_NORM_INR = ENERGY_NORM_KWH * BASE_ELECTRICITY_PRICE_PER_KWH

# Comfort-band guard (see score_proposal). PMV within ±COMFORT_BAND_PMV of
# neutral is "comfortable"; COMFORT_BAND_PENALTY_K prices each normalized PMV
# unit spent *outside* that band, so the supervisor won't quietly trade
# occupant comfort for a marginal energy saving. Tuned against Step-12's
# multi-mode benchmark: high enough that Balanced/Comfort-First keep zones in
# band, low enough that Max Savings still realizes real energy savings.
COMFORT_BAND_PMV = 0.5
COMFORT_BAND_PENALTY_K = 2.5

_rule_based = RuleBasedController()


def electricity_price_per_kwh(sim_time_s: float) -> float:
    """Time-of-use pricing proxy — the only thing that gives the `cost`
    policy weight distinct meaning from raw `energy` (otherwise cost would
    just be a constant rescaling of the energy component)."""
    hour = datetime.fromtimestamp(sim_time_s, tz=timezone.utc).hour
    if PEAK_HOURS[0] <= hour < PEAK_HOURS[1]:
        return BASE_ELECTRICITY_PRICE_PER_KWH * PEAK_PRICE_MULTIPLIER
    return BASE_ELECTRICITY_PRICE_PER_KWH


def short_action_label(kind: str, magnitude: float) -> str:
    """Short label for the Decision Log's 'Decision' column — the full
    reasoning stays in AgentProposal.reasoning / the phrased explanation,
    never conflated with this."""
    labels = {
        "setback_cooling": f"Setback cooling +{magnitude:.1f}°C",
        "setback_heating": f"Setback heating -{magnitude:.1f}°C",
        "precool": f"Pre-cool -{magnitude:.1f}°C",
        "reduce_ventilation": f"Reduce ventilation {magnitude * 100:.0f}%",
        "increase_ventilation": f"Increase ventilation {magnitude * 100:.0f}%",
        "short_cycle_off": "Short-cycle equipment off",
        "hold": "Hold last setpoint",
    }
    return labels.get(kind, kind)


def proposal_to_action(
    proposal: AgentProposal,
    zone_state: ZoneDynamicState,
    limits: SafetyLimits | None = None,
) -> ProposedAction:
    """`limits`, when given, clamps the resulting setpoint to the safety
    band instead of letting an oversized magnitude overshoot it. Found
    2026-07-25: agents (and especially the deterministic stand-ins) propose
    a fixed magnitude with no notion of how much headroom is actually left
    before the boundary -- e.g. a +2.5C setback from a setpoint that only
    has 1.5C of headroom used to get flatly rejected by SafetyValidator
    every single tick, rather than the system just taking the largest safe
    move in that direction. The safety band itself is unchanged; this only
    stops proposals from asking for more than the band already allows.
    `limits=None` preserves the old unclamped behavior exactly (callers
    that don't have limits handy, e.g. the benchmark's internal delta
    estimation, are unaffected)."""
    kind = proposal.proposed_action
    mag = proposal.magnitude
    label = short_action_label(kind, mag)

    def _clamp(delta: float) -> float:
        if limits is None:
            return delta
        resulting = zone_state.setpoint_c + delta
        if resulting > limits.temp_max_c:
            return limits.temp_max_c - zone_state.setpoint_c
        if resulting < limits.temp_min_c:
            return limits.temp_min_c - zone_state.setpoint_c
        return delta

    if kind == "setback_cooling":
        return ProposedAction(zone_id=proposal.zone_id, source=proposal.agent, description=label, setpoint_delta_c=_clamp(+mag))
    if kind == "setback_heating":
        return ProposedAction(zone_id=proposal.zone_id, source=proposal.agent, description=label, setpoint_delta_c=_clamp(-mag))
    if kind == "precool":
        return ProposedAction(zone_id=proposal.zone_id, source=proposal.agent, description=label, setpoint_delta_c=_clamp(-mag), hvac_mode_hint="pre-cool")
    if kind == "reduce_ventilation":
        target = max(0.0, zone_state.ventilation_frac * (1.0 - mag))
        return ProposedAction(zone_id=proposal.zone_id, source=proposal.agent, description=label, ventilation_frac=target)
    if kind == "increase_ventilation":
        target = min(1.0, zone_state.ventilation_frac + mag)
        return ProposedAction(zone_id=proposal.zone_id, source=proposal.agent, description=label, ventilation_frac=target)
    if kind == "short_cycle_off":
        # Nudge toward idle in whichever direction the equipment is
        # currently running, for one control tick — not a persistent setback.
        if zone_state.hvac_status == "cooling":
            return ProposedAction(zone_id=proposal.zone_id, source=proposal.agent, description=label, setpoint_delta_c=_clamp(+1.0), hvac_mode_hint="idle")
        if zone_state.hvac_status == "heating":
            return ProposedAction(zone_id=proposal.zone_id, source=proposal.agent, description=label, setpoint_delta_c=_clamp(-1.0), hvac_mode_hint="idle")
        return ProposedAction(zone_id=proposal.zone_id, source=proposal.agent, description=label, setpoint_delta_c=0.0)
    # "hold" and anything unrecognized
    return ProposedAction(zone_id=proposal.zone_id, source=proposal.agent, description=label, setpoint_delta_c=0.0)


@dataclass
class ScoredCandidate:
    proposal: AgentProposal
    action: ProposedAction
    validation: ValidationResult
    score: float


@dataclass
class SupervisorDecision:
    zone_id: int
    status: str  # "Executed" | "Blocked"
    chosen_action: ProposedAction
    chosen_proposal: AgentProposal | None  # None when even the RuleBasedController fallback is all that's left
    all_proposals: list[AgentProposal]
    validation: ValidationResult
    score: float | None
    candidates: list[ScoredCandidate] = field(default_factory=list)


class SupervisorAgent:
    def __init__(self, safety_validator: SafetyValidator, session_factory):
        self._safety = safety_validator
        self._session_factory = session_factory  # reads ONLY policy_weights, ever

    def _read_policy_weights(self) -> PolicyWeights:
        with self._session_factory() as session:
            row = session.get(PolicyWeights, 1)
            session.expunge(row)
            return row

    def score_proposal(
        self,
        proposal: AgentProposal,
        weights: PolicyWeights,
        sim_time_s: float,
        current_abs_pmv: float = 0.0,
    ) -> float:
        """score = w_energy*energy_delta + w_comfort*comfort_delta +
        w_carbon*carbon_delta + w_cost*cost_delta, per spec — but each
        delta is expressed in normalized units first (divided by its
        *_NORM_* constant above) so the weight PERCENTAGES actually mean
        what they claim. Without this, energy deltas (kWh, typically 1-3)
        and comfort deltas (PMV, typically 0.05-0.3) differ by roughly an
        order of magnitude in raw units — a 55% comfort weight vs. 15%
        energy weight would still lose to energy on raw magnitude alone,
        making the Tier-1 sliders inert. Confirmed via Step 12's benchmark:
        Balanced/Comfort-First/Max Savings produced IDENTICAL outcomes
        before this normalization was added.

        `comfort_component` above is intentionally MARGINAL — the change in
        |PMV| this one action causes over a short window. That alone is
        myopic: a run of small energy-saving setbacks can walk a zone well
        past the ±0.5 comfort band one tick at a time, each step scoring
        fine on its own (this is exactly why the pre-fix benchmark saved
        energy but *raised* comfort violations). `current_abs_pmv` — the
        zone's |PMV| right now, passed by decide() — lets us add a
        comfort-BAND guard: price the projected distance the action leaves
        the zone *outside* the band, scaled by the comfort weight so
        Max-Savings still tolerates a brief excursion while Balanced and
        Comfort-First actively steer back in. Defaults to 0.0 so callers
        that score a proposal in isolation get the original band-free math."""
        cost_delta = proposal.estimated_energy_delta_kwh * electricity_price_per_kwh(sim_time_s)
        energy_component = -proposal.estimated_energy_delta_kwh / ENERGY_NORM_KWH
        comfort_component = -proposal.estimated_comfort_delta / COMFORT_NORM_PMV
        carbon_component = -proposal.estimated_carbon_delta / CARBON_NORM_KG
        cost_component = -cost_delta / COST_NORM_INR
        base_score = (
            weights.energy * energy_component
            + weights.comfort * comfort_component
            + weights.carbon * carbon_component
            + weights.cost * cost_component
        ) / 100.0

        # Comfort-band guard. estimated_comfort_delta is the signed change in
        # |PMV|, so current_abs_pmv + it approximates where |PMV| lands after
        # the action; only the part beyond the band is penalized (an action
        # that pulls a zone back toward neutral shrinks the overshoot and is
        # rewarded relative to holding).
        projected_abs_pmv = max(0.0, current_abs_pmv + proposal.estimated_comfort_delta)
        band_overshoot = max(0.0, projected_abs_pmv - COMFORT_BAND_PMV)
        band_penalty = (weights.comfort / 100.0) * (band_overshoot / COMFORT_NORM_PMV) * COMFORT_BAND_PENALTY_K
        return base_score - band_penalty

    def decide(
        self,
        zone: ZoneStatic,
        zone_state: ZoneDynamicState,
        proposals: list[AgentProposal],
        sim_time_s: float,
    ) -> SupervisorDecision:
        weights = self._read_policy_weights()  # Tier 1 — the ONLY read of policy_weights in this whole decision
        current_abs_pmv = abs(pmv_estimate(zone_state.temp_c, zone_state.humidity_pct))
        limits = self._safety._limits_for(zone.type)

        candidates: list[ScoredCandidate] = []
        for p in proposals:
            action = proposal_to_action(p, zone_state, limits)
            validation = self._safety.validate(action, zone, zone_state)  # Tier 2 — pass/fail ONLY, never feeds the score
            score = self.score_proposal(p, weights, sim_time_s, current_abs_pmv)
            candidates.append(ScoredCandidate(proposal=p, action=action, validation=validation, score=score))

        approved = [c for c in candidates if c.validation.approved]

        if not approved:
            # Every agent proposal was rejected -> Tier-1 safe fallback.
            # "If proposals conflict, pick one — never blend" applies here too:
            # this replaces ALL of them, it doesn't average them.
            fallback_action = _rule_based.propose(zone, zone_state)
            fallback_validation = self._safety.validate(fallback_action, zone, zone_state)
            return SupervisorDecision(
                zone_id=zone.id,
                status="Executed" if fallback_validation.approved else "Blocked",
                chosen_action=fallback_action,
                chosen_proposal=None,
                all_proposals=proposals,
                validation=fallback_validation,
                score=None,
                candidates=candidates,
            )

        best = max(approved, key=lambda c: c.score)
        return SupervisorDecision(
            zone_id=zone.id,
            status="Executed",
            chosen_action=best.action,
            chosen_proposal=best.proposal,
            all_proposals=proposals,
            validation=best.validation,
            score=best.score,
            candidates=candidates,
        )


async def phrase_explanation(decision: SupervisorDecision, zone: ZoneStatic) -> str:
    """Optional LLM call purely to phrase the reasoning-feed text for a
    decision that has ALREADY been made — called after decide() returns,
    never before, so it structurally cannot affect the decision."""
    if decision.chosen_proposal is None:
        return decision.chosen_action.description

    system_prompt = (
        "You write one crisp sentence for AEGIS's live operator reasoning feed, "
        "explaining a building-automation decision that has ALREADY been finalized. "
        "Do not suggest alternatives or hedge — just explain plainly why this action was chosen."
    )
    user_prompt = (
        f"Zone: {zone.name} ({zone.type}). Chosen action: {decision.chosen_action.description}. "
        f"Winning agent: {decision.chosen_proposal.agent}. Its reasoning: {decision.chosen_proposal.reasoning}"
    )

    if LLM_PROVIDER == "ollama":
        try:
            text = await call_free_text_local(system_prompt=system_prompt, user_prompt=user_prompt, model=OLLAMA_MODEL)
            return text.strip() or decision.chosen_proposal.reasoning
        except LLMCallFailed as e:
            logger.info("phrase_explanation local fallback (zone=%d): %s", zone.id, e)
            return decision.chosen_proposal.reasoning

    api_key = GROQ_API_KEY_BY_ZONE.get(zone.id) or GROQ_API_KEY
    try:
        text = await call_free_text(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            model=GROQ_MODEL_FAST,
            api_key=api_key,
        )
        return text.strip() or decision.chosen_proposal.reasoning
    except LLMCallFailed as e:
        logger.info("phrase_explanation fallback (zone=%d): %s", zone.id, e)
        return decision.chosen_proposal.reasoning
