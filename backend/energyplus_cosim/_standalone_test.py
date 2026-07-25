"""Standalone (no-MCP) proof that CoSimSession runs a live, pausable
EnergyPlus co-simulation driven by pull-style advance()/get_state()/
set_setpoint() — run INSIDE the container."""
import sys, time
sys.path.insert(0, "/app/software/EnergyPlusV26-1-0")
sys.path.insert(0, "/workspace_aegis")  # where this package is mounted

from energyplus_cosim.cosim_session import CoSimSession
from energyplus_cosim.zone_map import ZONE_BINDINGS, EP_ZONES

IDF = "/workspace_aegis/models/AEGIS_MediumOffice.idf"
EPW = "/app/software/EnergyPlusV26-1-0/WeatherData/USA_IL_Chicago-OHare.Intl.AP.725300_TMY3.epw"

cap = {b.ep_zone: b.capacity for b in ZONE_BINDINGS}
area = {b.ep_zone: b.area_m2 for b in ZONE_BINDINGS}

print("starting co-sim (sizing + warmup, then pause at first weather timestep)...")
t0 = time.time()
sess = CoSimSession(IDF, EPW, EP_ZONES, cap, area)
st = sess.start(warmup_timeout=240)
print(f"first pause reached in {time.time()-t0:.1f}s | sim_time={st['sim_time']} co2_sim={st['co2_simulated']}")
z1 = EP_ZONES[0]
print(f"zone {z1} initial: {st['zones'].get(z1)}")

# advance 6 steps with DEFAULT control, record cooling energy
base_cool = 0.0
for i in range(6):
    st = sess.advance()
    z = st["zones"][z1]
    base_cool += z["cool_j"]
print(f"after 6 default steps: sim_time={st['sim_time']} zone temp={st['zones'][z1]['temp_c']:.2f}C cum_cool={base_cool/3.6e6:.3f}kWh")

# now inject an AGGRESSIVE cooling setback (raise cooling setpoint to 28C) on z1
sess.set_setpoint(z1, cooling_c=28.0)
setback_cool = 0.0
for i in range(6):
    st = sess.advance()
    z = st["zones"][z1]
    setback_cool += z["cool_j"]
print(f"after 6 SETBACK(28C) steps: zone temp={st['zones'][z1]['temp_c']:.2f}C applied_cool_sp={st['zones'][z1]['cooling_setpoint_c']} cum_cool={setback_cool/3.6e6:.3f}kWh")

print("CLOSED-LOOP OK:", st["error"] is None and st["step_count"] >= 12)
print("SETBACK SAVED ENERGY vs default:", setback_cool <= base_cool, f"({setback_cool/3.6e6:.3f} <= {base_cool/3.6e6:.3f} kWh)")
sess.stop()
