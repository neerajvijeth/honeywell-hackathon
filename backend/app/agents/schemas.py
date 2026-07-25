"""The one Pydantic schema all three agents' structured tool-calling output
conforms to (spec Step 5). `LLMProposalFields` is exactly what Groq fills in
via tool-calling; `AgentProposal` adds `agent` + `zone_id`, which we set
ourselves rather than trust the model to self-report — more robust, and the
assembled record still has every field the spec lists: agent, proposed_action,
magnitude, reasoning, estimated_energy_delta_kwh, estimated_comfort_delta,
estimated_carbon_delta, confidence."""
from typing import Literal

from pydantic import BaseModel, Field, field_validator

ProposedActionKind = Literal[
    "setback_cooling",
    "setback_heating",
    "precool",
    "hold",
    "reduce_ventilation",
    "increase_ventilation",
    "short_cycle_off",
]


class LLMProposalFields(BaseModel):
    proposed_action: ProposedActionKind = Field(
        description=(
            "setback_cooling: use LESS cooling (raises the setpoint, room gets WARMER). "
            "setback_heating: use LESS heating (lowers the setpoint, room gets COOLER). "
            "precool: actively lower the setpoint now, ahead of an arrival or a forecast event. "
            "hold: no change. Pick the action whose real effect on the room matches your intent — "
            "e.g. to correct a room that is too WARM, or to precool an empty room before people "
            "arrive, the setpoint must go DOWN, which is setback_heating or precool, NOT setback_cooling."
        )
    )
    magnitude: float = Field(
        description=(
            "Degrees C for setback_cooling / setback_heating / precool; "
            "0-1 fraction for reduce_ventilation / increase_ventilation; "
            "send 0 for hold / short_cycle_off."
        )
    )
    reasoning: str = Field(description="One or two sentences, plain English.")
    estimated_energy_delta_kwh: float = Field(
        description="Signed change vs. holding current setpoint over the next ~30 min. Negative = saves energy."
    )
    estimated_comfort_delta: float = Field(
        description=(
            "Signed change in |PMV| (distance from neutral comfort) this action causes. "
            "Negative = comfort improves (PMV moves toward 0). Positive = comfort worsens."
        )
    )
    estimated_carbon_delta: float = Field(
        description="Signed change in kg CO2 emitted vs. holding current setpoint. Negative = reduces emissions."
    )
    confidence: float = Field(
        ge=0, le=1,
        description="A DECIMAL FRACTION between 0.0 and 1.0 (e.g. 0.8) — never a percentage like 80 or 100.",
    )

    @field_validator("confidence", mode="before")
    @classmethod
    def _normalize_percentage_confidence(cls, v: float) -> float:
        """Ollama's `format` JSON-schema constraint (grammar-constrained
        decoding, see llm_client.call_structured_local) enforces JSON
        *shape* but not numeric min/max — qwen2.5:3b was observed returning
        confidence as 75 or 95 despite the schema's explicit 0-1 bound and
        the description spelling out "never a percentage." Normalizing here
        (rather than just failing validation and losing the whole proposal
        to a hold) is what makes the local-model path actually usable."""
        if isinstance(v, (int, float)) and v > 1:
            return v / 100.0
        return v


class AgentProposal(LLMProposalFields):
    agent: Literal["EnergyAgent", "ComfortAgent", "CarbonAgent"]
    zone_id: int


# Kept in sync with LLMProposalFields' Field(description=...) above by hand
# (not auto-generated from the Pydantic model) — this exact dict shape is
# what both call_structured (Groq tool "parameters") and call_structured_local
# (Ollama "format" schema) send on every call, so descriptions here are the
# only prompt-engineering surface shared by both providers.
LLM_PROPOSAL_TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "proposed_action": {
            "type": "string",
            "enum": list(ProposedActionKind.__args__),
            "description": (
                "setback_cooling: use LESS cooling (raises the setpoint, room gets WARMER). "
                "setback_heating: use LESS heating (lowers the setpoint, room gets COOLER). "
                "precool: actively lower the setpoint now, ahead of an arrival or a forecast event. "
                "hold: no change. Pick the action whose real effect on the room matches your intent — "
                "e.g. to correct a room that is too WARM, or to precool an empty room before people "
                "arrive, the setpoint must go DOWN, which is setback_heating or precool, NOT setback_cooling."
            ),
        },
        "magnitude": {
            "type": "number",
            "description": (
                "Degrees C for setback_cooling / setback_heating / precool; "
                "0-1 fraction for reduce_ventilation / increase_ventilation; "
                "send 0 for hold / short_cycle_off."
            ),
        },
        "reasoning": {"type": "string", "description": "One or two sentences, plain English."},
        "estimated_energy_delta_kwh": {
            "type": "number",
            "description": "Signed change vs. holding current setpoint over the next ~30 min. Negative = saves energy.",
        },
        "estimated_comfort_delta": {
            "type": "number",
            "description": (
                "Signed change in |PMV| (distance from neutral comfort) this action causes. "
                "Negative = comfort improves (PMV moves toward 0). Positive = comfort worsens."
            ),
        },
        "estimated_carbon_delta": {
            "type": "number",
            "description": "Signed change in kg CO2 emitted vs. holding current setpoint. Negative = reduces emissions.",
        },
        "confidence": {
            "type": "number",
            "minimum": 0,
            "maximum": 1,
            "description": "A DECIMAL FRACTION between 0.0 and 1.0 (e.g. 0.8) — never a percentage like 80 or 100.",
        },
    },
    "required": [
        "proposed_action", "magnitude", "reasoning",
        "estimated_energy_delta_kwh", "estimated_comfort_delta",
        "estimated_carbon_delta", "confidence",
    ],
}

# Combined single-call schema (2026-07-25): all three personas' proposals in
# one Groq tool call instead of 3 separate calls, to cut per-decision call
# volume ~3x (see app.agents.combined_call). Each sub-object is the exact
# same shape as LLM_PROPOSAL_TOOL_SCHEMA above, reused inline rather than
# retyped, to avoid a 3x-duplicated drift risk on a schema that's already
# hand-maintained. Deliberately has NO "agent" field anywhere in this
# schema — persona identity comes from which fixed top-level key
# ("energy"/"comfort"/"carbon") the app reads, never from anything the
# model writes, the same "app assigns agent/zone_id, never trusts the
# model to self-report identity" rule AgentProposal already follows, just
# applied more strongly (the model isn't even given a place to try).
COMBINED_PROPOSAL_TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "energy": {**LLM_PROPOSAL_TOOL_SCHEMA, "description": "EnergyAgent's independent proposal — reasoned purely from the Energy persona's objective."},
        "comfort": {**LLM_PROPOSAL_TOOL_SCHEMA, "description": "ComfortAgent's independent proposal — reasoned purely from the Comfort persona's objective."},
        "carbon": {**LLM_PROPOSAL_TOOL_SCHEMA, "description": "CarbonAgent's independent proposal — reasoned purely from the Carbon persona's objective."},
    },
    "required": ["energy", "comfort", "carbon"],
}
