"""Per-zone AI-enable/disable state (app.models.ZoneAIMode). When disabled
for a zone, the control loop forces Tier-1 RuleBasedController for that
zone every tick regardless of classify_tier's own verdict — the LangGraph
multi-agent flow (and therefore any LLM calls) is never invoked for that
zone at all. Shared by the live control loop's ai_mode_provider and the
REST layer (routers/zones.py) so both read/write the same rows."""
from sqlmodel import select

from app.models import ZoneAIMode


def get_ai_modes(session_factory) -> dict[int, bool]:
    with session_factory() as session:
        rows = session.exec(select(ZoneAIMode)).all()
        return {r.zone_id: r.ai_enabled for r in rows}


def make_ai_mode_provider(
    session_factory,
    key_by_zone: dict[int, str] | None = None,
    allowed_zone_ids: set[int] | None = None,
):
    """`key_by_zone` (app.config.GROQ_API_KEY_BY_ZONE in production) is an
    additional gate on top of the operator's own toggle: a zone the operator
    enabled but with no dedicated Groq key configured is still treated as
    AI-disabled, rather than silently falling back to share a key with
    another zone — see GROQ_API_KEY_BY_ZONE's config.py docstring for why
    that fallback would reintroduce cross-zone rate-limit contention.

    `allowed_zone_ids` (app.config.AI_ENABLED_ZONE_IDS, only passed when
    LLM_PROVIDER=ollama) is a second, independent gate for local-compute-
    concurrency reasons rather than per-account-quota reasons — see
    AI_ENABLED_ZONE_IDS's config.py docstring.

    Omitting either (the default) preserves the old behavior exactly —
    every existing caller (tests, benchmark) that doesn't pass them is
    unaffected."""
    def provider(zone_id: int) -> bool:
        with session_factory() as session:
            row = session.get(ZoneAIMode, zone_id)
        enabled = row.ai_enabled if row else True
        if key_by_zone is not None and not key_by_zone.get(zone_id):
            return False
        if allowed_zone_ids is not None and zone_id not in allowed_zone_ids:
            return False
        return enabled

    return provider


def set_ai_mode(session_factory, zone_id: int, enabled: bool) -> bool:
    with session_factory() as session:
        row = session.get(ZoneAIMode, zone_id)
        if row is None:
            row = ZoneAIMode(zone_id=zone_id, ai_enabled=enabled)
        else:
            row.ai_enabled = enabled
        session.add(row)
        session.commit()
        return row.ai_enabled
