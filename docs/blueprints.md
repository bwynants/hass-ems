# Blueprints

## In short

- **Three ready-made automations** for things EMS leaves to you: passing on a peak announcement, warning about a problem, and a "charge now" toggle that puts the mode back afterwards (superseded by the built-in [Charge once](modes.md#charge-once)).
- **They are not installed with the integration.** Import each one once with its button below, then make as many automations from it as you need.
- **They only use EMS's own entities**, so they work with any appliance and any notification target.
- **Messages come in English or Dutch**, chosen per automation.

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

## Charge now, then go back

[![Import the charge now blueprint.](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fbwynants%2Fhass-ems%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fenergy_management_system%2Fcharge_now.yaml)

> **EMS now does this itself.** Every appliance has a [Charge once](modes.md#charge-once) select that needs no helper and no automation, leaves the mode as it is, and can also wait for the off-peak period. This blueprint stays for one more release for automations already made from it, and will then be removed.

EMS never leaves *Always on* (`forced`) by itself, so a charger switched to it for one urgent charge stays there. This blueprint ties the mode to a toggle: on sets the appliance to *Always on*, and when the toggle goes off the appliance returns to its usual mode. [Peak protection](peak-protection.md) keeps applying the whole time.

First make a **Toggle** helper (Settings → Devices & services → Helpers) and put it on a dashboard.

| Setting | |
|---|---|
| Charge now toggle | The Toggle helper |
| Appliance mode | The appliance's `Mode` select |
| Mode afterwards | The mode to return to (default Off-peak) |
| Car battery, Stop at | Optional: the toggle goes off when the car reaches this state of charge (default 80 %) |
| Car connected | Optional: the toggle goes off when the car is unplugged |
| Stop after | The toggle goes off after this many hours (default 8; 0 = no limit) |

What to know:

- **The mode afterwards is fixed, not remembered.** It is the mode you choose here, whatever the appliance was in before. That keeps it right across a restart of Home Assistant.
- **A mode chosen by hand wins.** If you change the mode yourself while the toggle is on, the toggle goes off and your choice stays.
- **An unknown reading stops nothing.** A state of charge or a connected sensor that drops out does not end the charge; the time limit is the backstop.
- **After a restart the time limit counts again from zero**, so the charge can end later than set, never sooner.

For a car that must always be charged above a certain level, the appliance's own [*Force charge below*](modes.md#electric-cars-force-charge-below-a-level) does this without an automation.
