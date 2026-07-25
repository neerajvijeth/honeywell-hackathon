from dataclasses import dataclass, field


@dataclass
class ZoneDynamicState:
    zone_id: int
    temp_c: float
    humidity_pct: float
    occupancy_pct: float
    co2_ppm: float
    setpoint_c: float
    hvac_status: str  # "cooling" | "heating" | "idle" | "pre-cool" | "fault"
    fault: bool = False
    ventilation_frac: float = 1.0  # 0..1, fraction of nominal fresh-air rate
    history: list[dict] = field(default_factory=list)  # [{t, temp, energy}]
    interval_energy_kwh: float = 0.0  # electrical energy drawn since last read
    cumulative_energy_kwh: float = 0.0


@dataclass
class EnergyMeterReading:
    zone_id: int
    interval_kwh: float
    cumulative_kwh: float
    hvac_status: str


@dataclass
class SetpointCommand:
    zone_id: int
    setpoint_c: float | None = None  # absolute target
    delta_c: float | None = None  # relative nudge
    ventilation_frac: float | None = None  # 0..1
    hvac_mode: str | None = None  # force "pre-cool" / "idle" annotation


@dataclass
class SimulationStepResult:
    sim_time_s: float
    zones: dict[int, ZoneDynamicState]
    outdoor_temp_c: float
    outdoor_humidity_pct: float
    grid_carbon_g_per_kwh: float
