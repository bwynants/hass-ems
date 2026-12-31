"""Constants for Energy Management System.

Home-Assistant-facing constants (domain, platforms, config-entry keys) live
here. The pure domain constants and numeric defaults live in
:mod:`ems_core.const` and are re-exported below so existing imports keep working.
"""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform

# Re-export the pure domain constants / defaults from the core library.
from .ems_core.const import *  # noqa: F401,F403

DOMAIN = "energy_management_system"
MANUFACTURER = "Energy Management System"
SUBENTRY_TYPE_APPLIANCE = "appliance"
SUBENTRY_TYPE_BATTERY = "battery"

PLATFORMS = [
    Platform.SWITCH, Platform.SENSOR, Platform.SELECT, Platform.BINARY_SENSOR, Platform.NUMBER,
    Platform.EVENT,
]


def get_appliances(entry: ConfigEntry) -> list[dict[str, Any]]:
    """Return appliance configs stored as config subentries.

    Include the subentry id in the returned dict so callers can persist
    changes back to the specific subentry.
    """
    return [
        {**subentry.data, "subentry_id": subentry.subentry_id}
        for subentry in entry.subentries.values()
        if subentry.subentry_type == SUBENTRY_TYPE_APPLIANCE
    ]



def get_battery(entry: ConfigEntry) -> dict[str, Any] | None:
    """Return the home battery's config (with its subentry id), or None.

    One battery is supported: the first battery subentry.
    """
    for subentry in entry.subentries.values():
        if subentry.subentry_type == SUBENTRY_TYPE_BATTERY:
            return {**subentry.data, "subentry_id": subentry.subentry_id}
    return None


# Global configuration
CONF_SOLAR_PRODUCTION = "solar_production_sensor"
CONF_GRID_EXPORT = "grid_export_sensor"
# Up to 0.17 a house load sensor stood in for a missing grid sensor
# (surplus = solar − house). It is no longer read; the key is dropped from
# the stored config when the options are next saved.
LEGACY_CONF_HOUSE_LOAD = "house_load_sensor"
CONF_PEAK_TARIFF_SENSOR = "peak_tariff_sensor"
# Optional: a Workday binary sensor (on = working day). Tells the learned house
# load about a public holiday or a day's leave, which the habits cannot know.
CONF_WORKDAY_SENSOR = "workday_sensor"
CONF_VOLTAGE = "voltage"
# The main fuse of the grid connection (A, per phase) and how it is wired: what
# the house may import at any moment. Optional: without a fuse nothing but the
# quarter-hour limits bounds the import. The one limit in kW it replaces is
# read until the form is saved.
CONF_MAIN_FUSE_AMPS = "main_fuse_amps"
CONF_CONNECTION_TYPE = "connection_type"
LEGACY_CONF_CONNECTION_LIMIT_KW = "connection_limit_kw"

# Electricity prices (€/kWh), used by the off_peak-mode breakeven decision.
CONF_COST_PEAK = "cost_peak"
CONF_COST_OFFPEAK = "cost_offpeak"
CONF_GAIN_PEAK = "gain_peak"
CONF_GAIN_OFFPEAK = "gain_offpeak"
# Legacy single export price (pre-0.5). Still read as the fallback for both
# gain_peak and gain_offpeak; the options flow retires it on the next save.
CONF_GAIN_EXPORT = "gain_export"

# Quarterly demand (capacity-tariff) feature
CONF_DEMAND_POWER_CURRENT_PEAK_SENSOR = "demand_power_current_peak_sensor"
CONF_DEMAND_POWER_CONSUMED_SENSOR = "demand_power_consumed_sensor"
CONF_DEMAND_MONTH_MAX_SENSOR = "demand_month_max_sensor"
CONF_MINIMAL_PEAK_WARNING = "minimal_peak_warning"
CONF_PEAK_HIGH_SAFETY = "peak_high_safety"
CONF_PEAK_CRITICAL_SAFETY = "peak_critical_safety"
# A setting up to 0.17; the shed limit is now the aim limit. Dropped from
# the stored config when the options are next saved.
LEGACY_CONF_PEAK_SHED_SAFETY = "peak_shed_safety"
# A setting up to 0.17; now fixed (ems_core.const.PEAK_AIM_SAFETY). Dropped
# from the stored config when the options are next saved.
LEGACY_CONF_PEAK_AIM_SAFETY = "peak_aim_safety"

CONF_RUNTIME_MODES = "runtime_modes"
CONF_RUNTIME_MODE = "runtime_mode"
CONF_AUTO_SWITCHING = "auto_switching"

# When enabled, write the full per-cycle debug trace to ems_debug.log in the
# config dir. Off by default — opt-in, since it forces DEBUG logging + disk I/O.
CONF_DEBUG_LOG = "debug_log"
DEFAULT_DEBUG_LOG = False
# When enabled, write one JSON line per control cycle to ems_cycles.jsonl in
# the config dir: the decision core's inputs and decisions, for the replay
# tests (see ems_core.replay). Off by default.
CONF_RECORD_CYCLES = "record_cycles"
DEFAULT_RECORD_CYCLES = False

# Appliance configuration
CONF_NAME = "name"
CONF_ENTITY_ID = "entity_id"
CONF_PRIORITY = "priority"
CONF_MIN_AMPS = "min_amps"
CONF_MAX_AMPS = "max_amps"
CONF_FIXED_AMPS = "fixed_amps"
# Current (A) of an appliance that cannot be throttled: used as both its
# minimum and maximum when no CONF_FIXED_AMPS setpoint entity is configured.
CONF_FIXED_CURRENT = "fixed_current"
CONF_FIXED_AMPS_HYSTERESIS_SECONDS = "fixed_amps_hysteresis_seconds"
CONF_POWER_SENSOR = "power_sensor"
CONF_PARTIAL_MIN_EXCESS_AMPS = "partial_min_excess_amps"
# In `off_peak` mode, charge up to the peak limit in the cheap hours by day
# too, not only after sundown.
CONF_OFF_PEAK_FULL_BY_DAY = "off_peak_full_by_day"
# When the quarter has no room: switch the appliance off also while it draws
# nothing (default), or leave it on until it draws.
CONF_IDLE_OFF_AT_PEAK = "idle_off_at_peak"
CONF_CONNECTED_SENSOR = "connected_sensor"
# EV charger: the car's state-of-charge sensor (%). Its presence is what makes
# an appliance an EV charger. Deliberately NOT the battery-era
# "battery_soc_sensor"/"min_soc" keys: old subentries still carry those in
# storage and must not be reinterpreted as this feature.
CONF_EV_SOC_SENSOR = "ev_soc_sensor"
# EV charger: an entity whose state names the car that is plugged in, for a
# charger that serves several cars (a template sensor, an input_select).
# Optional: EMS shows the name and treats a change of it as a car swap.
CONF_EV_CAR_SENSOR = "ev_car_sensor"
# Per-appliance runtime setting (number entity), persisted in the subentry like
# CONF_RUNTIME_MODE: force charging while the car's SoC is below this (%).
CONF_FORCE_CHARGE_BELOW_SOC = "force_charge_below_soc"
# Charge once (see ems_core.charge_once). Runtime settings, persisted in the
# subentry: the state of charge (%) a one-off charge runs up to, and the
# longest it lasts (hours, 0 = no limit). The charge itself (asked for,
# running, since when) is runtime state and lives in the coordinator's store.
CONF_CHARGE_ONCE_SOC = "charge_once_soc"
CONF_CHARGE_ONCE_HOURS = "charge_once_hours"

# Hysteresis
CONF_HYSTERESIS_ON_OFF_SECONDS = "hysteresis_on_off_seconds"
CONF_AVERAGING_WINDOW = "averaging_window_seconds"

# Appliance: this is itself a battery (a charger without a car SoC sensor, a
# second home battery). The home battery never discharges for it. An
# appliance with a car SoC sensor counts as one without this.
CONF_IS_BATTERY = "is_battery"

# Home battery (see battery_control.py / ems_core.battery). Config: its
# sensors, the entities it is driven through and its limits.
CONF_BATTERY_SOC_SENSOR = "soc_sensor"
CONF_BATTERY_CHARGE_POWER_SENSOR = "charge_power_sensor"
CONF_BATTERY_DISCHARGE_POWER_SENSOR = "discharge_power_sensor"
CONF_BATTERY_POWER_ENTITY = "power_entity"
CONF_BATTERY_DIRECTION_ENTITY = "direction_entity"
CONF_BATTERY_DIRECTION_CHARGE = "direction_charge"
CONF_BATTERY_DIRECTION_DISCHARGE = "direction_discharge"
CONF_BATTERY_CONTROL_ENTITY = "control_entity"
CONF_BATTERY_CONTROL_OPTION = "control_option"
CONF_BATTERY_CAPACITY_KWH = "capacity_kwh"
CONF_BATTERY_MAX_CHARGE_W = "max_charge_w"
CONF_BATTERY_MAX_DISCHARGE_W = "max_discharge_w"
CONF_BATTERY_FLOOR_SOC = "floor_soc"
CONF_BATTERY_FULL_SOC = "full_soc"
# Runtime settings (entities, persisted in the subentry like the mode): the
# reserve kept for peaks (%), and whether the forecast limits the grid charge.
CONF_BATTERY_RESERVE_SOC = "reserve_soc"
# The state of charge (%) at which the grid charges it in the dear tariff
# period too; 0 = never.
CONF_BATTERY_CRITICAL_SOC = "critical_soc"
CONF_BATTERY_ROOM_FOR_SUN = "room_for_sun"
# What a stored kWh costs: the round-trip efficiency (%) and the wear per
# kWh discharged (currency per kWh, 0 = left out); and the deficit (W) under
# which the battery does not discharge.
CONF_BATTERY_EFFICIENCY = "efficiency"
CONF_BATTERY_CYCLE_COST = "cycle_cost"
CONF_BATTERY_MIN_DISCHARGE_W = "min_discharge_w"
# Runtime settings: discharging in the cheap tariff period (always / smart /
# never), and the state of charge (%) down to which a boost may take it.
CONF_BATTERY_OFFPEAK_DISCHARGE = "offpeak_discharge"
CONF_BATTERY_BOOST_SOC = "boost_soc"
# The option of the operating-mode select the battery is given back in when
# EMS lets go of it (mode set to unmanaged, battery removed).
CONF_BATTERY_RELEASE_OPTION = "release_option"
# Watts per unit of the setpoint entity, for one that is not in W or kW.
CONF_BATTERY_SETPOINT_SCALE = "setpoint_scale"
# A signed setpoint that discharges on a positive value; a signed power
# sensor that reads negative while charging.
CONF_BATTERY_INVERT_SETPOINT = "invert_setpoint"
CONF_BATTERY_INVERT_SENSOR = "invert_sensor"
# Optional: a sensor that reads back the setpoint the device itself holds
# (W, signed), and whether it is positive while discharging. With it the
# unchanged setpoint is written again only when the device has lost it.
CONF_BATTERY_READBACK_SENSOR = "setpoint_readback_sensor"
# Optional: the device's lifetime counters for charging and discharging
# (kWh). With both, the round-trip efficiency is learnt from them and used
# instead of the configured one (see ems_core.efficiency).
CONF_BATTERY_CHARGE_ENERGY_SENSOR = "charge_energy_sensor"
CONF_BATTERY_DISCHARGE_ENERGY_SENSOR = "discharge_energy_sensor"
CONF_BATTERY_INVERT_READBACK = "invert_readback"
