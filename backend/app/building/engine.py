"""Physics-engine selection. PHYSICS_MODE (backend/.env) picks:
  - "energyplus": real EnergyPlus co-simulation driven over MCP
    (app.building.energyplus_engine.EnergyPlusEngine). Requires the co-sim
    MCP server running in the EnergyPlus container (see backend/energyplus_cosim/
    and scripts/start_cosim.sh); connects to COSIM_MCP_URL.
  - "rc" (or unset, the safe default for dev/tests): the RC-thermal
    approximation (app.building.rc_thermal.RCThermalEngine), no container.
"""
import logging

from app.config import COSIM_MCP_URL, PHYSICS_MODE
from app.building.rc_thermal import RCThermalEngine

logger = logging.getLogger("aegis.building")

_engine_instance = None
_active_mode = "rc_thermal"
_mode_reason = ""


def _build_energyplus():
    from app.building.energyplus_engine import EnergyPlusEngine
    engine = EnergyPlusEngine(COSIM_MCP_URL)
    reason = (
        f"Real EnergyPlus co-simulation via MCP ({COSIM_MCP_URL}); "
        f"CO2 {'simulated by EnergyPlus' if engine.co2_simulated else 'derived from occupancy'}."
    )
    return engine, reason


def get_engine():
    global _engine_instance, _active_mode, _mode_reason
    if _engine_instance is not None:
        return _engine_instance

    if PHYSICS_MODE == "energyplus":
        try:
            _engine_instance, _mode_reason = _build_energyplus()
            _active_mode = "energyplus"
            logger.info("Physics engine mode=energyplus reason=%s", _mode_reason)
            return _engine_instance
        except Exception as e:
            logger.error("EnergyPlus co-sim unavailable (%s); falling back to RC-thermal", e)
            _mode_reason = (
                f"PHYSICS_MODE=energyplus requested but co-sim MCP server at "
                f"{COSIM_MCP_URL} is unreachable ({e}). Fell back to RC-thermal. "
                f"Start it with scripts/start_cosim.sh."
            )
    else:
        _mode_reason = (
            "RC-thermal approximation — the deliberate fallback for real "
            "EnergyPlus co-simulation (PHYSICS_MODE unset or 'rc'; set "
            "PHYSICS_MODE=energyplus and start the co-sim MCP server to run "
            "real EnergyPlus)."
        )

    _active_mode = "rc_thermal"
    _engine_instance = RCThermalEngine()
    logger.info("Physics engine mode=rc_thermal reason=%s", _mode_reason)
    return _engine_instance


def physics_status() -> dict:
    get_engine()
    return {"mode": _active_mode, "reason": _mode_reason}
