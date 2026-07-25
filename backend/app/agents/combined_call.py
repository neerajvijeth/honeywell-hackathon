"""Combines EnergyAgent/ComfortAgent/CarbonAgent's three separate parallel
Groq calls (app.agents.orchestrator's old asyncio.gather path) into ONE
call, to cut per-decision Groq call volume ~3x — the direct response to
AEGIS being scoped down to a single managed zone (app.building.zone_defs)
to reduce rate-limit exposure. Still returns exactly 3 AgentProposals, so
everything downstream (graph.py, tiers.py, supervisor.py, SafetyValidator,
decision log, frontend) is unaffected — all of it is already generic over
list[AgentProposal].

Mode-collapse risk (a single sampling pass producing 3 near-identical
proposals instead of genuinely independent ones) is real and named
explicitly, not hidden: the primary defense is reusing the three existing,
already-distinct persona system prompts verbatim rather than writing one
generic combined prompt. maybe_verify() below is a cheap, CONDITIONAL
backstop — it only spends a second Groq call when a real signal (near-
identical proposals, or low confidence) suggests the first call is
actually suspect, so typical-case call volume stays at 1, not 2.
"""
import logging

from pydantic import ValidationError

from app.agents.base import fallback_hold_proposal
from app.agents.carbon_agent import SYSTEM_PROMPT as CARBON_SYSTEM_PROMPT
from app.agents.comfort_agent import SYSTEM_PROMPT as COMFORT_SYSTEM_PROMPT
from app.agents.energy_agent import SYSTEM_PROMPT as ENERGY_SYSTEM_PROMPT
from app.agents.features import ZoneFeatures, format_features_prompt
from app.agents.key_pool import KeyPool
from app.agents.llm_client import LLMCallFailed, call_structured
from app.agents.schemas import COMBINED_PROPOSAL_TOOL_SCHEMA, AgentProposal, LLMProposalFields
from app.config import (
    ENABLE_CONDITIONAL_VERIFIER,
    GROQ_API_KEY,
    GROQ_API_KEY_BY_ZONE,
    GROQ_KEY_POOL,
    GROQ_MODEL_PRIMARY,
    VERIFIER_CONFIDENCE_THRESHOLD,
)

logger = logging.getLogger("aegis.agents")

# One shared pool instance for the process lifetime — mirrors llm_client's
# own _clients module-level cache pattern. None (not consulted) when no pool
# is configured, so a deployment with no GROQ_API_KEY_ZONE_* keys filled in
# is byte-identical to before this module existed.
_pool: KeyPool | None = KeyPool(GROQ_KEY_POOL) if GROQ_KEY_POOL else None

_PERSONA_KEYS: list[tuple[str, str]] = [
    ("energy", "EnergyAgent"),
    ("comfort", "ComfortAgent"),
    ("carbon", "CarbonAgent"),
]

COMBINED_SYSTEM_PROMPT = f"""You are AEGIS's three specialist agents, answering in a single \
pass instead of three separate calls. You must reason as EnergyAgent, ComfortAgent, and \
CarbonAgent INDEPENDENTLY and produce three genuinely distinct proposals in their own voice \
— they are DESIGNED to disagree; a deterministic Supervisor (not you) resolves the tension \
afterward using facility policy weights. Do not let one persona's reasoning bleed into \
another's. Do not average, merge, or pre-compromise between them — pick each persona's single \
best move on its own terms, even if all three end up conflicting, or (less often) genuinely \
agreeing.

=== EnergyAgent ===
{ENERGY_SYSTEM_PROMPT}

=== ComfortAgent ===
{COMFORT_SYSTEM_PROMPT}

=== CarbonAgent ===
{CARBON_SYSTEM_PROMPT}

Call the tool exactly once, with three top-level keys: "energy", "comfort", "carbon". Each \
must be a complete, independently-reasoned proposal in that persona's voice — do not just \
repeat the same action three times unless three genuinely independent analyses land on the \
same answer."""

VERIFIER_SYSTEM_PROMPT = """You are AEGIS's consistency checker. You will be shown three \
proposals that were supposed to come from three independent specialist perspectives (Energy, \
Comfort, Carbon) on the same zone. Check whether they actually reflect genuinely independent \
reasoning, or whether they look like the same answer repeated three times without real \
persona-specific reasoning. If they already look genuinely independent, return them UNCHANGED. \
If they look collapsed (near-identical action/magnitude with no real distinguishing logic), \
revise them so each persona's proposal actually reflects that persona's own stated objective. \
Call the tool exactly once with the same three top-level keys: "energy", "comfort", "carbon"."""


def _looks_collapsed(proposals: list[AgentProposal]) -> bool:
    """Mode-collapse heuristic: all three proposals landing on the same
    action with near-identical magnitude is the visible symptom of one
    sampling pass failing to produce genuinely independent perspectives."""
    actions = {p.proposed_action for p in proposals}
    if len(actions) > 1:
        return False
    magnitudes = [p.magnitude for p in proposals]
    return (max(magnitudes) - min(magnitudes)) < 0.05


def _low_confidence(proposals: list[AgentProposal]) -> bool:
    return any(p.confidence < VERIFIER_CONFIDENCE_THRESHOLD for p in proposals)


def _acquire_key(zone_id: int) -> str:
    if _pool is not None:
        return _pool.acquire()
    return GROQ_API_KEY_BY_ZONE.get(zone_id) or GROQ_API_KEY


def _report_success(key: str) -> None:
    if _pool is not None:
        _pool.report_success(key)


def _report_failure(key: str) -> None:
    if _pool is not None:
        _pool.report_failure(key)


async def _call_combined(system_prompt: str, user_prompt: str, api_key: str) -> dict:
    return await call_structured(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        tool_name="propose_all_three",
        tool_description="Propose EnergyAgent's, ComfortAgent's, and CarbonAgent's independent actions for this zone in one call.",
        schema=COMBINED_PROPOSAL_TOOL_SCHEMA,
        model=GROQ_MODEL_PRIMARY,
        api_key=api_key,
    )


def _parse_proposals(args: dict, zone_id: int) -> list[AgentProposal]:
    return [
        AgentProposal(agent=agent_name, zone_id=zone_id, **LLMProposalFields(**args[key]).model_dump())
        for key, agent_name in _PERSONA_KEYS
    ]


async def maybe_verify(proposals: list[AgentProposal], features: ZoneFeatures, api_key: str) -> list[AgentProposal]:
    """Conditional second call — only fires when a real signal (mode
    collapse or low confidence) suggests the first call is suspect. Any
    failure here just keeps the original proposals; this is a backstop,
    never a new point of failure."""
    if not ENABLE_CONDITIONAL_VERIFIER:
        return proposals
    if not (_looks_collapsed(proposals) or _low_confidence(proposals)):
        return proposals

    logger.info(
        "zone=%d combined-call proposals look suspect (collapsed=%s, low_confidence=%s) — running verifier pass",
        features.zone_id, _looks_collapsed(proposals), _low_confidence(proposals),
    )
    review_prompt = (
        format_features_prompt(features)
        + "\n\nProposals to review:\n"
        + "\n".join(
            f'  {key}: action={p.proposed_action} magnitude={p.magnitude:.2f} '
            f'confidence={p.confidence:.2f} reasoning="{p.reasoning}"'
            for (key, _), p in zip(_PERSONA_KEYS, proposals)
        )
    )
    try:
        args = await _call_combined(VERIFIER_SYSTEM_PROMPT, review_prompt, api_key)
        return _parse_proposals(args, features.zone_id)
    except (LLMCallFailed, ValidationError, ValueError, KeyError, TypeError) as e:
        logger.warning("zone=%d verifier pass failed (%s) — keeping original proposals", features.zone_id, e)
        return proposals


async def propose_combined(features: ZoneFeatures) -> list[AgentProposal]:
    zone_id = features.zone_id
    api_key = _acquire_key(zone_id)

    try:
        args = await _call_combined(COMBINED_SYSTEM_PROMPT, format_features_prompt(features), api_key)
        proposals = _parse_proposals(args, zone_id)
        _report_success(api_key)
    except (LLMCallFailed, ValidationError, ValueError, KeyError, TypeError) as e:
        _report_failure(api_key)
        logger.warning("zone=%d combined call failed (%s) — holding all three", zone_id, e)
        return [fallback_hold_proposal(agent_name, features) for _, agent_name in _PERSONA_KEYS]

    return await maybe_verify(proposals, features, api_key)
