"""Shared domain types crossing the safety / agent / supervisor layers.
Deliberately dependency-free (no DB, no LLM SDK imports) so every layer can
import this without pulling in anything heavier."""
from dataclasses import dataclass


@dataclass
class ProposedAction:
    zone_id: int
    source: str  # "EnergyAgent" | "ComfortAgent" | "CarbonAgent" | "RuleBasedController" | "NLCommand"
    description: str
    setpoint_delta_c: float | None = None
    setpoint_absolute_c: float | None = None
    ventilation_frac: float | None = None
    hvac_mode_hint: str | None = None  # e.g. "pre-cool", purely descriptive


@dataclass
class ValidationResult:
    approved: bool
    reason: str
    rule_triggered: str | None = None
    elapsed_ms: float = 0.0
