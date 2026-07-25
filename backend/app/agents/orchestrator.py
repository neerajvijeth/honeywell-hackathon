from app.agents.combined_call import propose_combined
from app.agents.features import ZoneFeatures
from app.agents.schemas import AgentProposal


async def run_agents_for_zone(features: ZoneFeatures) -> list[AgentProposal]:
    """Was 3 separate parallel Groq calls (EnergyAgent/ComfortAgent/CarbonAgent
    via asyncio.gather); collapsed (2026-07-25) to 1 combined call
    (app.agents.combined_call.propose_combined) to cut per-decision Groq
    call volume ~3x, as part of scoping AEGIS down to a single managed zone
    (app.building.zone_defs) to reduce rate-limit exposure. Still always
    returns exactly 3 AgentProposals, so every caller of this function is
    unaffected either way. The individual EnergyAgent/ComfortAgent/
    CarbonAgent classes (app.agents.energy_agent etc.) are kept, not
    deleted — combined_call.py reuses their SYSTEM_PROMPT content, and
    keeping them costs nothing while preserving the option to re-expand to
    more zones later without rewriting agent logic."""
    return await propose_combined(features)
