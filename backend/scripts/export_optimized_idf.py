"""Deliverable: the *modified* building model generated during runtime
evaluation, alongside the baseline models/AEGIS_MediumOffice.idf.

The baseline DOE Medium Office drives every zone from two fixed, shared
thermostat schedules: CLGSETP_SCH (cool to 24.0 C during occupied hours,
set back to 26.7 C otherwise) and HTGSETP_SCH (heat to 21.0 / set back to
15.6). This script runs AEGIS's *own* closed-loop control (the exact
Supervisor scoring + SafetyValidator + tier dispatch used live, with the
deterministic agent stand-ins so it needs no GROQ_API_KEY) over a
representative summer week, records the setpoint AEGIS actually commands
each zone each tick, and folds those runtime decisions back into a new pair
of AEGIS-optimized Schedule:Compact objects. The result is a real, loadable
EnergyPlus model — models/AEGIS_MediumOffice_AEGIS_optimized.idf — whose
thermostat schedules ARE the policy AEGIS learned to run (deeper, occupancy-
forecast-aware setbacks when a zone is empty and not about to fill; the 24 C
comfort hold when it is occupied), so the baseline vs. optimized energy
delta can be reproduced by a straight EnergyPlus run of the two files.

Run from backend/ with the venv active:
    GROQ_API_KEY="" python scripts/export_optimized_idf.py
"""
import asyncio
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agents.features import compute_zone_features  # noqa: E402
from app.agents.supervisor import SupervisorAgent
from app.benchmark.deterministic_agents import (
    DeterministicCarbonAgent,
    DeterministicComfortAgent,
    DeterministicEnergyAgent,
)
from app.building.rc_thermal import DEFAULT_SETPOINT_C, RCThermalEngine
from app.building.schemas import SetpointCommand
from app.building.zone_defs import ZONES
from app.db import init_db, session_factory
from app.orchestration.tiers import classify_tier
from app.safety.rule_based import RuleBasedController
from app.safety.validator import SafetyValidator

MODELS_DIR = Path(__file__).resolve().parent.parent / "models"
BASELINE_IDF = MODELS_DIR / "AEGIS_MediumOffice.idf"
OPTIMIZED_IDF = MODELS_DIR / "AEGIS_MediumOffice_AEGIS_optimized.idf"
SCHEDULE_JSON = MODELS_DIR / "AEGIS_optimized_schedule.json"

STEP_SECONDS = 15 * 60
SIM_WEEK_SECONDS = 7 * 24 * 3600
# Fixed summer-week start so the exported model is deterministic and
# reproducible (cooling season, where AEGIS's setpoint policy is meaningful).
SIM_START_EPOCH = datetime(2026, 7, 20, 0, 0, tzinfo=timezone.utc).timestamp()

# DOE baseline shared cooling/heating setpoints (from the baseline IDF).
BASE_CLG_OCCUPIED, BASE_CLG_SETBACK = 24.0, 26.7
BASE_HTG_OCCUPIED, BASE_HTG_SETBACK = 21.0, 15.6
# Occupied windows in the baseline schedules (hour ranges), per day type.
OCCUPIED_HOURS = {"Weekdays": range(6, 22), "Saturday": range(6, 18)}
CLG_MIN, CLG_MAX = 22.0, 28.0  # clamp so the exported schedule stays sane


def _daytype(sim_time_s: float) -> str | None:
    wd = datetime.fromtimestamp(sim_time_s, tz=timezone.utc).weekday()
    if wd < 5:
        return "Weekdays"
    if wd == 5:
        return "Saturday"
    return None  # Sunday -> AllOtherDays (left at baseline setback)


async def capture_aegis_setpoints() -> dict[str, list[float]]:
    """Run AEGIS closed-loop for a week; return the mean commanded-setpoint
    OFFSET (commanded minus that zone's neutral default) per day type and
    hour of day — this offset is exactly AEGIS's optimization move."""
    engine = RCThermalEngine(SIM_START_EPOCH)
    rbc = RuleBasedController()
    safety = SafetyValidator(session_factory)
    supervisor = SupervisorAgent(safety, session_factory)
    de, dc, dca = DeterministicEnergyAgent(), DeterministicComfortAgent(), DeterministicCarbonAgent()

    sums: dict[str, list[float]] = {dt: [0.0] * 24 for dt in OCCUPIED_HOURS}
    counts: dict[str, list[int]] = {dt: [0] * 24 for dt in OCCUPIED_HOURS}

    for _ in range(SIM_WEEK_SECONDS // STEP_SECONDS):
        dt = _daytype(engine.sim_time_s)
        hour = datetime.fromtimestamp(engine.sim_time_s, tz=timezone.utc).hour
        for zone in ZONES:
            state = engine.read_zone_state(zone.id)
            limits = safety._limits_for(zone.type)
            if classify_tier(state, limits) == "tier1":
                action = rbc.propose(zone, state)
            else:
                features = compute_zone_features(engine, zone.id)
                proposals = list(await asyncio.gather(
                    de.propose(engine, features),
                    dc.propose(engine, features),
                    dca.propose(engine, features),
                ))
                action = supervisor.decide(zone, state, proposals, engine.sim_time_s).chosen_action
            engine.write_setpoint(SetpointCommand(
                zone_id=zone.id, delta_c=action.setpoint_delta_c,
                ventilation_frac=action.ventilation_frac, hvac_mode=action.hvac_mode_hint,
            ))
            if dt is not None:
                offset = engine.read_zone_state(zone.id).setpoint_c - DEFAULT_SETPOINT_C[zone.type]
                sums[dt][hour] += offset
                counts[dt][hour] += 1
        engine.step(STEP_SECONDS)

    return {
        dt: [sums[dt][h] / counts[dt][h] if counts[dt][h] else 0.0 for h in range(24)]
        for dt in OCCUPIED_HOURS
    }


def _optimized_profiles(offsets: dict[str, list[float]]) -> dict[str, dict[str, list[float]]]:
    """Fold the mean AEGIS offset into baseline cooling/heating setpoints,
    per hour. A positive offset (AEGIS setting back to save) raises the
    cooling setpoint; a negative offset (AEGIS pre-cooling for comfort)
    widens the heating setback slightly. Heating is always kept below
    cooling so the dual band stays valid for EnergyPlus."""
    out: dict[str, dict[str, list[float]]] = {}
    for dt, occ_hours in OCCUPIED_HOURS.items():
        clg, htg = [], []
        for h in range(24):
            base_clg = BASE_CLG_OCCUPIED if h in occ_hours else BASE_CLG_SETBACK
            base_htg = BASE_HTG_OCCUPIED if h in occ_hours else BASE_HTG_SETBACK
            off = offsets[dt][h]
            c = min(CLG_MAX, max(CLG_MIN, round(base_clg + max(0.0, off), 1)))
            hv = round(base_htg + min(0.0, off), 1)
            hv = min(hv, c - 1.0)  # keep heating strictly below cooling
            clg.append(c)
            htg.append(round(hv, 1))
        out[dt] = {"cooling": clg, "heating": htg}
    return out


def _compact_hourly(values: list[float]) -> str:
    """Render a 24-value hourly profile as Schedule:Compact 'Until:' rows,
    collapsing consecutive equal hours into one row."""
    rows, start = [], 0
    for h in range(1, 25):
        if h == 24 or values[h] != values[start]:
            rows.append(f"    Until: {h:02d}:00,\n    {values[start]:.1f},")
            start = h
    return "\n".join(rows)


def _render_schedule(name: str, profiles: dict[str, dict[str, list[float]]], key: str, setback: float) -> str:
    wk = _compact_hourly(profiles["Weekdays"][key])
    sat = _compact_hourly(profiles["Saturday"][key])
    return (
        "Schedule:Compact,\n"
        f"    {name},              !- Name (AEGIS-optimized, generated by scripts/export_optimized_idf.py)\n"
        "    Temperature,              !- Schedule Type Limits Name\n"
        "    Through: 12/31,\n"
        "    For: Weekdays,\n"
        f"{wk}\n"
        "    For: Saturday,\n"
        f"{sat}\n"
        "    For: SummerDesignDay,\n"
        f"    Until: 24:00,\n    {setback:.1f},\n"
        "    For: WinterDesignDay,\n"
        f"    Until: 24:00,\n    {setback:.1f},\n"
        "    For: AllOtherDays,\n"
        f"    Until: 24:00,\n    {setback:.1f};\n"
    )


def _replace_block(idf: str, sched_name: str, new_block: str) -> str:
    # A Schedule:Compact object runs from its header to the first ';' (which
    # may be followed by an inline '!- Field N' comment before the newline).
    pattern = re.compile(
        r"Schedule:Compact,\s*\n\s*" + re.escape(sched_name) + r"\s*,.*?;[^\n]*\n",
        re.DOTALL,
    )
    if not pattern.search(idf):
        raise RuntimeError(f"Could not locate Schedule:Compact '{sched_name}' in baseline IDF.")
    return pattern.sub(new_block + "\n", idf, count=1)


async def main() -> None:
    init_db()
    print(f"Running AEGIS closed-loop over a simulated week from {datetime.fromtimestamp(SIM_START_EPOCH, tz=timezone.utc):%Y-%m-%d} ...")
    offsets = await capture_aegis_setpoints()
    profiles = _optimized_profiles(offsets)

    baseline = BASELINE_IDF.read_text()
    clg_block = _render_schedule("CLGSETP_SCH", profiles, "cooling", BASE_CLG_SETBACK)
    htg_block = _render_schedule("HTGSETP_SCH", profiles, "heating", BASE_HTG_SETBACK)
    optimized = _replace_block(baseline, "CLGSETP_SCH", clg_block)
    optimized = _replace_block(optimized, "HTGSETP_SCH", htg_block)

    header = (
        "! =====================================================================\n"
        "! AEGIS_MediumOffice_AEGIS_optimized.idf\n"
        "! Modified building model generated during runtime evaluation.\n"
        "! Identical to AEGIS_MediumOffice.idf EXCEPT the shared CLGSETP_SCH /\n"
        "! HTGSETP_SCH thermostat schedules, which have been rewritten from the\n"
        "! setpoints AEGIS's autonomous control loop actually commanded over a\n"
        "! simulated week (scripts/export_optimized_idf.py). Run both files\n"
        "! through EnergyPlus to reproduce the baseline-vs-AEGIS energy delta.\n"
        "! =====================================================================\n"
    )
    OPTIMIZED_IDF.write_text(header + optimized)
    SCHEDULE_JSON.write_text(json.dumps({
        "generatedFrom": "scripts/export_optimized_idf.py",
        "simStart": datetime.fromtimestamp(SIM_START_EPOCH, tz=timezone.utc).isoformat(),
        "meanSetpointOffsetByHour": offsets,
        "optimizedProfiles": profiles,
    }, indent=2))

    print(f"Wrote {OPTIMIZED_IDF.relative_to(MODELS_DIR.parent)}")
    print(f"Wrote {SCHEDULE_JSON.relative_to(MODELS_DIR.parent)}")
    print("\nOptimized weekday cooling setpoint by hour (C):")
    print("  " + " ".join(f"{v:.1f}" for v in profiles["Weekdays"]["cooling"]))
    print("Baseline weekday cooling setpoint by hour (C):")
    print("  " + " ".join(f"{(BASE_CLG_OCCUPIED if h in OCCUPIED_HOURS['Weekdays'] else BASE_CLG_SETBACK):.1f}" for h in range(24)))


if __name__ == "__main__":
    asyncio.run(main())
