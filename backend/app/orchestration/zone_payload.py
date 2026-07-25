"""Shared Zone-shaped (frontend camelCase) payload builder — used by both
the live WebSocket broadcaster (app.orchestration.live_runner) and the
GET /api/zones REST endpoint (Step 11's initial-load fetch, so the grid
isn't empty for the few seconds before the first WS message arrives)."""
from app.building.rc_thermal import pmv_estimate


def zone_payload(engine, zone, ai_enabled: bool = True) -> dict:
    state = engine.read_zone_state(zone.id)
    return {
        "id": zone.id,
        "name": zone.name,
        "type": zone.type,
        "temp": state.temp_c,
        "humidity": state.humidity_pct,
        "occupancy": state.occupancy_pct,
        "hvac": state.hvac_status,
        "pmv": pmv_estimate(state.temp_c, state.humidity_pct),
        "co2": state.co2_ppm,
        "fault": state.fault,
        "history": state.history,
        "aiEnabled": ai_enabled,
    }
