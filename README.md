# Energy Management System

A Home Assistant custom integration (**EMS**) that switches and throttles household appliances on solar surplus, time-of-use tariffs and the quarter-hour capacity tariff.

## In short

- **Runs appliances on your own solar power**, in priority order, and sets the current of appliances that can be throttled, such as a car charger.
- **Protects the monthly peak** of the Belgian *capaciteitstarief*: it lowers an appliance's current as a quarter hour fills up and switches it off only as a last resort.
- **Five modes per appliance**: `partial_solar`, `full_solar`, `forced`, `off_peak` and `unmanaged`.
- **Drives a home battery**: it stores the sun for the house, keeps a reserve for the peak, and never charges another battery EMS manages (a car, for one) unless you ask for it.
- **Tells you why**: every appliance has a status that says why it is on or off, there is a dashboard card, and problems show up under Settings → Repairs.
- **Works on any entities**: a switch, a number for the current, and your meter's sensors. No device-specific support is needed.

## Features

- **Priority-based scheduling.** Appliances are served in priority order from the surplus.
- **Setpoint control.** An appliance's ampere setpoint follows the surplus between the setpoint entity's own minimum and maximum.
- **Hysteresis and averaging.** Switch delays, a start margin and a rolling average keep appliances from cycling on a passing cloud.
- **Peak protection.** Setpoints are scaled against the quarter-hour limit and its projection for the rest of the quarter; a Critical backstop sheds everything if needed.
- **Off-peak awareness.** `off_peak` appliances run freely in the cheap tariff period and on a worthwhile surplus otherwise.
- **Electric cars.** Force-charge a plugged-in car below a chosen state of charge, and get a warning when a car should be charging but is not.
- **Home battery.** Charged on the surplus in priority order with the appliances, discharged for the house, with a reserve that is kept for the quarter-hour peak and restored in the cheap tariff period. An optional solar forecast leaves room for tomorrow's sun.
- **Charge once.** One charge on grid power, now or at the next off-peak period, after which the appliance returns to its mode by itself.
- **Safe on bad data.** EMS waits for its sensors after a restart, holds appliances at their minimum when the meter disappears, and checks that its commands were carried out.

## Requirements

- Home Assistant 2026.8.0 or later.
- A sensor entity providing **solar production** in Watts (required).
- A sensor entity providing the **net grid power** in Watts, import positive / export negative (required).
- Optional: your meter's three demand sensors, for the peak protection.
- Optional: peak-tariff sensor (`on` during peak hours).

## Installation

<!-- ha-marketplace:exclude-start -->
[![Open your Home Assistant instance and show this repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=bwynants&repository=hass-ems&category=integration)

### Marketplace (Home Assistant 2026.11 or newer, recommended)

1. Click the badge above, or open **Settings → Marketplace → Add from link** (top right; the Marketplace needs a GitHub account connected for custom repositories).
2. Add `https://github.com/bwynants/hass-ems` with type **Integration**.
3. Install **Energy Management System** and restart Home Assistant.

### HACS (Home Assistant 2026.10 or older)

1. In HACS, open the overflow menu → **Custom repositories**.
2. Add `https://github.com/bwynants/hass-ems` with type **Integration**.
3. Install **Energy Management System** and restart Home Assistant.

### Manual installation

1. Copy the `custom_components/energy_management_system/` folder into your HA `config/custom_components/` directory (the folder name must match the integration domain):
   ```
   config/custom_components/energy_management_system/
   ```
2. Restart Home Assistant.
<!-- ha-marketplace:exclude-end -->

After installing, go to **Settings → Devices & Services → Add Integration** and search for **Energy Management System**.

## Getting started

1. Add the integration and select your **solar production** sensor and your net **grid power** sensor (import positive, export negative).
2. On the integration's page, **add an appliance**: its switch and the number entity that sets its current.
3. Pick the appliance's **mode** with its `Mode` select entity.
4. Add the **EMS** card to a dashboard to watch it work.
5. For the capacity tariff, add your meter's three **demand sensors** in the options.
6. With a home battery, **add home battery**: see [Home battery](docs/battery.md).

## Documentation

In two parts. **The basics** are what you need to set EMS up and live with it. **In depth** is how it decides, for when you want to know why it did something.

### The basics

| Page | What it covers |
|---|---|
| [Configuration](docs/configuration.md) | Every set-up field, adding appliances and a home battery |
| [Runtime modes](docs/modes.md) | What each mode does, the rules they share, force-charging a car, charge once |
| [Peak protection](docs/peak-protection.md) | The capacity tariff: limits, what happens as a quarter fills up, warnings |
| [Home battery](docs/battery.md) | Setting one up, the reserve, charging and discharging, its entities |
| [Entities](docs/entities.md) | Every entity EMS creates, per appliance and EMS-wide |
| [Dashboard card](docs/dashboard-card.md) | The built-in cards and their options: EMS, EMS flow, and six smaller ones |
| [Blueprints](docs/blueprints.md) | Ready-made automations: peak announcement, problem warning, battery by the solar forecast, charge once on plugging in, mode by the clock |
| [Diagnostics and repairs](docs/diagnostics-and-repairs.md) | The status sensor, the diagnostics download, repairs, the debug log |
| [Troubleshooting](docs/troubleshooting.md) | Symptoms and what to check |

### In depth

| Page | What it covers |
|---|---|
| [How the surplus is calculated](docs/advanced/surplus.md) | The signed budget, and an installation without a grid sensor |
| [Peak protection in depth](docs/advanced/peak-protection.md) | The two ceilings, how a setpoint is planned, shedding as late as possible, ramping back up, when High and Critical turn on |
| [Home battery in depth](docs/advanced/battery.md) | Taking over and giving back, what a stored kWh is worth, the learnt efficiency, the quarter-hour peak, the setpoint, the solar forecast |
| [Restarts and lost measurements](docs/advanced/restarts-and-lost-measurements.md) | Start-up, shutdown, and what happens when the meter stops reporting |
| [Development](docs/advanced/development.md) | Tests, replay scenarios, the checks on GitHub |

## License

[MIT](LICENSE).
