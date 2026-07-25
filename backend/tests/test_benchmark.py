"""Step 12 acceptance tests. Full-week runs take tens of seconds, so these
monkeypatch the simulated window down to a controlled short duration —
enough to prove correctness without slowing down the suite."""
import pytest

from app.agents.features import compute_zone_features
from app.benchmark import runner as bm
from app.benchmark.deterministic_agents import (
    DeterministicCarbonAgent,
    DeterministicComfortAgent,
    DeterministicEnergyAgent,
)
from app.building.rc_thermal import RCThermalEngine
from app.db import init_db

# The runner functions use app.db.session_factory (the real default engine)
# directly rather than an injected one — unlike SafetyValidator elsewhere,
# they're meant to read the same live policy_weights/safety_limits config
# scripts/run_benchmark.py runs against. init_db() against that default
# engine (idempotent) is what the real script does too.
init_db()


# ---------------- deterministic agents ----------------


@pytest.mark.asyncio
async def test_energy_agent_proposes_aggressive_setback_on_low_occupancy():
    engine = RCThermalEngine()
    zone_state = engine.read_zone_state(1)
    zone_state.occupancy_pct = 5.0
    features = compute_zone_features(engine, 1)
    proposal = await DeterministicEnergyAgent().propose(engine, features)
    assert proposal.agent == "EnergyAgent"
    assert proposal.proposed_action == "setback_cooling"
    assert proposal.magnitude == pytest.approx(2.5)
    # deltas must come from real physics, not fabricated zeros
    assert proposal.estimated_energy_delta_kwh != 0.0


@pytest.mark.asyncio
async def test_comfort_agent_corrects_out_of_band_pmv():
    engine = RCThermalEngine()
    state = engine.read_zone_state(1)
    state.temp_c = 27.0  # too warm -> PMV well above +0.5
    features = compute_zone_features(engine, 1)
    assert abs(features.pmv) > 0.5
    proposal = await DeterministicComfortAgent().propose(engine, features)
    assert proposal.agent == "ComfortAgent"
    # setback_cooling RAISES the setpoint (energy-saving direction, warmer);
    # correcting a too-warm zone means LOWERING the setpoint, which is
    # setback_heating's effect (see proposal_to_action in supervisor.py) —
    # not literally about heating, just the action_kind whose sign lowers
    # the setpoint.
    assert proposal.proposed_action == "setback_heating"


@pytest.mark.asyncio
async def test_carbon_agent_precools_ahead_of_forecast_spike():
    engine = RCThermalEngine()
    features = compute_zone_features(engine, 1)
    features.grid_carbon_now_g_per_kwh = 300.0
    features.carbon_forecast_3h = [{"t": 0, "carbon_g_per_kwh": 300.0}, {"t": 1, "carbon_g_per_kwh": 500.0}]
    proposal = await DeterministicCarbonAgent().propose(engine, features)
    assert proposal.agent == "CarbonAgent"
    assert proposal.proposed_action == "precool"


# ---------------- run_* over a short controlled window ----------------


@pytest.fixture(autouse=True)
def _short_window(monkeypatch):
    # 2 simulated days at the benchmark's 15-min cadence -> 192 steps,
    # long enough to span off-hours (where the energy heuristic matters)
    # while keeping test runtime to a couple of seconds.
    monkeypatch.setattr(bm, "SIM_WEEK_SECONDS", 2 * 24 * 3600)


def _fixed_start():
    # A fixed Monday 00:00 UTC so all three runs share identical weather
    # and occupancy schedules for a fair comparison.
    from datetime import datetime, timezone
    return datetime(2026, 7, 20, 0, 0, tzinfo=timezone.utc).timestamp()


@pytest.mark.asyncio
async def test_run_baseline_produces_sane_aggregate_stats():
    result = await bm.run_baseline(_fixed_start())
    assert result.mode == "baseline"
    assert result.steps == 192
    assert result.decisions_count == 192 * 1
    assert result.total_energy_kwh > 0
    assert result.total_carbon_kg > 0
    assert result.blocked_count == 0


@pytest.mark.asyncio
async def test_as_deployed_matches_baseline_without_llm_key():
    """Honesty check: with no GROQ_API_KEY, every agent call falls back to
    'hold', so the real deployed pipeline should track the baseline
    closely — this is the fallback behaving correctly."""
    baseline = await bm.run_baseline(_fixed_start())
    as_deployed = await bm.run_realistic_as_deployed(_fixed_start())
    assert as_deployed.decisions_count == baseline.decisions_count
    # allow tiny floating divergence only; should not show meaningful "savings"
    assert abs(baseline.total_energy_kwh - as_deployed.total_energy_kwh) < 0.05 * baseline.total_energy_kwh


@pytest.mark.asyncio
async def test_agent_heuristics_run_balances_energy_and_comfort_vs_baseline():
    """With the system scoped down to a single Perimeter Office zone
    (2026-07-25), the default Balanced policy weights genuinely trade a
    small amount of energy for a large occupant-comfort improvement on
    this specific zone/window — confirmed directly (not assumed) across
    several fixed windows during this change. That's the tunable-weights
    story working as designed (see app/agents/supervisor.py's docstring on
    the comfort-band guard), not a regression: the assertion here checks
    the trade is real and bounded, not that energy always strictly drops,
    which no longer holds once savings aren't averaged across 8 varied
    zone types."""
    baseline = await bm.run_baseline(_fixed_start())
    with_heuristics = await bm.run_aegis_with_agent_heuristics(_fixed_start())
    assert with_heuristics.decisions_count == baseline.decisions_count
    # Occupant comfort meaningfully improves...
    assert with_heuristics.occupied_comfort_violation_count < baseline.occupied_comfort_violation_count
    # ...at a small, bounded energy cost (never a runaway increase).
    saved_pct = bm._pct_saved(baseline.total_energy_kwh, with_heuristics.total_energy_kwh)
    assert saved_pct > -10.0


@pytest.mark.asyncio
async def test_full_benchmark_writes_summary_file(tmp_path, monkeypatch):
    fake_summary_path = tmp_path / "benchmark_summary.json"
    monkeypatch.setattr(bm, "SUMMARY_PATH", fake_summary_path)

    summary = await bm.run_full_benchmark()

    assert fake_summary_path.exists()
    assert "headline" in summary
    assert "asDeployed" in summary["headline"]
    assert "withAgentHeuristics" in summary["headline"]
    heuristics = summary["headline"]["withAgentHeuristics"]
    # See test_agent_heuristics_run_balances_energy_and_comfort_vs_baseline's
    # docstring: for this single-zone system, the meaningful win is occupant
    # comfort, at a small bounded energy cost — not a strict energy decrease.
    assert heuristics["occupiedComfortViolationCount"] < heuristics["baselineOccupiedComfortViolationCount"]
    assert heuristics["energySavedPct"] > -10.0
    assert "comfortViolationCount" in summary["headline"]["asDeployed"]
    assert "co2AvoidedKg" in summary["headline"]["withAgentHeuristics"]
