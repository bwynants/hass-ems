# Configuration

## In short

- **Set-up asks for your site's sensors.** Solar production and net grid power are required; three demand sensors turn on [peak protection](peak-protection.md).
- **Each appliance is added separately**, on the integration's page: a switch to control, a number entity for the ampere setpoint or a fixed current, and optional power, connection and car-battery sensors.
- **An appliance that can be throttled** gets its minimum and maximum amps from its setpoint entity; **one that can only be switched** gets a fixed current instead.
- **The surplus is signed.** Export is a positive budget and import a negative one; what the managed appliances already draw is added back. See [How the surplus is calculated](advanced/surplus.md).
- **Every setting can be changed later**, without removing the integration: the set-up in the integration's options, an appliance with **Reconfigure appliance**.

## Initial setup

**Settings → Devices & Services → Add Integration → Energy Management System.**

The two required sensors are at the top of the form. The rest is folded away in three sections: click one to open it.

| Field | Required | Description |
|---|---|---|
| `solar_production_sensor` | ✅ | Entity ID of your solar production sensor (W) |
| `grid_export_sensor` | ✅ | Entity ID of your net grid power sensor (W), **import positive / export negative**. The surplus is read from it: what is exported, plus what the managed appliances draw. |

**Peak protection**

| Field | Required | Description |
|---|---|---|
| `demand_power_current_peak_sensor` | ❌ | Sensor with the running average power over the current 15-min quarter (kW/W). Together with `demand_month_max_sensor` it enables the quarterly-demand feature |
| `demand_power_consumed_sensor` | ❌ | Current power-consumption sensor, used to project demand to the quarter's end |
| `demand_month_max_sensor` | ❌ | Sensor with the highest quarter-hour demand recorded this month. Needed for the quarterly-demand feature |
| `main_fuse_amps` | ❌ | The main fuse, in amps per phase: what the house may draw at any moment (default: empty, no limit). See [The connection's own limit](peak-protection.md#the-connections-own-limit) |
| `connection_type` | ❌ | How the house is connected: single-phase 230 V (default), three-phase 3 × 400 V + N, or three-phase 3 × 230 V without neutral. Only used with a main fuse |
| `minimal_peak_warning` | ❌ | Floor for the monthly peak, kW (default: `4`) — limits never drop below this |
| `peak_high_safety` | ❌ | kW below the monthly peak for the **High** limit (default: `0.4`). The one margin that sets how careful EMS is: appliances are steered and shed against a fixed 0.1 kW under this limit. |
| `peak_critical_safety` | ❌ | kW below the monthly peak for the **Critical** limit (default: `0.2`) |

**Tariff and prices**

| Field | Required | Description |
|---|---|---|
| `peak_tariff_sensor` | ❌ | Binary sensor — `on` during **peak**-tariff hours (off ⇒ off-peak). Leave it unset on a single tariff: the `off_peak` mode is then not offered, see [A single tariff](modes.md#a-single-tariff). An unavailable sensor keeps its last value for 15 minutes, then counts as peak. A change of period is acted on once it has been read for 30 seconds, so a sensor that flips for a moment during a restart or reload does not switch a night charge off |
| `workday_sensor` | ❌ | Binary sensor of Home Assistant's Workday integration — `on` on a working day. Tells the learned house load about public holidays and days off. Without it nothing changes |
| `cost_peak` | ❌ | Sensor/number entity with the import price during peak hours, €/kWh (unset: `0.40`) |
| `cost_offpeak` | ❌ | Sensor/number entity with the import price during off-peak hours, €/kWh (unset: `0.20`). Not used on a single tariff |
| `gain_peak` | ❌ | Sensor/number entity with the compensation per exported kWh during peak hours, €/kWh (unset: `0.10`). Read every cycle (dynamic tariffs work); with the two import prices it drives the `off_peak`-mode breakeven decision during peak hours |
| `gain_offpeak` | ❌ | Sensor/number entity with the compensation per exported kWh during off-peak hours, €/kWh (unset: `0.10`). Point it at the same entity as `gain_peak` when your contract pays a single injection price. Not used on a single tariff |

**Advanced**

| Field | Required | Description |
|---|---|---|
| `voltage` | ❌ | Sensor/number entity with the grid voltage, in volts (unset: `230`) |
| `debug_log` | ❌ | When enabled, writes the full per-cycle decision trace to `ems_debug.log` in the config dir (2 MB per file, with 3 older files kept). **Off by default** — opt-in, since it forces DEBUG logging and disk I/O |
| `record_cycles` | ❌ | When enabled, writes one JSON line per control cycle to `ems_cycles.jsonl` in the config dir, for turning a real quarter into a regression test (see [Development](advanced/development.md)). **Off by default** |

The demand and `peak_*` fields are explained in [Peak protection](peak-protection.md); the import prices and `gain_peak` drive the `off_peak` mode's breakeven, see [Runtime modes](modes.md). With a home battery all four prices decide [what a stored kWh is worth](advanced/battery.md#what-a-stored-kwh-is-worth).

## Adding appliances

After setup, use **Add appliance** on the integration's page to add appliances one at a time. What every appliance needs is at the top of the form; the rest is in sections.

| Field | Required | Description |
|---|---|---|
| `name` | ✅ | Display name (must be unique) |
| `entity_id` | ✅ | The entity that switches the appliance on and off: a `switch`, `input_boolean`, `light`, `fan` or `climate`. A `climate` entity counts as on in every mode but `off`; which mode it comes back in when EMS switches it on is up to its own integration |
| `priority` | ✅ | Lower number = higher priority (0–100, default: `100`) |
| `fixed_amps` ("Ampere to use") | ❌ | For an appliance whose current can be throttled. The number/input_number entity the optimizer dynamically sets based on available excess, scaled between the entity's own **min** and **max**. Those bounds become the appliance's min/max amps (e.g., `input_number.my_amps` with min 6, max 16). Its **step** is used too: the setpoint is quantised to the entity's own step (0.1 A entity → 0.1 A setpoints), falling back to `FIXED_AMPS_STEP` (0.5 A) only when the entity publishes none. Leave empty for an on/off appliance and set `fixed_current` instead; one of the two is required |
| `fixed_current` ("Fixed current") | ❌ | For an appliance that can only be switched on and off (a plug, a charger without current control): the current it draws, in amps. Used when no `fixed_amps` entity is selected. It counts as both the minimum and the maximum: the appliance is never throttled, and under the peak limit it is judged on its measured draw while running when a `power_sensor` is set |
| `power_sensor` | ❌ | Sensor (W) reporting the appliance's real power draw; when set, the optimizer deducts measured consumption from the budget instead of estimating. Without one it counts the `fixed_amps` setpoint, then `min_amps` |

**Behaviour**

| Field | Required | Description |
|---|---|---|
| `partial_min_excess_amps` | ❌ | Minimum averaged excess **amps** required in `partial_solar` mode (default: `4.0`). Compared directly against the averaged surplus current; `0` disables the threshold. Starting needs 0.5 A more than the threshold |
| `off_peak_full_by_day` | ❌ | For the `off_peak` mode: charge up to the peak limit in the cheap hours by day too, not only after sundown (default: off). See [Runtime modes](modes.md#off-peak-by-day) |
| `idle_off_at_peak` | ❌ | When the quarter-hour peak is in danger, switch the appliance off also while it draws nothing (default: on). Off leaves it on until it draws; that needs a `power_sensor`. See [Peak protection](peak-protection.md#an-appliance-that-draws-nothing) |

**Connection and battery**

| Field | Required | Description |
|---|---|---|
| `connected_sensor` | ❌ | Binary sensor — `off` means appliance is disconnected and will be skipped |
| `ev_soc_sensor` | ❌ | State-of-charge sensor (%) of the car this charger serves. Setting it makes the appliance an **EV charger**: while `connected_sensor` is on and the SoC is below the appliance's *Force charge below* number entity, it is driven as `forced` (grid + solar, still under the peak limit) and reverts to its selected mode at the threshold. No hysteresis — SoC only rises while plugged in. While the car stays plugged in, the last reading is kept over a dropout of the sensor; without any reading it never forces. `unmanaged` is never overridden. With two cars on one charger, point this at a template sensor that yields the plugged-in car's SoC (and `unknown` when none is) |
| `ev_car_sensor` | ❌ | For a charger that serves several cars: an entity whose state is the **name of the car that is plugged in** (a template sensor, an `input_select`). EMS shows the name with the appliance's status and on the card, and treats another name as another car, also when the charger never reported "not connected" in between. See [Several cars at one charger](modes.md#electric-cars-several-cars-at-one-charger) |
| `is_battery` ("This appliance is a battery") | ❌ | For a charger without a car battery sensor, or a second home battery: the [home battery](battery.md#discharging) does not discharge for it, except in a [boost](battery.md#a-boost-the-battery-for-the-car-once) or while the appliance is `unmanaged`. An appliance with an `ev_soc_sensor` counts as a battery already |

**Timing**

| Field | Required | Description |
|---|---|---|
| `fixed_amps_hysteresis_seconds` | ❌ | Minimum seconds the `fixed_amps` setpoint is held before it may change to another value, preventing it from switching too often (default: `120`) |
| `hysteresis_on_off_seconds` | ❌ | Seconds to hold state before allowing next change (default: `120`) |
| `averaging_window_seconds` | ❌ | Rolling window in seconds for excess power averaging (default: `180`) |

What an appliance does with the surplus is set by its mode: see [Runtime modes](modes.md). The entities each appliance gets are listed in [Entities](entities.md).

## Adding a home battery

A home battery is added separately, with **Add home battery**. Its fields, and how it is driven, are in [Home battery](battery.md).

With a battery, the surplus is worked out on the grid as it would read with the battery idle: what the battery charges is taken off the reading and what it discharges is put back. The battery's share is then handed out in the priority order, with the appliances.
