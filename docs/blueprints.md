# Blueprints

## In short

- **Two ready-made automations** for things EMS leaves to you: passing on a peak announcement, and warning about a problem.
- **They are not installed with the integration.** Import each one once with its button below, then make as many automations from it as you need.
- **They only use EMS's own entities**, so they work with any appliance and any notification target.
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
