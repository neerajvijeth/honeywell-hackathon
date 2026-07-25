"""Mapping from AEGIS's managed zone(s) (the frontend/agent identities) to
real EnergyPlus zone names in the DOE Reference Medium Office
(RefBldgMediumOfficeNew2004). The EnergyPlus zone name is the physical
identity the co-sim actuates/senses; the AEGIS id/name/type are the display
+ agent layer, kept identical to app.building.zone_defs.ZONES (the two lists
must be trimmed together — see that module's docstring).

The Medium Office has 15 conditioned zones (3 Core + 12 Perimeter over 3
floors). AEGIS actively manages just 1 (2026-07-25, scoped down from 8, to
cut per-decision LLM call volume and Groq rate-limit exposure) — the other
14 real zones are still fully, physically simulated by EnergyPlus, just no
longer read/written by AEGIS."""
from dataclasses import dataclass


@dataclass(frozen=True)
class ZoneBinding:
    aegis_id: int
    aegis_name: str
    aegis_type: str
    ep_zone: str           # real EnergyPlus zone name
    capacity: int          # nominal max occupants (for CO2 derivation fallback)
    area_m2: float


# EnergyPlus zone names come from RefBldgMediumOfficeNew2004_Chicago.idf.
ZONE_BINDINGS: list[ZoneBinding] = [
    ZoneBinding(1, "Zone 1 · Perimeter Office", "Perimeter Office", "Perimeter_bot_ZN_1", 12, 207.0),
]

EP_ZONES = [b.ep_zone for b in ZONE_BINDINGS]
BY_EP = {b.ep_zone: b for b in ZONE_BINDINGS}
BY_AEGIS_ID = {b.aegis_id: b for b in ZONE_BINDINGS}
