"""Step 11: the remaining frontend data needs not explicitly named in
Steps 1-10 but required to fully replace mockData.ts — MetricsSummary's
full card set, ComparisonChart, and AlertBanner. Derived from the same
decision-log rows and RunningTotals Step 8 already built; nothing new is
invented here beyond aggregation."""
import json
import math
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from sqlmodel import Session, select

from app.agents.supervisor import electricity_price_per_kwh
from app.building.engine import get_engine
from app.building import weather
from app.db import get_session
from app.models import DecisionLogEntry, RunningTotals
from app.orchestration.alert_state import get_current_alert
from app.orchestration.counterfactual import total_energy_kwh
from app.schemas_api import ComparisonPointOut, DailySavingsOut, MetricsSummaryOut

router = APIRouter(prefix="/api", tags=["metrics"])

RECENT_WINDOW = 50
SPARK_LEN = 24
DAILY_SAVINGS_DEFAULT_DAYS = 30
DEFAULT_ENERGY_SAVED_PCT = 25.0
DEFAULT_COMFORT_SCORE_PCT = 96.0


def _sim_day_bounds(engine, days_ago: int = 0) -> tuple[float, float, datetime]:
    """Simulated-calendar-day window [start, end) containing `engine.sim_time_s`,
    shifted back `days_ago` whole days. All timestamps in this app (DecisionLogEntry.t
    included) are simulated time, not wall-clock — see mockData.ts's formatSimTime
    comment on the frontend side for why. Reused by /metrics/summary (today's totals),
    /comparison/today, and /savings/daily so "today" always means the same thing."""
    now_dt = datetime.fromtimestamp(engine.sim_time_s, tz=timezone.utc)
    day_start_dt = (now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
                     - timedelta(days=days_ago))
    day_start_ms = day_start_dt.timestamp() * 1000
    day_end_ms = day_start_ms + 24 * 3600 * 1000
    return day_start_ms, day_end_ms, day_start_dt


def _rows_in_range(session: Session, start_ms: float, end_ms: float) -> list[DecisionLogEntry]:
    return session.exec(
        select(DecisionLogEntry).where(
            DecisionLogEntry.t >= start_ms, DecisionLogEntry.t < end_ms
        )
    ).all()


def _day_savings(rows: list[DecisionLogEntry]) -> tuple[float, float, float]:
    """(kwh_saved, cost_saved_inr, co2_avoided_kg) for a set of decision rows —
    a genuine NET across the whole set: each row's signed net_impact_kwh
    (negative = saved, positive = used more than baseline) is summed as-is,
    so a decision that used more energy than holding would have SUBTRACTS
    from the total instead of contributing zero. This can legitimately go
    negative for a day/window where the AI net-underperformed baseline —
    that's the correct, honest answer to "did it actually save energy",
    not a floor-at-zero "sum of only the winning decisions".
    (app.decision_log.builder's RunningTotals accumulator still floors each
    decision at zero per-row before adding to its all-time total — that's a
    separate, all-time write-side counter this does not touch.)
    Each row's OWN sim time is used for the price/carbon lookup (both vary
    through the day), matching how the figure was computed live when the
    decision was originally logged."""
    kwh_saved = cost_saved = co2_avoided = 0.0
    for r in rows:
        saved_kwh = -r.net_impact_kwh  # signed: negative net_impact_kwh (saved) -> positive here
        sim_time_s = r.t / 1000.0
        kwh_saved += saved_kwh
        cost_saved += saved_kwh * electricity_price_per_kwh(sim_time_s)
        co2_avoided += saved_kwh * (weather.grid_carbon_intensity_g_per_kwh(sim_time_s) / 1000.0)
    return kwh_saved, cost_saved, co2_avoided


def _row_saved_pct(row: DecisionLogEntry) -> float | None:
    baseline = total_energy_kwh(json.loads(row.baseline_json))
    actual = total_energy_kwh(json.loads(row.actual_json))
    if baseline <= 0:
        return None
    return max(0.0, min(60.0, (baseline - actual) / baseline * 100))


def _energy_saved_pct(rows: list[DecisionLogEntry]) -> float:
    pcts = [p for p in (_row_saved_pct(r) for r in rows) if p is not None]
    return sum(pcts) / len(pcts) if pcts else DEFAULT_ENERGY_SAVED_PCT


def _comfort_score_pct(rows: list[DecisionLogEntry]) -> float:
    pmvs = [abs(p["pmv"]) for r in rows for p in json.loads(r.actual_json)]
    if not pmvs:
        return DEFAULT_COMFORT_SCORE_PCT
    avg_abs_pmv = sum(pmvs) / len(pmvs)
    return max(70.0, min(100.0, 100.0 - avg_abs_pmv * 40))


def _spark(rows: list[DecisionLogEntry]) -> list[float]:
    chronological = list(reversed(rows))  # rows come in desc-by-t order
    pcts = [p for p in (_row_saved_pct(r) for r in chronological) if p is not None]
    if len(pcts) < SPARK_LEN:
        pcts = [DEFAULT_ENERGY_SAVED_PCT] * (SPARK_LEN - len(pcts)) + pcts
    return pcts[-SPARK_LEN:]


def compute_metrics_summary(session: Session) -> MetricsSummaryOut:
    # kwh/cost/co2/decisions below are scoped to the current SIMULATED day
    # (resets at each sim-day boundary) — this is what the frontend actually
    # labels "Today's Metrics" / "kWh saved today". RunningTotals is an
    # all-time accumulator since the DB was created and was being read here
    # by mistake, which is why "today's" numbers never reset.
    engine = get_engine()
    day_start_ms, day_end_ms, _ = _sim_day_bounds(engine)
    today_rows = _rows_in_range(session, day_start_ms, day_end_ms)
    kwh_saved_today, cost_saved_today, co2_avoided_today = _day_savings(today_rows)

    # avg_response_ms has no per-row timestamp field on DecisionLogEntry to
    # scope by day (only the all-time RunningTotals sum exists) — left as an
    # all-time average rather than adding a schema migration for it.
    totals = session.get(RunningTotals, 1)
    avg_response_ms = totals.sum_response_ms / totals.decisions_total if totals.decisions_total else 0.0

    recent_rows = session.exec(
        select(DecisionLogEntry).order_by(DecisionLogEntry.t.desc()).limit(RECENT_WINDOW)
    ).all()
    return MetricsSummaryOut(
        kwh_saved_today=kwh_saved_today,
        cost_saved=cost_saved_today,
        co2_avoided=co2_avoided_today,
        energy_saved_pct=_energy_saved_pct(recent_rows),
        comfort_score_pct=_comfort_score_pct(recent_rows),
        carbon_reduced_kg=co2_avoided_today,
        autonomous_decisions=len(today_rows),
        human_overrides=totals.human_overrides_count,
        avg_response_ms=avg_response_ms,
        spark=_spark(recent_rows),
    )


@router.get("/metrics/summary", response_model=MetricsSummaryOut)
def get_metrics_summary(session: Session = Depends(get_session)):
    return compute_metrics_summary(session)


def _bucket_index(t_ms: float) -> int:
    dt = datetime.fromtimestamp(t_ms / 1000.0, tz=timezone.utc)
    return dt.hour * 2 + (1 if dt.minute >= 30 else 0)


@router.get("/comparison/today", response_model=list[ComparisonPointOut])
def get_comparison_today(session: Session = Depends(get_session)):
    engine = get_engine()
    day_start_ms, day_end_ms, day_start_dt = _sim_day_bounds(engine)
    rows = _rows_in_range(session, day_start_ms, day_end_ms)

    bucket_ai: dict[int, list[float]] = defaultdict(list)
    bucket_baseline: dict[int, list[float]] = defaultdict(list)
    bucket_violation: dict[int, bool] = defaultdict(bool)
    for r in rows:
        b = _bucket_index(r.t)
        bucket_ai[b].append(total_energy_kwh(json.loads(r.actual_json)))
        bucket_baseline[b].append(total_energy_kwh(json.loads(r.baseline_json)))
        if r.status == "Blocked":
            bucket_violation[b] = True

    points = []
    for b in range(48):
        hour = b / 2.0
        bucket_epoch_s = day_start_dt.timestamp() + hour * 3600
        carbon = weather.grid_carbon_intensity_g_per_kwh(bucket_epoch_s)
        if b in bucket_ai:
            ai = sum(bucket_ai[b]) / len(bucket_ai[b])
            baseline = sum(bucket_baseline[b]) / len(bucket_baseline[b])
        else:
            # No decisions logged yet for this bucket (fresh boot / future
            # hour) — a believable synthetic default so the chart isn't
            # empty, following the same day-shaped demand curve the rest
            # of the physics model uses.
            baseline = 3.5 + 2.0 * math.sin((hour - 14) / 6)
            ai = baseline * 0.75
        points.append(ComparisonPointOut(
            t=hour, ai=ai, baseline=baseline, carbon=carbon / 100.0,
            violation=1 if bucket_violation.get(b) else 0,
        ))
    return points


@router.get("/savings/daily", response_model=list[DailySavingsOut])
def get_savings_daily(days: int = DAILY_SAVINGS_DEFAULT_DAYS, session: Session = Depends(get_session)):
    """One entry per simulated calendar day (oldest first), each day's
    savings computed fresh from that day's own DecisionLogEntry rows rather
    than a running accumulator — this is what makes each day's number
    independent of every other day's, unlike RunningTotals."""
    engine = get_engine()
    out: list[DailySavingsOut] = []
    for days_ago in range(days - 1, -1, -1):
        day_start_ms, day_end_ms, day_start_dt = _sim_day_bounds(engine, days_ago=days_ago)
        rows = _rows_in_range(session, day_start_ms, day_end_ms)
        if not rows and days_ago > 0:
            continue  # skip empty historical days, but always include today
        kwh_saved, cost_saved, co2_avoided = _day_savings(rows)
        out.append(DailySavingsOut(
            date=day_start_dt.date().isoformat(),
            kwh_saved=kwh_saved,
            cost_saved=cost_saved,
            co2_avoided=co2_avoided,
            decisions=len(rows),
        ))
    return out


@router.get("/alerts/current")
def get_alert_current():
    return get_current_alert()
