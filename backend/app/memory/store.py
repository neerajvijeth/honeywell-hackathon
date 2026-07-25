"""Step 7 fast path: record a resolved decision's compact feature vector +
outcome, and a cheap numeric-distance similarity lookup — NO embeddings,
NO LLM call, must run in well under 10ms even as history grows."""
import time

from sqlmodel import select

from app.models import MemoryRecord

CANDIDATE_POOL_LIMIT = 500  # bound query cost regardless of how much history accumulates


def record_decision_outcome(
    session_factory,
    *,
    zone_id: int,
    zone_type: str,
    outdoor_temp_c: float,
    occupancy_pct: float,
    hour_of_day: int,
    day_type: str,
    action: str,
    predicted_energy_delta_kwh: float,
    predicted_comfort_delta_pmv: float,
    predicted_carbon_delta_kg: float,
    actual_energy_delta_kwh: float,
    actual_comfort_delta_pmv: float,
    actual_carbon_delta_kg: float,
    t: float | None = None,
) -> None:
    with session_factory() as session:
        session.add(MemoryRecord(
            t=t if t is not None else time.time() * 1000,
            zone_id=zone_id,
            zone_type=zone_type,
            outdoor_temp_c=outdoor_temp_c,
            occupancy_pct=occupancy_pct,
            hour_of_day=hour_of_day,
            day_type=day_type,
            action=action,
            predicted_energy_delta_kwh=predicted_energy_delta_kwh,
            predicted_comfort_delta_pmv=predicted_comfort_delta_pmv,
            predicted_carbon_delta_kg=predicted_carbon_delta_kg,
            actual_energy_delta_kwh=actual_energy_delta_kwh,
            actual_comfort_delta_pmv=actual_comfort_delta_pmv,
            actual_carbon_delta_kg=actual_carbon_delta_kg,
        ))
        session.commit()


def _distance(
    rec: MemoryRecord, *, zone_id: int, outdoor_temp_c: float, occupancy_pct: float,
    hour_of_day: int, day_type: str,
) -> float:
    zone_penalty = 0.0 if rec.zone_id == zone_id else 1.5  # prefer same zone, but let a strong contextual
    # match from a different zone of the same type outrank a poor-context match from this same zone
    temp_d = abs(rec.outdoor_temp_c - outdoor_temp_c) / 10.0
    occ_d = abs(rec.occupancy_pct - occupancy_pct) / 100.0
    raw_hour_diff = abs(rec.hour_of_day - hour_of_day)
    hour_d = min(raw_hour_diff, 24 - raw_hour_diff) / 12.0
    day_penalty = 0.0 if rec.day_type == day_type else 0.5
    return zone_penalty + temp_d + occ_d + hour_d + day_penalty


def find_similar_cases(
    session_factory,
    *,
    zone_id: int,
    zone_type: str,
    outdoor_temp_c: float,
    occupancy_pct: float,
    hour_of_day: int,
    day_type: str,
    top_k: int = 2,
) -> list[MemoryRecord]:
    with session_factory() as session:
        rows = session.exec(
            select(MemoryRecord)
            .where(MemoryRecord.zone_type == zone_type)
            .order_by(MemoryRecord.t.desc())
            .limit(CANDIDATE_POOL_LIMIT)
        ).all()
    if not rows:
        return []
    scored = sorted(
        rows,
        key=lambda r: _distance(
            r, zone_id=zone_id, outdoor_temp_c=outdoor_temp_c, occupancy_pct=occupancy_pct,
            hour_of_day=hour_of_day, day_type=day_type,
        ),
    )
    return scored[:top_k]


def format_memory_hint(records: list[MemoryRecord]) -> str:
    if not records:
        return ""
    parts = []
    for r in records:
        parts.append(
            f"[{r.action} @hr{r.hour_of_day} occ={r.occupancy_pct:.0f}%: "
            f"predicted {r.predicted_energy_delta_kwh:+.1f}kWh/{r.predicted_comfort_delta_pmv:+.2f}pmv, "
            f"actual {r.actual_energy_delta_kwh:+.1f}kWh/{r.actual_comfort_delta_pmv:+.2f}pmv]"
        )
    return "; ".join(parts)
