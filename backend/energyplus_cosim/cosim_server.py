"""EnergyPlus co-simulation MCP server (runs INSIDE the EnergyPlus container).

Exposes the live closed-loop as MCP tools over streamable-HTTP so AEGIS (on
the host) drives real EnergyPlus through the Model Context Protocol:
  start_session / list_zones / get_state / set_setpoint / advance /
  session_status / stop_session

Tools are sync functions — FastMCP runs them in a worker thread, so the
blocking advance()/start() handoffs never stall the async server. One global
CoSimSession per server process (one live building).
"""
import logging
import os
import sys

# EnergyPlus Python API + this package on the path (container layout).
sys.path.insert(0, "/app/software/EnergyPlusV26-1-0")
sys.path.insert(0, "/workspace_aegis")

from mcp.server.fastmcp import FastMCP  # noqa: E402

from energyplus_cosim.cosim_session import CoSimSession  # noqa: E402
from energyplus_cosim.zone_map import ZONE_BINDINGS, EP_ZONES  # noqa: E402

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("aegis.cosim.server")

IDF_PATH = os.getenv("AEGIS_IDF", "/workspace_aegis/models/AEGIS_MediumOffice.idf")
EPW_PATH = os.getenv(
    "AEGIS_EPW",
    "/app/software/EnergyPlusV26-1-0/WeatherData/USA_IL_Chicago-OHare.Intl.AP.725300_TMY3.epw",
)

try:
    from mcp.server.transport_security import TransportSecuritySettings
    _ts = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    mcp = FastMCP("energyplus-cosim", transport_security=_ts)
except Exception:
    mcp = FastMCP("energyplus-cosim")

_session: CoSimSession | None = None
_CAP = {b.ep_zone: b.capacity for b in ZONE_BINDINGS}
_AREA = {b.ep_zone: b.area_m2 for b in ZONE_BINDINGS}


@mcp.tool()
def list_zones() -> list[dict]:
    """The 8 AEGIS-managed zones and their real EnergyPlus zone names."""
    return [
        {"aegisId": b.aegis_id, "aegisName": b.aegis_name, "aegisType": b.aegis_type, "epZone": b.ep_zone}
        for b in ZONE_BINDINGS
    ]


@mcp.tool()
def start_session() -> dict:
    """Launch the EnergyPlus co-simulation (sizing + warmup, then pause at the
    first weather-run timestep). Idempotent: returns the current state if a
    session is already running."""
    global _session
    if _session is not None and not _session.get_state()["finished"]:
        return {"already_running": True, **_session.get_state()}
    logger.info("starting co-sim session idf=%s", IDF_PATH)
    _session = CoSimSession(IDF_PATH, EPW_PATH, EP_ZONES, _CAP, _AREA)
    st = _session.start(warmup_timeout=240)
    return {"already_running": False, **st}


@mcp.tool()
def get_state() -> dict:
    """Latest live sensor snapshot for all zones (temp/RH/CO2/occupancy/energy
    + applied setpoints) and sim time. Does not advance the simulation."""
    if _session is None:
        return {"error": "no session — call start_session first"}
    return _session.get_state()


@mcp.tool()
def set_setpoint(ep_zone: str, cooling_c: float | None = None, heating_c: float | None = None) -> dict:
    """Queue a thermostat setpoint (°C) to inject into the active EnergyPlus
    instance at the next timestep. Forward injection of a control action."""
    if _session is None:
        return {"ok": False, "error": "no session"}
    return _session.set_setpoint(ep_zone, cooling_c=cooling_c, heating_c=heating_c)


@mcp.tool()
def advance(steps: int = 1) -> dict:
    """Release EnergyPlus to run `steps` timesteps, applying any queued
    setpoints, then pause and return the new live state."""
    if _session is None:
        return {"error": "no session"}
    return _session.advance(steps=steps)


@mcp.tool()
def session_status() -> dict:
    if _session is None:
        return {"running": False}
    st = _session.get_state()
    return {"running": not st["finished"], "step_count": st["step_count"],
            "sim_time": st["sim_time"], "error": st["error"], "co2_simulated": st["co2_simulated"]}


@mcp.tool()
def stop_session() -> dict:
    global _session
    if _session is not None:
        _session.stop()
    return {"stopped": True}


def main():
    import contextlib
    import uvicorn
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import JSONResponse
    from starlette.routing import Mount, Route

    host = os.getenv("COSIM_HOST", "0.0.0.0")
    port = int(os.getenv("COSIM_PORT", "8765"))

    async def _health(_r: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    inner = mcp.streamable_http_app()

    @contextlib.asynccontextmanager
    async def _lifespan(_app: Starlette):
        async with mcp.session_manager.run():
            yield

    app = Starlette(
        routes=[Route("/health", _health, methods=["GET"]), Mount("/", app=inner)],
        lifespan=_lifespan,
    )
    logger.info("EnergyPlus co-sim MCP server on http://%s:%d/mcp", host, port)
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
