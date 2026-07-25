"""Background job — NOT in the critical decision loop. Run once per
simulated day (app.config.MEMORY_REFLECTION_INTERVAL_SIMDAYS): reads that
day's MemoryRecords per zone, compares predicted vs. actual comfort deltas,
writes a short self-reflection paragraph, and adjusts each zone's learned
comfort offset — which ComfortAgent reads via
app.memory.providers.make_learned_offset_provider on its next call."""
import time

from sqlmodel import select

from app.models import MemoryRecord, ZoneLearnedOffset

LEARNING_RATE = 0.3  # fraction of a day's prediction error folded into the offset
MAX_OFFSET = 1.0


def run_daily_reflection(session_factory, day_start_ms: float, day_end_ms: float) -> dict[int, str]:
    summaries: dict[int, str] = {}
    with session_factory() as session:
        rows = session.exec(
            select(MemoryRecord).where(MemoryRecord.t >= day_start_ms, MemoryRecord.t < day_end_ms)
        ).all()

        by_zone: dict[int, list[MemoryRecord]] = {}
        for r in rows:
            by_zone.setdefault(r.zone_id, []).append(r)

        for zone_id, records in by_zone.items():
            avg_predicted = sum(r.predicted_comfort_delta_pmv for r in records) / len(records)
            avg_actual = sum(r.actual_comfort_delta_pmv for r in records) / len(records)
            error = avg_actual - avg_predicted  # positive => reality worse (more discomfort) than predicted

            offset_row = session.get(ZoneLearnedOffset, zone_id)
            if offset_row is None:
                offset_row = ZoneLearnedOffset(zone_id=zone_id)

            new_offset = max(-MAX_OFFSET, min(MAX_OFFSET, offset_row.comfort_pmv_offset + LEARNING_RATE * error))

            reflection_text = (
                f"Day review zone {zone_id}: {len(records)} decisions. Avg predicted comfort "
                f"delta {avg_predicted:+.2f}, avg actual {avg_actual:+.2f} "
                f"({'underestimated' if error > 0 else 'overestimated'} discomfort impact). "
                f"Comfort offset adjusted {offset_row.comfort_pmv_offset:+.2f} -> {new_offset:+.2f}."
            )
            offset_row.comfort_pmv_offset = new_offset
            offset_row.last_reflection = reflection_text
            offset_row.updated_at = time.time() * 1000
            session.add(offset_row)
            summaries[zone_id] = reflection_text

        session.commit()
    return summaries
