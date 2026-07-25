"""Step 10: structured intent parsed from a free-text operator command —
same "one Pydantic schema, structured tool-calling" discipline as Step 5's
agent proposals, no free-text parsing anywhere downstream of this."""
from typing import Literal

from pydantic import BaseModel

from app.agents.schemas import ProposedActionKind

CommandIntentKind = Literal["action", "question", "unknown"]


class CommandIntent(BaseModel):
    intent_kind: CommandIntentKind
    zone_id: int | None = None  # None = whole-building / unspecified
    action_kind: ProposedActionKind | None = None  # only meaningful for intent_kind == "action"
    magnitude: float = 0.0
    reasoning: str = ""


COMMAND_INTENT_TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "intent_kind": {"type": "string", "enum": ["action", "question", "unknown"]},
        "zone_id": {"type": ["integer", "null"], "description": "1-8, or null if the command doesn't name a specific zone"},
        "action_kind": {
            "type": ["string", "null"],
            "enum": list(ProposedActionKind.__args__) + [None],
        },
        "magnitude": {"type": "number", "description": "Degrees C for setback/precool actions, 0-1 fraction for ventilation actions, 0 otherwise"},
        "reasoning": {"type": "string", "description": "For a question: a grounded answer using the provided recent-decisions context. For an action: a one-sentence restatement of what the operator asked for."},
    },
    "required": ["intent_kind", "magnitude", "reasoning"],
}
