# Entities

## In short

- **One EMS device** holds the integration-wide entities; **each appliance gets its own device**, shown as connected through the EMS device.
- **Per appliance:** a `Status` sensor (why it is on or off), a `Mode` select, and, where the sensors for them are configured, a force-charge level and two flags.
- **EMS-wide:** a status sensor, the surplus and managed draw in amps and kW, and the *Auto switching* master switch.
- **With the demand sensors configured:** the quarter-hour estimate and limits, the High and Critical flags, and an event entity for announcements.
- **Deleting an appliance** removes its device and entities with it.

## Per appliance

For each configured appliance EMS creates, on that appliance's own device:

| Entity | Type | Description |
|---|---|---|
| `sensor.<name>_status` | Sensor (enum) | **Why the appliance is on or off right now**, as one of a fixed set of reasons shown in plain words: e.g. *On – solar surplus*, *On – held down by the peak limit*, *Off – start waits for the switch delay*, *Off – shed for the peak until the next quarter*, *Off – demand critical*. Attributes: `on`, `mode` (the mode it was driven in — `forced` under the car-SoC rule and during a one-off charge), `since` (when the on/off state or the reason last changed), `setpoint_amps`, `draw_amps`, `available_amps` (the surplus plus, where it applies, the grid headroom under the peak limit) `wait_seconds` (time left on a switch delay or a peak lockout) and `car` (the car plugged in, where a connected-car sensor is configured). The four numeric attributes are not recorded, so the history holds one row per change of reason |
| `select.<name>_mode` | Select | Runtime mode selector (`partial_solar` / `forced` / `full_solar` / `off_peak` / `unmanaged`). These are the values automations use; the interface shows names, and `forced` is shown as *Always on*. `off_peak` is offered only when a peak tariff sensor is configured |
| `select.<name>_charge_once` | Select | [Charge once](modes.md#charge-once): `off`, `now` or `next_off_peak` (offered only when a peak tariff sensor is configured). It goes back to `off` by itself when the charge is done. Attributes: `phase` (`idle`, `waiting`, `active`, `paused`) and `started_at` |
| `number.<name>_charge_once_for_at_most` | Number (h) | The longest a one-off charge lasts, counted from when it starts charging (default 8; 0 = no limit) |
| `number.<name>_charge_once_up_to` | Number (%) | *EV chargers only.* The state of charge at which a one-off charge is done (default 100) |
| `number.<name>_force_charge_below` | Number (%) | *EV chargers only* (appliance has `ev_soc_sensor`). Car SoC below which a plugged-in car is force-charged; 0 = off. Persisted per appliance, applied on the next cycle |
| `binary_sensor.<name>_force_charging` | Binary sensor | *EV chargers only.* On while the SoC rule overrides the mode to `forced` this cycle — i.e. EMS *wants* to force-charge; the charger may still be throttled or held off by the quarter-hour peak limit. Off during Critical shed or with auto-switching off; unavailable during startup warm-up |
| `select.<name>_sun_hold_back` | Select | *EV chargers only.* The [sun hold-back](sun-holdback.md): `off`, `shadow` (plan and review only), `on` or `auto` (on, with the share of the estimate tuned on the reviewed nights) |
| `number.<name>_charge_target` | Number (%) | *EV chargers only.* The state of charge the car should reach; the sun hold-back's target (default 80) |
| `sensor.<name>_expected_sun_for_the_car` | Sensor (kWh) | *EV chargers only.* The solar energy the car is expected to take until the end of the solar day or the needed-by time. Attributes include `status`, `grid_charge_until` and the daily `review` |
| `binary_sensor.<name>_not_consuming` | Binary sensor (problem) | *Appliances with a `power_sensor` only.* On when EMS has switched the appliance on but it has drawn less than 0.5 A for 5 minutes (start-up grace). Never on a power-sensor dropout (a reading held from before the dropout does not count either), never while the appliance's own switch is unavailable (a charger that drops off the network is a link problem, not a charging failure), and not while the car's SoC is ≥ 95 %: tapering off near full is normal. Off when EMS isn't commanding; unavailable during warm-up |
| `binary_sensor.<name>_command_not_followed` | Binary sensor (problem) | On while a command issue stands for the appliance in Repairs: its commands fail, or its switch or setpoint does not follow what EMS commanded. The appliance may draw more or less than EMS counts on. For an `alert`; see [Diagnostics and repairs](diagnostics-and-repairs.md#repairs) |

## EMS-wide

These entities are always created on the EMS device:

| Entity | Type | Description |
|---|---|---|
| `sensor.energy_management_system_status` | Sensor | Number of currently active appliances; attributes include `excess_amps`, `active_appliances`, `forced_appliances` (force-charged by the car-SoC rule), `not_consuming_appliances` (switched on but not drawing), `auto_switching`, `demand_high`, `demand_critical` |
| `Grid sensors stale` | Binary sensor (problem) | On while none of the grid sensors has reported for 10 minutes (`GRID_STALE_SECONDS`), the same condition as the repairs issue. EMS then holds the setpoints and cannot see a quarter-hour peak coming. Unavailable until the first cycle |
| `Managed Consumption` | Sensor (A) | Amps the managed appliances are currently drawing |
| `Managed Consumption Power` | Sensor (kW) | The same managed draw, in kilowatts |
| `Spare Amps` | Sensor (A) | Available surplus budget, **clamped to ≥ 0** (reads 0 while importing). The optimizer's internal `excess_amps` stays signed — this is the user-facing display only |
| `Spare Power` | Sensor (kW) | The same surplus budget, in kilowatts (also ≥ 0) |
| `Auto switching` | Switch | Master enable for automatic appliance control |

## Quarter-hour demand

When the quarterly-demand sources are configured, these EMS-wide entities are also created (all kW). How they are used is in [Peak protection](peak-protection.md).

| Entity | Type | Description |
|---|---|---|
| `Quarterly Demand Estimate` | Sensor | Projected quarter-hour demand if current power continues |
| `Quarterly Demand Month Max` | Sensor | Monthly peak (≥ `minimal_peak_warning`) |
| `Quarterly Demand High Limit` | Sensor | `month_max − peak_high_safety` |
| `Quarterly Demand Critical Limit` | Sensor | `month_max − peak_critical_safety` |
| `Max Power To Peak Limit` | Sensor | Additional power that can be drawn now without exceeding the High limit *by the end of the current quarter* (cap 40 kW). Monitoring only — the optimizer scales against the lower of the High limit and the projected ceiling (which aims `peak_shed_safety` lower and is skipped at the quarter boundary) |
| `Quarterly Demand Shed Limit` | Sensor | `High limit − peak_shed_safety`: what the projected ceiling aims for, and what an on/off appliance is kept on against. An appliance with a setpoint steers to `High limit − peak_aim_safety` instead |
| `Projected Ceiling` | Sensor | Average grid draw from now to the quarter's end that ends the quarter at the shed limit — the optimizer's second grid ceiling (the lower of this and the High limit binds). Unknown during the first minute of a quarter, when the projection is skipped |
| `Room Under Month Peak` | Sensor | The average power the whole house may still draw from now to the quarter's end **without setting a new month peak**. This is the figure to act on once High or Critical is on. Attributes: `power` (what the house draws now), `reduce_by` (how much of that is too much; 0 when it fits) and `month_max`. Reads 0 when the peak can no longer be kept this quarter; unknown during the first minute of a quarter |
| `Quarterly Demand High` | Binary | Estimate ≥ High limit (after 6 min, 0.2 kW hysteresis) **and** no managed appliance drawing power — a peak risk EMS cannot remove by cutting or shedding |
| `Quarterly Demand Critical` | Binary | Estimate ≥ Critical limit (after 8 min, 0.2 kW hysteresis) **and** High is on — not while a managed appliance is still drawing power, unless that has lasted 60 s |
| `Quarterly Demand Alert` | Event | Once-per-quarter peak announcements: `high` (first time High latches while Critical is off), `critical` (first time Critical latches; a later High stays silent), and after the quarter has ended, ~1 min into the next one when the month-max source is definitive, either `new_month_peak` (the month maximum rose, with `previous_peak`/`new_peak` attributes) or `cleared` (a warning went out but no record was set). Never more than one High, one Critical and one closing message per quarter hour; a High that drops and comes back does not repeat. The binary sensors latch from minute 6 (High) / 8 (Critical); the **announcement** waits for minute 8 / 10, needs the flag sustained for 3 / 2 consecutive cycles (a 15 s burst is not a peak risk), and is **held while the controller is throttling or shedding for peak** (for `PEAK_ACTION_HOLD_SECONDS` after its last action) — a risk EMS is already removing is only announced if it is still there once the action has shown on the meter. Throttling or shedding an appliance that draws nothing (switched on, power reading under 0.5 A) removes no load and does not hold the announcement. Every event carries `month_max` and `estimate`; a `high` or `critical` event also carries `power` (what the house draws now), `room` (the *Room Under Month Peak* at that moment) and `reduce_by`, so a notification can say how much to switch off. Trigger on it with `event.received` and filter on `event_type`; the per-quarter flags are persisted, so an EMS reload mid-quarter does not re-announce |
