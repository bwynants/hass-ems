"""Select platform for runtime mode changes (persistent)."""
from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from .const import (
    DOMAIN, CONF_RUNTIME_MODE, CONF_RUNTIME_MODES, CONF_NAME,
    CONF_BATTERY_ROOM_FOR_SUN, CONF_BATTERY_OFFPEAK_DISCHARGE, MODE_UNMANAGED,
    get_appliances, get_battery,
)
from . import ems_core
from .ems_core import battery, charge_once
from .entity import EMSApplianceEntity
from .coordinator import SolarApplianceCoordinator

async def async_setup_entry(hass, entry: ConfigEntry, async_add_entities):
    coordinator: SolarApplianceCoordinator = hass.data[DOMAIN][entry.entry_id]
    # One call per appliance: config_subentry_id is per-call, and it is what
    # makes both the appliance device and this entity belong to the subentry.
    for app in get_appliances(entry):
        entities = [
            SolarApplianceModeSelect(coordinator, app),
            ChargeOnceSelect(coordinator, app),
        ]
        async_add_entities(entities, config_subentry_id=app["subentry_id"])
    batt = get_battery(entry)
    if batt is not None:
        async_add_entities(
            [
                BatteryModeSelect(coordinator, batt),
                ChargeOnceSelect(coordinator, batt),
                BatteryRoomForSunSelect(coordinator, batt),
                BatteryOffpeakDischargeSelect(coordinator, batt),
            ],
            config_subentry_id=batt["subentry_id"],
        )


class SolarApplianceModeSelect(EMSApplianceEntity, SelectEntity):
    """Persistent mode selector for each appliance."""

    # The appliance device carries the user-provided name, so the entity name is
    # just the translated "Mode" suffix; the same key translates the options.
    _attr_translation_key = "appliance_mode"

    def __init__(self, coordinator: SolarApplianceCoordinator, appliance):
        super().__init__(coordinator)
        self.appliance = appliance
        # The config subentry id: the stable identity for uniqueness/persistence.
        self._appliance_id = appliance["subentry_id"]
        self._attr_unique_id = f"{DOMAIN}_{self._appliance_id}_mode"
        self._appliance_name = appliance[CONF_NAME]

    @property
    def options(self) -> list[str]:
        """The modes on offer; ``off_peak`` only with a cheap tariff period."""
        return ems_core.modes_for(self.coordinator.dual_tariff)

    @property
    def current_option(self) -> str:
        """The mode the appliance is run in."""
        return self.coordinator.appliance_mode(self._appliance_id)

    async def async_select_option(self, option: str) -> None:
        """Change mode and save persistently."""
        if option not in self.options:
            return
        # A mode chosen by hand stands: a one-off charge that is waiting or
        # running is dropped.
        if option != self.current_option:
            self.coordinator.cancel_charge_once(self._appliance_id, "mode chosen by hand")

        # Persist to the subentry when available
        if await self.coordinator.async_set_appliance_persistent_setting(
            self._appliance_id,
            CONF_RUNTIME_MODE,
            option,
            title=self._appliance_name,
        ):
            return

        # If subentry update isn't available or failed, fall back to options to avoid losing user change
        entry = self.coordinator.config_entry
        options = dict(entry.options)
        runtime_modes = dict(options.get(CONF_RUNTIME_MODES, {}))
        runtime_modes[self._appliance_id] = option
        options[CONF_RUNTIME_MODES] = runtime_modes
        # Suppress the reload the update listener would otherwise do: a mode
        # change is applied live via async_refresh, so a full rebuild would only
        # reset coordinator state for no reason (mirrors the coordinator's own
        # options writes).
        self.coordinator.live_update(
            lambda: self.hass.config_entries.async_update_entry(entry, options=options)
        )
        await self.coordinator.async_refresh()


class ChargeOnceSelect(EMSApplianceEntity, SelectEntity):
    """A one-off charge on grid power: off, now, or at the next off-peak period.

    The mode is left as it is: while the charge runs the appliance is driven
    as *Always on*, and the select goes back to ``off`` by itself when the
    charge is done (see ``ems_core.charge_once``). The choice is runtime
    state, kept by the coordinator across restarts.
    """

    _attr_translation_key = "charge_once"
    _attr_icon = "mdi:battery-charging-high"

    def __init__(self, coordinator: SolarApplianceCoordinator, appliance):
        super().__init__(coordinator)
        self._appliance_id = appliance["subentry_id"]
        self._appliance_name = appliance[CONF_NAME]
        self._attr_unique_id = f"{DOMAIN}_{self._appliance_id}_charge_once"

    @property
    def options(self) -> list[str]:
        """The choices on offer; ``next_off_peak`` only with a cheap tariff period."""
        return self.coordinator.charge_once_choices(self._appliance_id)

    @property
    def current_option(self) -> str:
        choice = self.coordinator.charge_once_state(self._appliance_id).choice
        return choice if choice in self.options else charge_once.OFF

    @property
    def extra_state_attributes(self) -> dict:
        """Where the charge stands: waiting, active or paused, and since when."""
        state = self.coordinator.charge_once_state(self._appliance_id)
        return {
            "phase": state.phase,
            "started_at": state.started_at.isoformat() if state.started_at else None,
        }

    async def async_select_option(self, option: str) -> None:
        if option not in self.options:
            return
        await self.coordinator.async_set_charge_once(self._appliance_id, option)
        self.async_write_ha_state()


class BatteryModeSelect(EMSApplianceEntity, SelectEntity):
    """The home battery's mode (see ``ems_core.battery``).

    The same modes as an appliance, less the ones that mean nothing for this
    battery: ``off_peak`` needs a cheap tariff period, ``partial_solar`` a
    minimum charge power. A new battery starts ``unmanaged``: EMS then only
    counts with it, and its status shows what EMS would do.
    """

    _attr_translation_key = "battery_mode"
    _attr_icon = "mdi:home-battery"

    def __init__(self, coordinator: SolarApplianceCoordinator, batt):
        super().__init__(coordinator)
        self._appliance_id = batt["subentry_id"]
        self._appliance_name = batt[CONF_NAME]
        self._attr_unique_id = f"{DOMAIN}_{self._appliance_id}_battery_mode"

    @property
    def _min_w(self) -> float:
        return float((self.coordinator.battery_data or {}).get("min_w") or 0.0)

    @property
    def options(self) -> list[str]:
        return battery.modes_for(self.coordinator.dual_tariff, self._min_w)

    @property
    def current_option(self) -> str:
        stored = self.coordinator.get_appliance_persistent_setting(
            self._appliance_id, CONF_RUNTIME_MODE, None, MODE_UNMANAGED
        )
        return battery.effective_mode(stored, self.coordinator.dual_tariff, self._min_w)

    async def async_select_option(self, option: str) -> None:
        if option not in self.options:
            return
        if option != self.current_option:
            self.coordinator.cancel_charge_once(self._appliance_id, "mode chosen by hand")
        await self.coordinator.async_set_appliance_persistent_setting(
            self._appliance_id, CONF_RUNTIME_MODE, option, title=self._appliance_name,
        )
        self.async_write_ha_state()


class BatteryRoomForSunSelect(EMSApplianceEntity, SelectEntity):
    """Whether the solar forecast limits how far the battery charges from the grid.

    It means something only in a mode that charges from the grid
    (``battery.GRID_CHARGE_MODES``). In any other the entity is hidden (by
    the integration, in the entity registry) and shown again when such a
    mode is chosen. Hidden by the user, it stays as the user left it.
    """

    _attr_translation_key = "battery_room_for_sun"
    _attr_icon = "mdi:weather-sunny-alert"
    _attr_options = list(battery.ROOM_CHOICES)

    def __init__(self, coordinator: SolarApplianceCoordinator, batt):
        super().__init__(coordinator)
        self._appliance_id = batt["subentry_id"]
        self._appliance_name = batt[CONF_NAME]
        self._attr_unique_id = f"{DOMAIN}_{self._appliance_id}_battery_room_for_sun"

    @property
    def current_option(self) -> str:
        value = self.coordinator.get_appliance_persistent_setting(
            self._appliance_id, CONF_BATTERY_ROOM_FOR_SUN, None, battery.ROOM_OFF
        )
        return value if value in battery.ROOM_CHOICES else battery.ROOM_OFF

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._sync_hidden()

    @callback
    def _handle_coordinator_update(self) -> None:
        # The mode is read each cycle: it changes from its select, and with
        # the tariff sensor (``off_peak`` needs one).
        self._sync_hidden()
        super()._handle_coordinator_update()

    @callback
    def _sync_hidden(self) -> None:
        """Hide the entity in a mode that does not charge from the grid."""
        entry = self.registry_entry
        if entry is None:
            return
        data = self.coordinator.battery_data or {}
        mode = data.get("mode") if data.get("uid") == self._appliance_id else None
        if mode is None:
            stored = self.coordinator.get_appliance_persistent_setting(
                self._appliance_id, CONF_RUNTIME_MODE, None, MODE_UNMANAGED
            )
            mode = battery.effective_mode(stored, self.coordinator.dual_tariff, 0.0)
        hide = not battery.charges_from_grid(mode)
        hider = er.RegistryEntryHider.INTEGRATION
        if hide and entry.hidden_by is None:
            er.async_get(self.hass).async_update_entity(self.entity_id, hidden_by=hider)
        elif not hide and entry.hidden_by == hider:
            er.async_get(self.hass).async_update_entity(self.entity_id, hidden_by=None)

    async def async_select_option(self, option: str) -> None:
        if option not in battery.ROOM_CHOICES:
            return
        await self.coordinator.async_set_appliance_persistent_setting(
            self._appliance_id, CONF_BATTERY_ROOM_FOR_SUN, option, title=self._appliance_name,
        )
        self.async_write_ha_state()


class BatteryOffpeakDischargeSelect(EMSApplianceEntity, SelectEntity):
    """When the battery discharges for the house.

    ``always`` in both tariff periods; ``smart`` in the cheap one only what
    tomorrow's sun is expected to put back; ``never`` only in the dear one
    (everything is kept for it); ``off`` in neither, so the battery is there
    for the quarter-hour peak alone. Without a peak tariff sensor there is
    no cheap period: only ``always`` and ``off`` are on offer.

    The key and the unique id are from when it was called "discharge in the
    off-peak period" and only ruled the cheap one.
    """

    _attr_translation_key = "battery_offpeak_discharge"
    _attr_icon = "mdi:battery-clock"

    def __init__(self, coordinator: SolarApplianceCoordinator, batt):
        super().__init__(coordinator)
        self._appliance_id = batt["subentry_id"]
        self._appliance_name = batt[CONF_NAME]
        self._attr_unique_id = f"{DOMAIN}_{self._appliance_id}_battery_offpeak_discharge"

    @property
    def options(self) -> list[str]:
        return battery.discharge_choices(self.coordinator.dual_tariff)

    @property
    def current_option(self) -> str:
        value = self.coordinator.get_appliance_persistent_setting(
            self._appliance_id, CONF_BATTERY_OFFPEAK_DISCHARGE, None, battery.OFFPEAK_ALWAYS
        )
        return battery.discharge_choice(value, self.coordinator.dual_tariff)

    async def async_select_option(self, option: str) -> None:
        if option not in self.options:
            return
        await self.coordinator.async_set_appliance_persistent_setting(
            self._appliance_id, CONF_BATTERY_OFFPEAK_DISCHARGE, option,
            title=self._appliance_name,
        )
        self.async_write_ha_state()
