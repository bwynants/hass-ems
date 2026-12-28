"""Energy Management System — pure decision core.

A Home-Assistant-independent library: it imports only the standard library and
other ``ems_core`` modules. The HA integration is a thin shell that reads
sensors into the dataclasses in :mod:`ems_core.models`, calls the functions
here, and applies the returned commands.

Public API is re-exported for convenience so callers can ``from ems_core import
optimize, compute_demand, ...``.
"""
from __future__ import annotations

from .models import (
    ApplianceInput,
    ApplianceState,
    EnergyInput,
    SetFixedAmps,
    FixedAmpsDecision,
    OptimizeResult,
    ShedResult,
    DemandResult,
    ApplianceDecision,
)
from .energy import (
    normalise_power,
    calculate_excess_amps,
    scaled_amps,
    breakeven,
    actual_amps,
    held_consumption_amps,
    is_held,
    managed_consumption_amps,
    draw_ahead_amps,
    kw_to_amps, connection_amps,
)
from .fixed_amps import step_target, decide
from .demand import compute_demand, quarter_flags, quarter_room, rest_of_quarter_kw, quarter_reset_offset
from .tariff import TariffLatch, modes_for, mode_for
from .demand_alerts import (
    ALERT_TYPES, DemandAlertState, step_alerts, resolve_quarter, is_new_month_peak,
)
from .optimizer import (
    optimize, critical_shed, record_excess, force_charge_active, effective_mode,
    charge_once_active,
    track_car, draws_nothing,
    not_consuming,
)
from .issues import overdue, count_failures
from .decision_log import DecisionLog, decision_dict
from .verify import CommandVerifier
from .profile import HourProfile
from . import forecast
from . import charge_once
from . import battery
from .solar_accuracy import ForecastAccuracy

__all__ = [
    "battery",
    "modes_for",
    "mode_for",
    "ApplianceInput",
    "ApplianceState",
    "EnergyInput",
    "SetFixedAmps",
    "FixedAmpsDecision",
    "OptimizeResult",
    "ShedResult",
    "DemandResult",
    "normalise_power",
    "calculate_excess_amps",
    "scaled_amps",
    "breakeven",
    "actual_amps",
    "held_consumption_amps",
    "is_held",
    "managed_consumption_amps",
    "draw_ahead_amps",
    "kw_to_amps", "connection_amps",
    "step_target",
    "decide",
    "compute_demand",
    "quarter_flags",
    "quarter_room",
    "rest_of_quarter_kw",
    "quarter_reset_offset",
    "TariffLatch",
    "ALERT_TYPES",
    "DemandAlertState",
    "step_alerts",
    "resolve_quarter",
    "is_new_month_peak",
    "optimize",
    "critical_shed",
    "record_excess",
    "force_charge_active",
    "track_car",
    "draws_nothing",
    "effective_mode",
    "charge_once_active",
    "not_consuming",
    "overdue",
    "count_failures",
    "ApplianceDecision",
    "DecisionLog",
    "decision_dict",
    "CommandVerifier",
    "HourProfile",
    "forecast",
    "charge_once",
    "ForecastAccuracy",
]
