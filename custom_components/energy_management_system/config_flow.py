from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers.selector import (
    DeviceSelector,
    DeviceSelectorConfig,
    EntitySelector,
    EntitySelectorConfig,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from homeassistant.config_entries import (
    ConfigSubentryFlow,
    SubentryFlowResult,
    OptionsFlow,
)

from .const import (
    DOMAIN,
    SUBENTRY_TYPE_APPLIANCE,
    SUBENTRY_TYPE_BATTERY,
    CONF_IS_BATTERY,
    CONF_BATTERY_SOC_SENSOR,
    CONF_BATTERY_CHARGE_POWER_SENSOR,
    CONF_BATTERY_DISCHARGE_POWER_SENSOR,
    CONF_BATTERY_POWER_ENTITY,
    CONF_BATTERY_DIRECTION_ENTITY,
    CONF_BATTERY_DIRECTION_CHARGE,
    CONF_BATTERY_DIRECTION_DISCHARGE,
    CONF_BATTERY_CONTROL_ENTITY,
    CONF_BATTERY_CONTROL_OPTION,
    CONF_BATTERY_CAPACITY_KWH,
    CONF_BATTERY_MAX_CHARGE_W,
    CONF_BATTERY_MAX_DISCHARGE_W,
    CONF_BATTERY_FLOOR_SOC,
    CONF_BATTERY_FULL_SOC,
    CONF_BATTERY_EFFICIENCY,
    CONF_BATTERY_CYCLE_COST,
    CONF_BATTERY_MIN_DISCHARGE_W,
    CONF_BATTERY_RELEASE_OPTION,
    CONF_BATTERY_SETPOINT_SCALE,
    CONF_BATTERY_INVERT_SETPOINT,
    CONF_BATTERY_INVERT_SENSOR,
    CONF_BATTERY_READBACK_SENSOR,
    CONF_BATTERY_INVERT_READBACK,
    CONF_BATTERY_CHARGE_ENERGY_SENSOR,
    CONF_BATTERY_DISCHARGE_ENERGY_SENSOR,
    DEFAULT_PRIORITY,
    DEFAULT_FIXED_AMPS_HYSTERESIS_SECONDS,
    DEFAULT_HYSTERESIS,
    DEFAULT_AVERAGING,
    CONF_SOLAR_PRODUCTION,
    LEGACY_CONF_HOUSE_LOAD,
    CONF_GRID_EXPORT,
    CONF_PEAK_TARIFF_SENSOR,
    CONF_WORKDAY_SENSOR,
    CONF_VOLTAGE,
    CONF_MAIN_FUSE_AMPS,
    CONF_CONNECTION_TYPE,
    LEGACY_CONF_CONNECTION_LIMIT_KW,
    CONF_OFF_PEAK_FULL_BY_DAY,
    CONF_IDLE_OFF_AT_PEAK,
    CONF_NAME,
    CONF_ENTITY_ID,
    CONF_PRIORITY,
    CONF_FIXED_AMPS,
    CONF_FIXED_CURRENT,
    CONF_FIXED_AMPS_HYSTERESIS_SECONDS,
    CONF_POWER_SENSOR,
    CONF_PARTIAL_MIN_EXCESS_AMPS,
    CONF_CONNECTED_SENSOR,
    CONF_EV_SOC_SENSOR,
    CONF_EV_CAR_SENSOR,
    CONF_HYSTERESIS_ON_OFF_SECONDS,
    CONF_AVERAGING_WINDOW,
    CONF_DEMAND_POWER_CURRENT_PEAK_SENSOR,
    CONF_DEMAND_POWER_CONSUMED_SENSOR,
    CONF_DEMAND_MONTH_MAX_SENSOR,
    CONF_MINIMAL_PEAK_WARNING,
    CONF_PEAK_HIGH_SAFETY,
    CONF_PEAK_CRITICAL_SAFETY,
    LEGACY_CONF_PEAK_SHED_SAFETY,
    LEGACY_CONF_PEAK_AIM_SAFETY,
    DEFAULT_MINIMAL_PEAK_WARNING,
    DEFAULT_PEAK_HIGH_SAFETY,
    DEFAULT_PEAK_CRITICAL_SAFETY,
    CONF_COST_PEAK,
    CONF_COST_OFFPEAK,
    CONF_GAIN_PEAK,
    CONF_GAIN_OFFPEAK,
    CONF_GAIN_EXPORT,
    CONF_DEBUG_LOG,
    DEFAULT_DEBUG_LOG,
    CONF_RECORD_CYCLES,
    DEFAULT_RECORD_CYCLES,
)

from .ems_core.const import CONNECTION_FACTORS, CONNECTION_SINGLE

_LOGGER = logging.getLogger(__name__)

# Entity selectors
SENSOR_ENTITY_SELECTOR = EntitySelector(
    EntitySelectorConfig(domain=["sensor", "number", "input_number"])
)
NUMBER_ENTITY_SELECTOR = EntitySelector(
    EntitySelectorConfig(domain=["number", "input_number"])
)
SWITCH_ENTITY_SELECTOR = EntitySelector(
    EntitySelectorConfig(domain=["switch", "input_boolean", "light", "climate", "fan"])
)
BINARY_SENSOR_ENTITY_SELECTOR = EntitySelector(
    EntitySelectorConfig(domain="binary_sensor")
)
# Only sensors of the Workday integration: other days than today are asked
# from it with its own `workday.check_date` action.
WORKDAY_SENSOR_SELECTOR = EntitySelector(
    EntitySelectorConfig(domain="binary_sensor", integration="workday")
)
# Sensor-only selector for the quarterly-demand sources: input_number is
# deliberately NOT offered (those values are entered as plain numbers).
SENSOR_ONLY_SELECTOR = EntitySelector(
    EntitySelectorConfig(domain="sensor")
)
# A device's own mode or direction choice.
SELECT_ENTITY_SELECTOR = EntitySelector(
    EntitySelectorConfig(domain=["select", "input_select"])
)
# The car that is plugged in, as a name: any entity with a text state.
CAR_ENTITY_SELECTOR = EntitySelector(
    EntitySelectorConfig(domain=["sensor", "input_select", "select", "input_text"])
)

# ---------------------------------------------------------------------------
# Schema-marker builders
#
# Each field behaves differently between the create form (``current is None``)
# and the edit/reconfigure form (``current`` is the existing data). These three
# helpers capture the three prefill styles used across the flows so the create
# and edit schemas can share one definition each.
# ---------------------------------------------------------------------------
def _prefill_marker(key, current, required=False, edit_default=None):
    """Bare on create; ``default=current[key]`` on edit.

    Used for name/entity fields that historically prefilled with ``default=``.
    ``edit_default`` is the fallback when the key is absent on edit.
    """
    cls = vol.Required if required else vol.Optional
    if current is None:
        return cls(key)
    if edit_default is not None:
        return cls(key, default=current.get(key, edit_default))
    if current.get(key) is None:
        # Nothing to prefill with (a preset that did not find the entity).
        return cls(key)
    return cls(key, default=current.get(key))


def _suggest_marker(key, current, required=False, legacy_key=None):
    """Bare on create; ``suggested_value=current[key]`` on edit.

    Used for optional entity selectors and optional numerics that must stay
    clearable (suggested_value doesn't force a value back in). ``legacy_key``
    names a retired key whose stored value seeds the suggestion when ``key``
    itself is not set yet (one-time migration through the form).
    """
    cls = vol.Required if required else vol.Optional
    if current is None:
        return cls(key)
    value = current.get(key)
    if value is None and legacy_key is not None:
        value = current.get(legacy_key)
    return cls(key, description={"suggested_value": value})


def _default_marker(key, current, default, required=False):
    """``default=default`` on create; ``default=current.get(key, default)`` on edit.

    Used for numerics/booleans/selects that always carry a concrete default.
    """
    cls = vol.Required if required else vol.Optional
    if current is None:
        return cls(key, default=default)
    return cls(key, default=current.get(key, default))


def _global_schema(current: dict | None) -> vol.Schema:
    """Schema for the global setup (create: current=None) / options (edit) forms."""
    legacy_kw = (current or {}).get(LEGACY_CONF_CONNECTION_LIMIT_KW)
    if legacy_kw and current.get(CONF_MAIN_FUSE_AMPS) is None:
        # The limit in kW from before: the same limit as one phase's fuse.
        current = {**current, CONF_MAIN_FUSE_AMPS: round(float(legacy_kw) * 1000 / 230, 1)}
    return vol.Schema({
        # Optional entity fields use suggested_value so they stay CLEARABLE on
        # edit (a default= would re-insert the old value on every save).
        # The grid sensor is what the surplus is read from: without it there
        # is nothing to control on.
        _prefill_marker(CONF_GRID_EXPORT, current, required=True): SENSOR_ENTITY_SELECTOR,
        _prefill_marker(CONF_SOLAR_PRODUCTION, current, required=True): SENSOR_ENTITY_SELECTOR,
        _suggest_marker(CONF_DEMAND_POWER_CURRENT_PEAK_SENSOR, current): SENSOR_ONLY_SELECTOR,
        _suggest_marker(CONF_DEMAND_POWER_CONSUMED_SENSOR, current): SENSOR_ONLY_SELECTOR,
        _suggest_marker(CONF_DEMAND_MONTH_MAX_SENSOR, current): SENSOR_ONLY_SELECTOR,
        _suggest_marker(CONF_PEAK_TARIFF_SENSOR, current): BINARY_SENSOR_ENTITY_SELECTOR,
        _suggest_marker(CONF_WORKDAY_SENSOR, current): WORKDAY_SENSOR_SELECTOR,
        _suggest_marker(CONF_VOLTAGE, current): SENSOR_ENTITY_SELECTOR,
        # The main fuse. Clearable: no limit on the connection.
        _suggest_marker(CONF_MAIN_FUSE_AMPS, current): vol.All(
            vol.Coerce(float), vol.Range(min=1, max=250)
        ),
        _default_marker(CONF_CONNECTION_TYPE, current, CONNECTION_SINGLE): SelectSelector(
            SelectSelectorConfig(
                options=list(CONNECTION_FACTORS), mode=SelectSelectorMode.DROPDOWN,
                translation_key="connection_type",
            )
        ),
        _default_marker(CONF_MINIMAL_PEAK_WARNING, current, DEFAULT_MINIMAL_PEAK_WARNING): vol.All(vol.Coerce(float), vol.Range(min=0)),
        _default_marker(CONF_PEAK_HIGH_SAFETY, current, DEFAULT_PEAK_HIGH_SAFETY): vol.All(vol.Coerce(float), vol.Range(min=0)),
        _default_marker(CONF_PEAK_CRITICAL_SAFETY, current, DEFAULT_PEAK_CRITICAL_SAFETY): vol.All(vol.Coerce(float), vol.Range(min=0)),
        # Electricity prices (€/kWh) for the off_peak-mode breakeven decision:
        # selectable sensor/number entities (dynamic tariffs), read each cycle.
        # Unset ⇒ the built-in defaults.
        _suggest_marker(CONF_COST_PEAK, current): SENSOR_ENTITY_SELECTOR,
        _suggest_marker(CONF_COST_OFFPEAK, current): SENSOR_ENTITY_SELECTOR,
        # Export compensation per tariff period; a pre-0.5 entry's single
        # gain_export seeds both until the form is saved once.
        _suggest_marker(CONF_GAIN_PEAK, current, legacy_key=CONF_GAIN_EXPORT): SENSOR_ENTITY_SELECTOR,
        _suggest_marker(CONF_GAIN_OFFPEAK, current, legacy_key=CONF_GAIN_EXPORT): SENSOR_ENTITY_SELECTOR,
        # Opt-in per-cycle debug log to ems_debug.log (off by default).
        _default_marker(CONF_DEBUG_LOG, current, DEFAULT_DEBUG_LOG): bool,
        # Opt-in cycle recording to ems_cycles.jsonl, for the replay tests.
        _default_marker(CONF_RECORD_CYCLES, current, DEFAULT_RECORD_CYCLES): bool,
    })


def _appliance_schema(current: dict | None) -> vol.Schema:
    """Schema for the appliance subentry create (current=None) / reconfigure forms."""
    return vol.Schema({
        _prefill_marker(CONF_NAME, current, required=True, edit_default="Appliance"): str,
        _prefill_marker(CONF_ENTITY_ID, current, required=True): SWITCH_ENTITY_SELECTOR,
        _default_marker(CONF_PRIORITY, current, DEFAULT_PRIORITY, required=True): vol.All(int, vol.Range(0, 100)),
        # The "ampere to use" number entity of an appliance that can be
        # throttled; its own min/max become the appliance's amp limits (see
        # control.build_appliance_inputs). Optional and clearable: an on/off
        # appliance has none and states its current below instead. One of the
        # two is required (checked in the flow, see _amps_error).
        _suggest_marker(CONF_FIXED_AMPS, current): NUMBER_ENTITY_SELECTOR,
        _suggest_marker(CONF_FIXED_CURRENT, current): vol.All(
            vol.Coerce(float), vol.Range(min=0.1, max=100)
        ),
        _default_marker(CONF_FIXED_AMPS_HYSTERESIS_SECONDS, current, DEFAULT_FIXED_AMPS_HYSTERESIS_SECONDS): vol.All(int, vol.Range(min=0)),
        _suggest_marker(CONF_POWER_SENSOR, current): SENSOR_ENTITY_SELECTOR,
        _suggest_marker(CONF_PARTIAL_MIN_EXCESS_AMPS, current): vol.All(vol.Coerce(float), vol.Range(min=0)),
        _default_marker(CONF_OFF_PEAK_FULL_BY_DAY, current, False): bool,
        _default_marker(CONF_IDLE_OFF_AT_PEAK, current, True): bool,
        _suggest_marker(CONF_CONNECTED_SENSOR, current): BINARY_SENSOR_ENTITY_SELECTOR,
        # EV charger: the car's SoC sensor (%). Optional and clearable; setting
        # it is what turns on the force-charge-below-SoC feature (the threshold
        # itself is a number entity, not a form field).
        _suggest_marker(CONF_EV_SOC_SENSOR, current): SENSOR_ENTITY_SELECTOR,
        # Which car is plugged in (a charger that serves several cars).
        _suggest_marker(CONF_EV_CAR_SENSOR, current): CAR_ENTITY_SELECTOR,
        # Itself a battery (a charger without a car SoC sensor): the home
        # battery never discharges for it.
        _default_marker(CONF_IS_BATTERY, current, False): bool,
        # Hysteresis
        _default_marker(CONF_HYSTERESIS_ON_OFF_SECONDS, current, DEFAULT_HYSTERESIS): vol.All(int, vol.Range(min=0)),
        _default_marker(CONF_AVERAGING_WINDOW, current, DEFAULT_AVERAGING): vol.All(int, vol.Range(min=30)),
    })


# ---------------------------------------------------------------------------
# Sections
#
# The forms are long, so the fields that are rarely touched are folded away in
# sections. Only the form knows about them: what is stored stays one flat dict.
# What a form checks itself (the name, a setpoint or a current) stays outside
# them, so its error is never in a folded section.
# ---------------------------------------------------------------------------
_GLOBAL_SECTIONS = {
    "peak": (
        CONF_DEMAND_POWER_CURRENT_PEAK_SENSOR, CONF_DEMAND_POWER_CONSUMED_SENSOR,
        CONF_DEMAND_MONTH_MAX_SENSOR, CONF_MAIN_FUSE_AMPS, CONF_CONNECTION_TYPE,
        CONF_MINIMAL_PEAK_WARNING, CONF_PEAK_HIGH_SAFETY, CONF_PEAK_CRITICAL_SAFETY,
    ),
    "prices": (
        CONF_PEAK_TARIFF_SENSOR, CONF_WORKDAY_SENSOR,
        CONF_COST_PEAK, CONF_COST_OFFPEAK, CONF_GAIN_PEAK, CONF_GAIN_OFFPEAK,
    ),
    "advanced": (CONF_VOLTAGE, CONF_DEBUG_LOG, CONF_RECORD_CYCLES),
}
_APPLIANCE_SECTIONS = {
    "behaviour": (
        CONF_PARTIAL_MIN_EXCESS_AMPS, CONF_OFF_PEAK_FULL_BY_DAY, CONF_IDLE_OFF_AT_PEAK,
    ),
    "connection": (
        CONF_CONNECTED_SENSOR, CONF_EV_SOC_SENSOR, CONF_EV_CAR_SENSOR, CONF_IS_BATTERY,
    ),
    "timing": (
        CONF_FIXED_AMPS_HYSTERESIS_SECONDS, CONF_HYSTERESIS_ON_OFF_SECONDS,
        CONF_AVERAGING_WINDOW,
    ),
}
_BATTERY_SECTIONS = {
    "control": (
        CONF_BATTERY_POWER_ENTITY, CONF_BATTERY_DIRECTION_ENTITY,
        # The option names: only when the selects are known already.
        CONF_BATTERY_DIRECTION_CHARGE, CONF_BATTERY_DIRECTION_DISCHARGE,
        CONF_BATTERY_CONTROL_ENTITY, CONF_BATTERY_CONTROL_OPTION,
        CONF_BATTERY_RELEASE_OPTION, CONF_BATTERY_SETPOINT_SCALE,
        CONF_BATTERY_INVERT_SETPOINT, CONF_BATTERY_INVERT_SENSOR,
        CONF_BATTERY_READBACK_SENSOR, CONF_BATTERY_INVERT_READBACK,
    ),
    "limits": (
        CONF_BATTERY_CAPACITY_KWH, CONF_BATTERY_MAX_CHARGE_W, CONF_BATTERY_MAX_DISCHARGE_W,
        CONF_BATTERY_FLOOR_SOC, CONF_BATTERY_FULL_SOC, CONF_BATTERY_MIN_DISCHARGE_W,
    ),
    "cost": (
        CONF_BATTERY_EFFICIENCY, CONF_BATTERY_CHARGE_ENERGY_SENSOR,
        CONF_BATTERY_DISCHARGE_ENERGY_SENSOR, CONF_BATTERY_CYCLE_COST,
    ),
}


def _sectioned(schema: vol.Schema, sections: dict[str, tuple]) -> vol.Schema:
    """The flat ``schema`` as a form: the loose fields, then the sections.

    A section starts folded, unless a required field in it has no value yet.
    """
    markers = {str(marker): marker for marker in schema.schema}
    inside = {key for keys in sections.values() for key in keys}
    fields: dict = {
        marker: value for marker, value in schema.schema.items() if str(marker) not in inside
    }
    for name, keys in sections.items():
        part = {markers[key]: schema.schema[markers[key]] for key in keys if key in markers}
        to_fill = any(
            isinstance(marker, vol.Required) and marker.default is vol.UNDEFINED
            for marker in part
        )
        fields[vol.Required(name)] = section(vol.Schema(part), {"collapsed": not to_fill})
    return vol.Schema(fields)


def _flat(user_input: dict[str, Any], sections: dict[str, tuple]) -> dict[str, Any]:
    """What a sectioned form sends back, as the flat dict that is stored."""
    out = {key: value for key, value in user_input.items() if key not in sections}
    for name in sections:
        out.update(user_input.get(name) or {})
    return out


class SolarApplianceConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Energy Management System."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the config flow."""
        self._data: dict[str, Any] = {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Handle the initial step."""
        if self._async_current_entries():
            return self.async_abort(reason="already_configured")

        errors: dict[str, str] = {}

        if user_input is not None:
            if not errors:
                self._data.update(_flat(user_input, _GLOBAL_SECTIONS))
                return self.async_create_entry(
                    title="Energy Management System",
                    data=self._data,
                )

        return self.async_show_form(
            step_id="user", data_schema=_sectioned(_global_schema(None), _GLOBAL_SECTIONS),
            errors=errors
        )


    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: config_entries.ConfigEntry
    ) -> dict[str, type]:
        """Return supported subentry types."""
        return {
            SUBENTRY_TYPE_APPLIANCE: OptionsFlowHandler,
            SUBENTRY_TYPE_BATTERY: BatteryFlowHandler,
        }

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> SolarApplianceOptionsFlow:
        """Get the options flow handler."""
        return SolarApplianceOptionsFlow()


class SolarApplianceOptionsFlow(OptionsFlow):
    """Handle options flow for the main integration."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Handle options flow init."""
        # Load current data on first entry into options
        if not hasattr(self, "data") or not self.data:
            self.data = dict(self.config_entry.data)

        return await self.async_step_user(user_input)

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Handle main options editing."""
        errors: dict[str, str] = {}

        if user_input is not None:
            user_input = _flat(user_input, _GLOBAL_SECTIONS)
            if not errors:
                self.data.update(user_input)
                # Optional entity fields (suggested_value markers) are omitted
                # from user_input when the user clears them. Drop any that were
                # left empty so they can actually be removed — e.g. clearing the
                # demand sensors disables the quarterly-demand feature.
                for key in (
                    LEGACY_CONF_HOUSE_LOAD,
                    LEGACY_CONF_PEAK_AIM_SAFETY,
                    LEGACY_CONF_PEAK_SHED_SAFETY,
                    CONF_DEMAND_POWER_CURRENT_PEAK_SENSOR,
                    CONF_DEMAND_POWER_CONSUMED_SENSOR,
                    CONF_DEMAND_MONTH_MAX_SENSOR,
                    CONF_PEAK_TARIFF_SENSOR,
    CONF_WORKDAY_SENSOR,
                    CONF_VOLTAGE,
                    CONF_MAIN_FUSE_AMPS,
                    LEGACY_CONF_CONNECTION_LIMIT_KW,
                    CONF_COST_PEAK,
                    CONF_COST_OFFPEAK,
                    CONF_GAIN_PEAK,
                    CONF_GAIN_OFFPEAK,
                ):
                    if key not in user_input:
                        self.data.pop(key, None)
                # The per-period export prices now carry the value (seeded
                # from it in the form), so the legacy single key is retired.
                self.data.pop(CONF_GAIN_EXPORT, None)
                self.hass.config_entries.async_update_entry(
                    self.config_entry, data=self.data
                )
                # Preserve entry.options — returning {} here would wipe the
                # persisted auto-switching state and runtime-mode fallback map.
                return self.async_create_entry(data=dict(self.config_entry.options))

        return self.async_show_form(
            step_id="user",
            data_schema=_sectioned(_global_schema(self.data), _GLOBAL_SECTIONS),
            errors=errors
        )

# ---------------------------------------------------------------------------
# Appliance Subentry Flow (Add / Edit / Remove)
# ---------------------------------------------------------------------------
def _amps_error(user_input: dict[str, Any]) -> str | None:
    """Error key when the form names neither a setpoint entity nor a current.

    EMS must know what an appliance draws: from the setpoint entity's range,
    or from the fixed current of an appliance that is only switched.
    """
    if user_input.get(CONF_FIXED_AMPS) or user_input.get(CONF_FIXED_CURRENT):
        return None
    return "setpoint_or_current"


class OptionsFlowHandler(ConfigSubentryFlow):
    """Handle appliance subentries (create, reconfigure, remove)."""

    def __init__(self) -> None:
        """Initialize the subentry flow."""
        super().__init__()
        self._data: dict[str, Any] = {}
        self._subentry_id: str | None = None

    def _existing_names(self, exclude_subentry_id: str | None = None) -> set[str]:
        """Names of the already-configured appliances (lowercased)."""
        entry = self._get_entry()
        return {
            str(se.data.get(CONF_NAME, "")).strip().lower()
            for se in entry.subentries.values()
            if se.subentry_type == SUBENTRY_TYPE_APPLIANCE
            and se.subentry_id != exclude_subentry_id
        }

    # ---------------------- Create new appliance ----------------------
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Handle creation of a new appliance."""
        errors: dict[str, str] = {}

        if user_input is not None:
            user_input = _flat(user_input, _APPLIANCE_SECTIONS)
            # Names must be unique: entities, logs and the UI all identify
            # appliances by name.
            if str(user_input.get(CONF_NAME, "")).strip().lower() in self._existing_names():
                errors[CONF_NAME] = "duplicate_name"
            if (amps_error := _amps_error(user_input)) is not None:
                errors["base"] = amps_error
            if not errors:
                self._data.update(user_input)
                title = self._data.get(CONF_NAME, "Appliance")
                return self.async_create_entry(
                    title=title,
                    data=self._data,
                )

        return self.async_show_form(
            step_id="user",
            # After an error: what was filled in, also in a folded section.
            data_schema=_sectioned(_appliance_schema(user_input), _APPLIANCE_SECTIONS),
            errors=errors,
        )

    # ---------------------- Reconfigure existing ----------------------
    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Start reconfiguration."""
        try:
            subentry = self._get_reconfigure_subentry()
        except Exception:  # entered without a valid subentry context
            return self.async_abort(reason="reconfigure_not_supported")

        self._data = dict(subentry.data)
        self._subentry_id = subentry.subentry_id

        return await self.async_step_reconfigure_basic(user_input)

    async def async_step_reconfigure_basic(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Show form and handle update for reconfigure."""
        errors: dict[str, str] = {}

        if user_input is not None:
            user_input = _flat(user_input, _APPLIANCE_SECTIONS)
            # A rename must not collide with another appliance's name.
            new_name = str(user_input.get(CONF_NAME, "")).strip().lower()
            if new_name in self._existing_names(exclude_subentry_id=self._subentry_id):
                return self.async_show_form(
                    step_id="reconfigure_basic",
                    # As it was filled in: a field that was cleared stays so.
                    data_schema=_sectioned(_appliance_schema(user_input), _APPLIANCE_SECTIONS),
                    errors={CONF_NAME: "duplicate_name"},
                )
            if (amps_error := _amps_error(user_input)) is not None:
                return self.async_show_form(
                    step_id="reconfigure_basic",
                    # As it was filled in: a field that was cleared stays so.
                    data_schema=_sectioned(_appliance_schema(user_input), _APPLIANCE_SECTIONS),
                    errors={"base": amps_error},
                )
            self._data.update(user_input)
            # Optional entity fields are omitted from user_input when the user
            # clears them. Drop any that were left empty so they can be removed.
            for key in (
                CONF_FIXED_AMPS,
                CONF_FIXED_CURRENT,
                CONF_POWER_SENSOR,
                CONF_PARTIAL_MIN_EXCESS_AMPS,
                CONF_CONNECTED_SENSOR,
                CONF_EV_SOC_SENSOR,
                CONF_EV_CAR_SENSOR,
            ):
                if key not in user_input:
                    self._data.pop(key, None)
            title = self._data.get(CONF_NAME, "Appliance")

            try:
                return self.async_update_and_abort(
                    self._get_entry(),
                    self._get_reconfigure_subentry(),
                    title=title,
                    data=self._data,
                )
            except (AttributeError, TypeError):
                _LOGGER.warning("async_update_and_abort not available, using fallback")
                try:
                    entry = self.hass.config_entries.async_get_entry(self.handler)
                    if entry and hasattr(self.hass.config_entries, "async_update_subentry"):
                        subentry_id = self._subentry_id
                        if subentry_id and subentry_id in getattr(entry, "subentries", {}):
                            self.hass.config_entries.async_update_subentry(
                                entry, entry.subentries[subentry_id],
                                data=self._data, title=title
                            )
                            return self.async_abort(reason="reconfigure_successful")
                except Exception as err:
                    _LOGGER.exception("Failed to update subentry: %s", err)

            return self.async_abort(reason="reconfigure_not_supported")

        return self.async_show_form(
            step_id="reconfigure_basic",
            data_schema=_sectioned(_appliance_schema(self._data), _APPLIANCE_SECTIONS),
            errors=errors,
        )

    # ---------------------- Remove appliance ----------------------
    async def async_step_remove(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Handle removal of an appliance subentry."""
        try:
            subentry = self._get_reconfigure_subentry()
        except Exception:  # entered without a valid subentry context
            return self.async_abort(reason="remove_failed")

        if user_input is None:
            name = subentry.data.get(CONF_NAME, "this appliance")
            return self.async_show_form(
                step_id="remove",
                data_schema=vol.Schema({}),
                description_placeholders={"name": name},
            )

        # Confirmed: actually REMOVE the subentry (updating it to empty data
        # would leave a ghost appliance with no name behind).
        try:
            self.hass.config_entries.async_remove_subentry(
                self._get_entry(), subentry.subentry_id
            )
            return self.async_abort(reason="subentry_removed")
        except Exception as err:
            _LOGGER.exception("Failed to remove subentry: %s", err)
        return self.async_abort(reason="remove_failed")

# ---------------------------------------------------------------------------
# Home battery
# ---------------------------------------------------------------------------
from .ems_core.battery import (  # noqa: E402
    DEFAULT_FLOOR_SOC, DEFAULT_FULL_SOC, DEFAULT_EFFICIENCY, DEFAULT_CYCLE_COST,
    DEFAULT_MIN_DISCHARGE_W,
)

from . import battery_presets  # noqa: E402

# Optional fields that are dropped from the stored data when cleared.
_BATTERY_CLEARABLE = (
    CONF_BATTERY_SETPOINT_SCALE,
    CONF_BATTERY_DISCHARGE_POWER_SENSOR,
    CONF_BATTERY_DIRECTION_ENTITY,
    CONF_BATTERY_CONTROL_ENTITY,
    CONF_BATTERY_READBACK_SENSOR,
    CONF_BATTERY_CHARGE_ENERGY_SENSOR,
    CONF_BATTERY_DISCHARGE_ENERGY_SENSOR,
    CONF_BATTERY_CAPACITY_KWH,
    CONF_BATTERY_MAX_CHARGE_W,
    CONF_BATTERY_MAX_DISCHARGE_W,
)
# The option names that go with the two select entities.
_BATTERY_OPTION_KEYS = {
    CONF_BATTERY_DIRECTION_ENTITY: (
        CONF_BATTERY_DIRECTION_CHARGE, CONF_BATTERY_DIRECTION_DISCHARGE,
    ),
    CONF_BATTERY_CONTROL_ENTITY: (CONF_BATTERY_CONTROL_OPTION, CONF_BATTERY_RELEASE_OPTION),
}
# Option names that may be left empty.
_BATTERY_OPTIONAL_OPTIONS = (CONF_BATTERY_RELEASE_OPTION,)


def _battery_schema(current: dict | None) -> vol.Schema:
    """Schema for the battery subentry create (current=None) / reconfigure forms."""
    return vol.Schema({
        _prefill_marker(CONF_NAME, current, required=True, edit_default="Battery"): str,
        _default_marker(CONF_PRIORITY, current, DEFAULT_PRIORITY, required=True): vol.All(
            int, vol.Range(0, 100)
        ),
        _prefill_marker(CONF_BATTERY_SOC_SENSOR, current, required=True): SENSOR_ENTITY_SELECTOR,
        _prefill_marker(
            CONF_BATTERY_CHARGE_POWER_SENSOR, current, required=True
        ): SENSOR_ENTITY_SELECTOR,
        _suggest_marker(CONF_BATTERY_DISCHARGE_POWER_SENSOR, current): SENSOR_ENTITY_SELECTOR,
        _prefill_marker(CONF_BATTERY_POWER_ENTITY, current, required=True): NUMBER_ENTITY_SELECTOR,
        _suggest_marker(CONF_BATTERY_DIRECTION_ENTITY, current): SELECT_ENTITY_SELECTOR,
        _suggest_marker(CONF_BATTERY_CONTROL_ENTITY, current): SELECT_ENTITY_SELECTOR,
        _suggest_marker(CONF_BATTERY_CAPACITY_KWH, current): vol.All(
            vol.Coerce(float), vol.Range(min=0.1, max=1000)
        ),
        _suggest_marker(CONF_BATTERY_MAX_CHARGE_W, current): vol.All(
            vol.Coerce(float), vol.Range(min=1, max=100000)
        ),
        _suggest_marker(CONF_BATTERY_MAX_DISCHARGE_W, current): vol.All(
            vol.Coerce(float), vol.Range(min=1, max=100000)
        ),
        _default_marker(CONF_BATTERY_FLOOR_SOC, current, DEFAULT_FLOOR_SOC): vol.All(
            vol.Coerce(float), vol.Range(min=0, max=90)
        ),
        _default_marker(CONF_BATTERY_FULL_SOC, current, DEFAULT_FULL_SOC): vol.All(
            vol.Coerce(float), vol.Range(min=10, max=100)
        ),
        # What a stored kWh costs (see ems_core.battery._worth).
        _default_marker(
            CONF_BATTERY_EFFICIENCY, current, DEFAULT_EFFICIENCY * 100
        ): vol.All(vol.Coerce(float), vol.Range(min=50, max=100)),
        # The device's own counters: the efficiency is then learnt from them.
        _suggest_marker(CONF_BATTERY_CHARGE_ENERGY_SENSOR, current): SENSOR_ENTITY_SELECTOR,
        _suggest_marker(CONF_BATTERY_DISCHARGE_ENERGY_SENSOR, current): SENSOR_ENTITY_SELECTOR,
        _default_marker(CONF_BATTERY_CYCLE_COST, current, DEFAULT_CYCLE_COST): vol.All(
            vol.Coerce(float), vol.Range(min=0, max=10)
        ),
        _default_marker(
            CONF_BATTERY_MIN_DISCHARGE_W, current, DEFAULT_MIN_DISCHARGE_W
        ): vol.All(vol.Coerce(float), vol.Range(min=0, max=10000)),
        # A setpoint or sensor that is not in watts, or the other way round.
        _suggest_marker(CONF_BATTERY_SETPOINT_SCALE, current): vol.All(
            vol.Coerce(float), vol.Range(min=0.001, max=100000)
        ),
        _default_marker(CONF_BATTERY_INVERT_SETPOINT, current, False): bool,
        _default_marker(CONF_BATTERY_INVERT_SENSOR, current, False): bool,
        # What the device itself holds as its setpoint (see ems_core.battery._gate).
        _suggest_marker(CONF_BATTERY_READBACK_SENSOR, current): SENSOR_ENTITY_SELECTOR,
        _default_marker(CONF_BATTERY_INVERT_READBACK, current, False): bool,
    })


class BatteryFlowHandler(ConfigSubentryFlow):
    """Add or reconfigure the home battery.

    Two steps: the entities and limits, then, where the battery has a
    direction or an operating-mode select, which of that select's options
    means what. The second step reads the options from the entity itself.
    When reconfiguring, the selects are known, so the options are asked in
    the first form; the second comes only for a select that was changed.
    """

    def __init__(self) -> None:
        super().__init__()
        self._data: dict[str, Any] = {}
        self._reconfigure = False
        # A preset's choice, and what it filled in for the form.
        self._preset: str | None = None
        self._prefill: dict[str, Any] | None = None
        self._missing: list[str] = []

    def _has_battery(self) -> bool:
        return any(
            se.subentry_type == SUBENTRY_TYPE_BATTERY
            for se in self._get_entry().subentries.values()
        )

    def _entity_options(self, entity_id: str | None) -> list[str]:
        state = self.hass.states.get(entity_id) if entity_id else None
        options = state.attributes.get("options") if state is not None else None
        return [str(o) for o in options] if options else []

    def _options_to_ask(self, before: dict[str, Any]) -> bool:
        """Whether a select was changed, or a needed option of one is not set."""
        for entity_key, option_keys in _BATTERY_OPTION_KEYS.items():
            entity_id = self._data.get(entity_key)
            if not entity_id:
                continue
            if entity_id != before.get(entity_key):
                return True
            if any(
                self._data.get(key) is None
                for key in option_keys if key not in _BATTERY_OPTIONAL_OPTIONS
            ):
                return True
        return False

    def _device_schema(self) -> vol.Schema | None:
        """The form for the option names, or None when there is nothing to ask."""
        fields: dict = {}
        for entity_key, option_keys in _BATTERY_OPTION_KEYS.items():
            entity_id = self._data.get(entity_key)
            if not entity_id:
                continue
            options = self._entity_options(entity_id)
            selector = (
                SelectSelector(SelectSelectorConfig(
                    options=options, mode=SelectSelectorMode.DROPDOWN,
                )) if options else str
            )
            for key in option_keys:
                current = self._data.get(key)
                if current is None and self._prefill:
                    current = self._prefill.get(key)
                known = current is not None and (not options or current in options)
                if key in _BATTERY_OPTIONAL_OPTIONS:
                    # Clearable: a suggestion, not a default.
                    fields[vol.Optional(
                        key, description={"suggested_value": current if known else None}
                    )] = selector
                elif known:
                    fields[vol.Required(key, default=current)] = selector
                else:
                    fields[vol.Required(key)] = selector
        return vol.Schema(fields) if fields else None

    def _store(self, user_input: dict[str, Any]) -> None:
        self._data.update(user_input)
        for key in _BATTERY_CLEARABLE:
            if key not in user_input:
                self._data.pop(key, None)
        for key in _BATTERY_OPTIONAL_OPTIONS:
            if key not in user_input:
                self._data.pop(key, None)
        # Option names of a select that is no longer configured go with it.
        for entity_key, option_keys in _BATTERY_OPTION_KEYS.items():
            if not self._data.get(entity_key):
                for key in option_keys:
                    self._data.pop(key, None)

    def _finish(self) -> SubentryFlowResult:
        title = self._data.get(CONF_NAME, "Battery")
        if self._reconfigure:
            return self.async_update_and_abort(
                self._get_entry(), self._get_reconfigure_subentry(),
                title=title, data=self._data,
            )
        return self.async_create_entry(title=title, data=self._data)

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Which battery: a known one (a preset), or set up by hand."""
        if self._has_battery():
            return self.async_abort(reason="single_battery")
        if user_input is not None:
            self._preset = user_input["preset"]
            if self._preset == battery_presets.PRESET_MANUAL:
                return await self.async_step_entities()
            return await self.async_step_preset()
        return self.async_show_form(step_id="user", data_schema=vol.Schema({
            vol.Required("preset", default=battery_presets.PRESET_MANUAL): SelectSelector(
                SelectSelectorConfig(
                    options=[battery_presets.PRESET_MANUAL, *battery_presets.PRESETS],
                    mode=SelectSelectorMode.LIST, translation_key="battery_preset",
                )
            ),
        }))

    async def async_step_preset(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """The battery's device: its entities fill in the next form."""
        integration = battery_presets.PRESETS[self._preset]["integration"]
        if user_input is not None:
            self._prefill, self._missing = battery_presets.resolve(
                self.hass, self._preset, user_input["device"]
            )
            return await self.async_step_entities()
        return self.async_show_form(step_id="preset", data_schema=vol.Schema({
            vol.Required("device"): DeviceSelector(DeviceSelectorConfig(integration=integration)),
        }))

    async def async_step_entities(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """The battery's entities and limits."""
        if user_input is not None:
            self._store(_flat(user_input, _BATTERY_SECTIONS))
            return await self.async_step_device()
        return self.async_show_form(
            step_id="entities",
            data_schema=_sectioned(_battery_schema(
                {CONF_NAME: "Battery", **self._prefill} if self._prefill else None
            ), _BATTERY_SECTIONS),
            description_placeholders={
                "missing": ", ".join(self._missing) if self._missing else "-",
            },
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        self._reconfigure = True
        if user_input is None and not self._data:
            self._data = dict(self._get_reconfigure_subentry().data)
        if user_input is not None:
            before = dict(self._data)
            self._store(_flat(user_input, _BATTERY_SECTIONS))
            if not self._options_to_ask(before):
                return self._finish()
            return await self.async_step_device()
        schema = _battery_schema(self._data)
        if (options := self._device_schema()) is not None:
            schema = schema.extend(options.schema)
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_sectioned(schema, _BATTERY_SECTIONS),
        )

    async def async_step_device(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Which option of the battery's own selects means what."""
        if user_input is not None:
            self._data.update(user_input)
            for key in _BATTERY_OPTIONAL_OPTIONS:
                if key not in user_input:
                    self._data.pop(key, None)
            return self._finish()
        schema = self._device_schema()
        if schema is None:
            return self._finish()
        return self.async_show_form(step_id="device", data_schema=schema)
