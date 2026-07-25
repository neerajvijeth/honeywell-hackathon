import logging
from typing import Literal

from app.agents.features import ZoneFeatures, format_features_prompt
from app.agents.llm_client import LLMCallFailed, call_structured, call_structured_local
from app.agents.schemas import LLM_PROPOSAL_TOOL_SCHEMA, AgentProposal, LLMProposalFields
from app.config import GROQ_API_KEY, GROQ_API_KEY_BY_ZONE, GROQ_MODEL_PRIMARY, LLM_PROVIDER, OLLAMA_MODEL
from pydantic import ValidationError

logger = logging.getLogger("aegis.agents")


def fallback_hold_proposal(agent_name: Literal["EnergyAgent", "ComfortAgent", "CarbonAgent"], features: ZoneFeatures) -> AgentProposal:
    """Every agent's propose() must return a well-typed AgentProposal even
    when the LLM is unreachable — callers (Supervisor) never special-case
    a raw exception. This is deliberately identical in shape to
    RuleBasedController's action (hold), just carrying the agent's name so
    it's visible in the reasoning feed / decision log that this was a
    fallback, not a real agent opinion."""
    return AgentProposal(
        agent=agent_name,
        zone_id=features.zone_id,
        proposed_action="hold",
        magnitude=0.0,
        reasoning="LLM unavailable or failed validation twice — holding current setpoint.",
        estimated_energy_delta_kwh=0.0,
        estimated_comfort_delta=0.0,
        estimated_carbon_delta=0.0,
        confidence=0.0,
    )


class BaseAgent:
    NAME: str
    TOOL_DESCRIPTION: str

    def system_prompt(self, features: ZoneFeatures) -> str:  # pragma: no cover - overridden
        raise NotImplementedError

    async def propose(self, features: ZoneFeatures) -> AgentProposal:
        system_prompt = self.system_prompt(features)
        user_prompt = format_features_prompt(features)

        # LLM_PROVIDER is a hard switch (app.config), not a fallback chain —
        # an automatic Groq-then-local-then-hold chain was tried and removed
        # 2026-07-25 because routing several zones' concurrent fallback
        # traffic at one local model instance with no app-side concurrency
        # limit caused widespread timeouts. See llm_client._ollama_semaphore
        # for the current concurrency guard on the ollama branch below.
        if LLM_PROVIDER == "ollama":
            try:
                args = await call_structured_local(
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    schema=LLM_PROPOSAL_TOOL_SCHEMA,
                    model=OLLAMA_MODEL,
                )
                fields = LLMProposalFields(**args)
                return AgentProposal(agent=self.NAME, zone_id=features.zone_id, **fields.model_dump())
            except (LLMCallFailed, ValidationError, ValueError) as ollama_error:
                logger.warning("%s zone=%d Ollama failed (%s) — holding", self.NAME, features.zone_id, ollama_error)
                return fallback_hold_proposal(self.NAME, features)

        # LLM_PROVIDER == "groq". Zone's own dedicated Groq key (separate
        # account/org -> independent rate-limit bucket) if configured, else
        # the shared global key — see app.config.GROQ_API_KEY_BY_ZONE.
        api_key = GROQ_API_KEY_BY_ZONE.get(features.zone_id) or GROQ_API_KEY

        try:
            args = await call_structured(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                tool_name="propose_action",
                tool_description=self.TOOL_DESCRIPTION,
                schema=LLM_PROPOSAL_TOOL_SCHEMA,
                model=GROQ_MODEL_PRIMARY,
                api_key=api_key,
            )
            fields = LLMProposalFields(**args)
            return AgentProposal(agent=self.NAME, zone_id=features.zone_id, **fields.model_dump())
        except (LLMCallFailed, ValidationError, ValueError) as groq_error:
            logger.warning("%s zone=%d Groq failed (%s) — holding", self.NAME, features.zone_id, groq_error)
            return fallback_hold_proposal(self.NAME, features)
