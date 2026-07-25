"""The actively-managed zone(s). The frontend has no hardcoded zone list of
its own (it's driven entirely by GET /api/zones + the live WebSocket feed),
so this list is the single source of truth for zone identity across the
whole app. AEGIS was scoped down (2026-07-25) from 8 actively-managed zones
to exactly 1 — a single real room in the DOE Medium Office prototype — to
cut per-decision LLM call volume and Groq rate-limit exposure; the other
14 real zones in that building are still fully, physically simulated by
EnergyPlus in EnergyPlus mode, AEGIS simply no longer reads/writes them.
See energyplus_cosim/zone_map.py's ZONE_BINDINGS for the matching real
EnergyPlus zone name — the two lists must be trimmed together."""
from dataclasses import dataclass


@dataclass(frozen=True)
class ZoneStatic:
    id: int
    name: str
    type: str
    floor: int
    area_m2: float
    capacity: int  # max occupants


ZONES: list[ZoneStatic] = [
    ZoneStatic(1, "Zone 1 · Perimeter Office", "Perimeter Office", 1, 40, 6),
]

ZONES_BY_ID = {z.id: z for z in ZONES}


@dataclass(frozen=True)
class ThermalParams:
    r_env: float  # deg C per kW, resistance to outdoor (or adjacent-zone proxy)
    c_thermal: float  # kWh per deg C, thermal capacitance/mass
    gain_per_occupant_kw: float  # internal heat gain per occupant
    base_load_kw: float  # always-on equipment/lighting heat gain
    cooling_capacity_kw: float
    heating_capacity_kw: float
    cooling_cop: float  # electrical->thermal efficiency
    heating_cop: float
    co2_gen_per_occupant_lpm: float  # liters CO2/min per occupant, mass-balance proxy
    ventilation_ach: float  # air changes/hour at full fresh-air


THERMAL_PARAMS: dict[str, ThermalParams] = {
    "Perimeter Office": ThermalParams(3.5, 3.0, 0.12, 0.15, 3.5, 3.0, 3.0, 2.5, 0.30, 4.0),
    "Conference Room": ThermalParams(3.0, 3.5, 0.13, 0.20, 5.0, 4.0, 3.0, 2.5, 0.30, 6.0),
    "Open Floor / Core": ThermalParams(6.0, 8.0, 0.11, 0.80, 18.0, 14.0, 3.2, 2.5, 0.30, 3.5),
    "Reception / Lobby": ThermalParams(2.5, 4.0, 0.10, 0.30, 6.0, 5.0, 3.0, 2.5, 0.30, 5.0),
    "Server / Equipment Room": ThermalParams(8.0, 2.0, 0.0, 15.0, 20.0, 0.5, 3.5, 2.0, 0.0, 8.0),
    "Storage / Back Office": ThermalParams(5.0, 2.5, 0.10, 0.10, 2.0, 1.5, 2.8, 2.2, 0.30, 2.0),
}

OUTDOOR_CO2_PPM = 420.0
