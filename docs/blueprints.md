# Blueprints

## In short

- **Five ready-made automations** for things EMS leaves to you: passing on a peak announcement, warning about a problem, and three that set something for you (the battery by the solar forecast, a one-off charge on plugging in, a mode by the clock).
- **They are not installed with the integration.** Import each one once with its button below, then make as many automations from it as you need.
- **They use EMS's own entities**, and where they need something of yours (a solar forecast, the car's state of charge, the charger's connected sensor) you pick it.
- **Messages come in English or Dutch**, chosen per automation.
- **The "charge now" blueprint is gone.** EMS does this itself with [Charge once](modes.md#charge-once). An automation made from it keeps working, since Home Assistant keeps its own copy of an imported blueprint, but the blueprint can no longer be re-imported. Delete the automation, the blueprint and its Toggle helper once you have switched.

## Importing

Click a button below, or go to **Settings → Automations & scenes → Blueprints → Import blueprint** and paste the address of the file. After a new EMS release, **Re-import blueprint** in the blueprint's menu fetches the current version; automations made from it keep their settings.

The blueprints need Home Assistant 2026.8 or later, like EMS itself.

## Peak announcement

[![Import the peak announcement blueprint.](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fbwynants%2Fhass-ems%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fenergy_management_system%2Fpeak_announcement.yaml)

Sends a message when the [`Quarterly Demand Alert`](peak-protection.md#announcements) event entity fires. These are the moments EMS cannot remove a peak itself, so somebody has to switch something off.

| Announcement | Example message |
|---|---|
| High, Critical | *The house draws 5.2 kW. Switch off 1.4 kW to stay under the month peak of 4.60 kW.* |
| High, Critical, when the peak is already lost | *The month peak of 4.60 kW can no longer be kept this quarter. Every kW less still lowers the new peak.* |
| New month peak | *The month peak rose from 4.60 kW to 4.85 kW.* |
| Cleared (off by default) | *The quarter ended without a new month peak (4.60 kW).* |

| Setting | |
|---|---|
| Peak alert | The `Quarterly Demand Alert` event entity. It exists only when the demand sensors are configured |
| Announce | Which of the four to pass on |
| Notify | One or more notify entities: a phone, a group |
| Language of the message | English or Nederlands |
| Extra actions | Run after the notification, for example to speak the message. `title`, `message` and `alert` (the figures) are available as variables |

EMS announces each kind at most once per quarter hour, so the automation needs no rate limit of its own.

## Problem warning

[![Import the problem warning blueprint.](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fbwynants%2Fhass-ems%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fenergy_management_system%2Fproblem_warning.yaml)

Watches EMS's [problem sensors](diagnostics-and-repairs.md#repairs): an appliance's *Command not followed* and *Not consuming*, and *Grid sensors stale*. It warns when one stays on, repeats the warning while it lasts, and says when it is over. The message is the sensor's name, so give the sensors names you will recognise.

| Setting | |
|---|---|
| Problem sensors | One or more of EMS's problem sensors |
| Notify | One or more notify entities |
| Wait before warning | How long the problem must last first (default 2 minutes) |
| Repeat every | Minutes between repeats while it lasts (default 60; 0 = once) |
| Say when it is over | A closing message when the sensor goes off |
| Language of the message | English or Nederlands |
| Extra actions | Run with every message. `title`, `message`, `sensor` and `solved` are available |

A sensor that becomes unavailable (EMS reloading, Home Assistant restarting) ends the run without a closing message. If the problem is still there afterwards, the warning comes again after the wait.

## Battery discharge by the solar forecast

[![Import the battery discharge by the solar forecast blueprint.](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fbwynants%2Fhass-ems%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fenergy_management_system%2Fbattery_discharge_by_forecast.yaml)

Sets the battery's [*Discharge for the house*](battery.md#discharging-for-the-house-when) once a day from a solar forecast. In winter the battery is worth more as a reserve for the quarter-hour peak than for the little it would give the house; with enough sun to fill it again it should cover the evening.

| Setting | |
|---|---|
| Discharge for the house | The battery's select of that name |
| Solar forecast | A sensor in kWh for the day to decide on: tomorrow's production when checked in the evening, today's in the morning |
| Check at | Time of day (default 21:00) |
| Little sun below / Enough sun from | Under the first figure the "little sun" choice is set, from the second the "enough sun" choice. In between nothing changes, so a forecast near the line does not switch the battery from day to day |
| With little sun / With enough sun | The choices to set (default *off* and *always*) |
| Notify | Optional: told when the choice changes |

Nothing is written without a forecast reading, or for a choice the select does not offer (a single tariff has only *always* and *off*).

## Charge once when plugged in

[![Import the charge once when plugged in blueprint.](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fbwynants%2Fhass-ems%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fenergy_management_system%2Fcharge_once_on_plug_in.yaml)

Asks for a [one-off charge](modes.md#charge-once) when the car is plugged in, optionally only below a level.

| Setting | |
|---|---|
| Car connected | The charger's connected sensor |
| Charge once | The appliance's *Charge once* select |
| Charge | *In the next off-peak period* (default), *Now*, or *Now, with the home battery* |
| Car battery, Only below | Optional: only when the car reads under this level (default 50 %). Without a sensor every plug-in starts a charge |
| Wait after plugging in | Time for the car's sensors to catch up (default 2 minutes) |
| Notify | Optional: told when a charge is asked for |

A one-off charge that is already asked for is left alone. The level it charges to and the longest it lasts are the appliance's own *Charge once* settings.

## Mode by the clock

[![Import the mode by the clock blueprint.](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fbwynants%2Fhass-ems%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fenergy_management_system%2Fmode_schedule.yaml)

Puts an appliance or the home battery in one mode at a first time of day and in another at a second.

| Setting | |
|---|---|
| Mode | The *Mode* select of the appliance or the battery |
| First time, Mode from the first time | Default 08:00, *full_solar* |
| Second time, Mode from the second time | Default 22:00, *off_peak* |
| On | The days of the week |
| Only while these are on | Optional: entities that must all be on, such as a workday sensor or a helper to pause the schedule |

- A mode the select does not offer is not written.
- **Choosing a mode ends a one-off charge**, as choosing one by hand does. The mode is only written when it differs from the one in force.
- The mode is set at the two times only. A mode chosen by hand in between stands until the next one.
