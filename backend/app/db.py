import time

from sqlmodel import Session, SQLModel, create_engine, select

from app.building.zone_defs import ZONES
from app.config import DATABASE_URL
from app.models import ZONE_TYPES, PolicyWeights, RunningTotals, SafetyLimits, ZoneAIMode

connect_args = {"check_same_thread": False}
engine = create_engine(DATABASE_URL, echo=False, connect_args=connect_args)

# Per-zone-type defaults, seeded once. Values taken from the frontend's
# existing ConfigPanel.tsx SAFETY_LIMITS mock (kept as the demo's real bounds),
# with cycling_max_per_hour added for the equipment-cycling rule.
_DEFAULT_SAFETY_LIMITS = {
    "Perimeter Office": dict(temp_min_c=19, temp_max_c=26, humidity_min_pct=30, humidity_max_pct=65, co2_max_ppm=1000, cycling_max_per_hour=6),
    "Conference Room": dict(temp_min_c=20, temp_max_c=25, humidity_min_pct=35, humidity_max_pct=60, co2_max_ppm=1000, cycling_max_per_hour=6),
    "Open Floor / Core": dict(temp_min_c=20, temp_max_c=26, humidity_min_pct=35, humidity_max_pct=60, co2_max_ppm=1000, cycling_max_per_hour=5),
    "Reception / Lobby": dict(temp_min_c=19, temp_max_c=27, humidity_min_pct=30, humidity_max_pct=65, co2_max_ppm=1100, cycling_max_per_hour=5),
    "Server / Equipment Room": dict(temp_min_c=16, temp_max_c=24, humidity_min_pct=30, humidity_max_pct=55, co2_max_ppm=1500, cycling_max_per_hour=12),
    "Storage / Back Office": dict(temp_min_c=15, temp_max_c=28, humidity_min_pct=25, humidity_max_pct=70, co2_max_ppm=1200, cycling_max_per_hour=4),
}


def init_db(target_engine=None) -> None:
    target_engine = target_engine or engine
    SQLModel.metadata.create_all(target_engine)
    with Session(target_engine) as session:
        if session.get(PolicyWeights, 1) is None:
            session.add(PolicyWeights(id=1))

        if session.get(RunningTotals, 1) is None:
            session.add(RunningTotals(id=1))

        existing_types = set(session.exec(select(SafetyLimits.zone_type)).all())
        for zone_type in ZONE_TYPES:
            if zone_type in existing_types:
                continue
            defaults = _DEFAULT_SAFETY_LIMITS[zone_type]
            session.add(
                SafetyLimits(
                    zone_type=zone_type,
                    active=True,
                    updated_at=time.time() * 1000,
                    **defaults,
                )
            )

        existing_ai_modes = set(session.exec(select(ZoneAIMode.zone_id)).all())
        for zone in ZONES:
            if zone.id not in existing_ai_modes:
                session.add(ZoneAIMode(zone_id=zone.id, ai_enabled=True))

        session.commit()


def get_session():
    """FastAPI dependency (generator) — use with Depends()."""
    with Session(engine) as session:
        yield session


def session_factory(target_engine=None):
    """Plain zero-arg callable returning a context-manager Session, for
    the many non-FastAPI-route call sites (SafetyValidator, memory,
    decision_log, commands, ...) that expect `session_factory()` to be
    directly usable as `with session_factory() as session:` — get_session()
    itself is a generator and isn't."""
    return Session(target_engine or engine)
