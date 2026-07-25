"""Feasibility probe for real EnergyPlus + github.com/LBNL-ETA/EnergyPlus-MCP.

Checked at startup (see engine.py). Confirmed LBNL-ETA/EnergyPlus-MCP is a
real, existing repo (GitHub API lookup, 2026-07-24). What's NOT feasible to
do safely inside this build session:

  1. EnergyPlus itself ships as a ~300-600MB platform installer (NREL/
     EnergyPlus GitHub releases) that on macOS is a .pkg/.dmg requiring an
     interactive/admin install step — not something to run unattended.
  2. Disk headroom on this machine was ~12GB free (94% full) when this was
     built; an EnergyPlus install + IDF/EPW assets + annual simulation
     output is a real risk to that budget.
  3. Even after install, EnergyPlus-MCP needs to be pointed at the binary,
     the DOE Medium Office prototype IDF adapted to expose exactly these
     8 zones as separate thermal zones, and a design-day or annual run
     configured — multi-hour work on its own, before any agent code exists.

Given the spec's own fallback clause, we run RC-thermal (app/building/
rc_thermal.py) instead and flag it everywhere (logs, /api/system/status).
Swapping in a real EnergyPlusEngine later is a drop-in: it only needs to
satisfy the same surface as RCThermalEngine (list_zones/read_zone_state/
read_energy_meters/write_setpoint/step/simulate_forward).
"""

INFEASIBLE_REASON = (
    "EnergyPlus binary install + EnergyPlus-MCP wiring requires an interactive "
    "platform installer and multi-hour IDF adaptation; not attempted in this "
    "session. Running RC-thermal physics approximation instead."
)


def probe_energyplus_feasibility() -> tuple[bool, str]:
    """Always returns (False, reason) in this environment. Kept as a real
    function (not a hardcoded constant at the call site) so a future
    session can implement an actual check here — e.g. `shutil.which
    ("energyplus")` plus an EnergyPlus-MCP import check — and flip the
    system over to a real EnergyPlusEngine without touching engine.py."""
    return False, INFEASIBLE_REASON
