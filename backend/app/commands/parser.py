"""Step 10: NL command intent parsing. Tries the LLM first (structured
tool-calling, same timeout/retry discipline as Step 5); falls back to a
deterministic keyword parser if the LLM is unavailable or fails — this
must degrade gracefully like every other LLM-touching part of AEGIS, not
go dark without a key. Notably, the fallback does NOT special-case unsafe
phrases (e.g. "ignore comfort") — it just extracts a magnitude and lets
the SAME SafetyValidator every other action goes through do the refusing,
so an "aggressive cut, ignore comfort" command produces a genuine safety
rejection, not a hardcoded regex match."""
import logging
import re

from app.agents.llm_client import LLMCallFailed, call_structured, call_structured_local
from app.commands.schemas import COMMAND_INTENT_TOOL_SCHEMA, CommandIntent
from app.config import GROQ_MODEL_FAST, LLM_PROVIDER, OLLAMA_MODEL

logger = logging.getLogger("aegis.commands")

SYSTEM_PROMPT = """You parse a building-operator's free-text command for AEGIS, an \
autonomous energy management system, into a structured intent. Do not answer in \
free text yourself beyond the `reasoning` field.

intent_kind:
- "question": the operator is asking why something happened or to explain a past
  decision (e.g. "why did you adjust Zone 4?", "explain the last blocked decision").
  Use the provided recent-decisions context to compose a grounded, specific answer
  in `reasoning` — never invent facts not present in that context.
- "action": the operator wants something changed now (e.g. "reduce energy 15%",
  "pre-cool Zone 3", "cut energy 40% right now"). Extract zone_id if a zone is
  named, action_kind (setback_cooling/setback_heating/precool/reduce_ventilation/
  increase_ventilation/hold), and magnitude (degrees C, or 0-1 fraction for
  ventilation actions) reflecting what was literally asked — do not moderate an
  aggressive ask down to something you think is safer; the real SafetyValidator
  downstream decides that, not you.
- "unknown": doesn't fit either category.
"""


async def parse_command(text: str, context: str) -> CommandIntent:
    user_prompt = f"Recent decisions context:\n{context}\n\nOperator command: {text}"

    if LLM_PROVIDER == "ollama":
        try:
            args = await call_structured_local(
                system_prompt=SYSTEM_PROMPT,
                user_prompt=user_prompt,
                schema=COMMAND_INTENT_TOOL_SCHEMA,
                model=OLLAMA_MODEL,
            )
            return CommandIntent(**args)
        except Exception as e:
            logger.warning("command parse falling back to keyword parser (local): %s", e)
            return _fallback_parse(text)

    try:
        args = await call_structured(
            system_prompt=SYSTEM_PROMPT,
            user_prompt=user_prompt,
            tool_name="parse_intent",
            tool_description="Parse the operator's command into a structured intent.",
            schema=COMMAND_INTENT_TOOL_SCHEMA,
            model=GROQ_MODEL_FAST,
        )
        return CommandIntent(**args)
    except Exception as e:
        logger.warning("command parse falling back to keyword parser: %s", e)
        return _fallback_parse(text)


def _fallback_parse(text: str) -> CommandIntent:
    t = text.lower()
    zone_match = re.search(r"zone\s*#?\s*(\d+)", t)
    zone_id = int(zone_match.group(1)) if zone_match else None

    if any(w in t for w in ("why", "explain")):
        return CommandIntent(intent_kind="question", zone_id=zone_id, reasoning=text)

    pct_match = re.search(r"(\d+)\s*%", t)
    magnitude_pct = float(pct_match.group(1)) if pct_match else 10.0

    if "pre-cool" in t or "precool" in t or "pre cool" in t:
        return CommandIntent(intent_kind="action", zone_id=zone_id, action_kind="precool", magnitude=1.5, reasoning=text)

    if any(w in t for w in ("reduce", "cut", "lower", "save", "shave")):
        # Rough heuristic: 10% requested cut ~ 1C setback. An extreme ask
        # (e.g. "cut 40% right now") produces an extreme setpoint delta that
        # SafetyValidator can legitimately reject — no special-casing.
        magnitude = max(0.5, magnitude_pct / 10.0)
        return CommandIntent(intent_kind="action", zone_id=zone_id, action_kind="setback_cooling", magnitude=magnitude, reasoning=text)

    if "hold" in t:
        return CommandIntent(intent_kind="action", zone_id=zone_id, action_kind="hold", magnitude=0.0, reasoning=text)

    return CommandIntent(intent_kind="unknown", zone_id=zone_id, reasoning=text)
