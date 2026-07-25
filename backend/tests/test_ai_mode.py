"""Step 13 follow-up: per-zone dedicated Groq API keys. A zone the operator
enabled but with no dedicated key configured must be treated as AI-disabled
rather than silently sharing GROQ_API_KEY with another zone (which would
reintroduce the cross-zone rate-limit contention the router/stagger work
was meant to reduce)."""
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine

from app.db import init_db
from app.orchestration.ai_mode import make_ai_mode_provider, set_ai_mode

test_engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
init_db(test_engine)


def _session_factory():
    return Session(test_engine)


def test_no_key_by_zone_preserves_old_behavior():
    provider = make_ai_mode_provider(_session_factory)
    set_ai_mode(_session_factory, 1, True)
    set_ai_mode(_session_factory, 2, False)
    assert provider(1) is True
    assert provider(2) is False


def test_zone_with_no_dedicated_key_is_gated_off_even_if_operator_enabled():
    set_ai_mode(_session_factory, 1, True)
    set_ai_mode(_session_factory, 2, True)
    key_by_zone = {1: "gsk_zone1_dedicated_key", 2: ""}  # zone 2 has no key filled in yet

    provider = make_ai_mode_provider(_session_factory, key_by_zone)

    assert provider(1) is True  # operator enabled AND has a dedicated key
    assert provider(2) is False  # operator enabled but NO dedicated key -> gated off


def test_operator_disabled_zone_stays_disabled_even_with_a_key_configured():
    set_ai_mode(_session_factory, 3, False)
    key_by_zone = {3: "gsk_zone3_dedicated_key"}

    provider = make_ai_mode_provider(_session_factory, key_by_zone)

    assert provider(3) is False  # operator's own toggle still wins when False


def test_allowed_zone_ids_gates_off_a_zone_outside_the_ollama_allowlist():
    """Ollama mode (app.config.AI_ENABLED_ZONE_IDS) has no per-account quota
    to protect the way GROQ_API_KEY_BY_ZONE's keys do — this gate exists
    purely to bound concurrent local-compute load to the one focused room."""
    set_ai_mode(_session_factory, 7, True)
    set_ai_mode(_session_factory, 8, True)

    provider = make_ai_mode_provider(_session_factory, allowed_zone_ids={7})

    assert provider(7) is True  # operator enabled AND in the allowlist
    assert provider(8) is False  # operator enabled but NOT in the allowlist -> gated off


def test_allowed_zone_ids_none_preserves_old_behavior():
    set_ai_mode(_session_factory, 7, True)

    provider = make_ai_mode_provider(_session_factory, allowed_zone_ids=None)

    assert provider(7) is True
