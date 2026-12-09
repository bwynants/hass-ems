# Diagnostics and repairs

## In short

- **Each appliance's `Status` sensor** says why it is on or off right now; its history shows when that changed.
- **Download diagnostics** gives one file with the configuration, the last decisions and a log of the last 300 changes.
- **Repairs** (Settings → Repairs) lists the problems EMS cannot solve itself: a silent meter, a missing sensor, an appliance that does not obey or does not draw power. Each clears by itself.
- **The debug log** is an opt-in file with the full trace of every 10-second cycle, for when the rest is not enough.

## The status sensor

`sensor.<name>_status` is described in [Entities](entities.md#per-appliance). Its state is one of a fixed set of reasons, for example *On – solar surplus*, *On – held down by the peak limit*, *Off – start waits for the switch delay* or *Off – shed for the peak until the next quarter*. The [dashboard card](dashboard-card.md) shows it for every appliance.

## Diagnostics

**Settings → Devices & services → Energy Management System → ⋮ → Download diagnostics** gives one JSON file with what is needed to see why EMS did what it did, without the debug log:

- `decision_log`: the last 300 changes of any appliance's on/off state, reason or setpoint (time, appliance, reason, mode, setpoint, draw, available amps). One entry per change, not per cycle, so it usually reaches back hours. Kept in memory: a reload or restart starts it afresh.
- `control.result`: the last cycle's result, including each appliance's current decision.
- `appliance_states`: the controller's runtime state per appliance (hysteresis timers, setpoint tracking, peak lockout).
- `demand`: the quarter-hour demand figures.
- `source_entities`: every configured entity with its state and when it last reported.
- `config`, `appliances` and the open repairs `issues`.

The file holds entity ids and numbers only; nothing is redacted.

## Repairs

Problems EMS cannot solve itself are raised under **Settings → Repairs** (in English and Dutch) instead of only in the log. Each one clears by itself once the condition is gone; none survives a restart, they are detected again within minutes.

| Issue | Raised when |
|---|---|
| Grid sensors have stopped reporting | Neither the `grid_export_sensor` nor the `demand_power_consumed_sensor` has reported for 10 minutes (`GRID_STALE_SECONDS`) — the same condition that makes the optimizer hold the setpoints |
| Source entity unavailable | A configured source (grid, solar, house load, voltage, tariff, or a managed appliance's switch, power sensor, setpoint or connected sensor) has been missing or unavailable for 3 minutes (`ISSUE_SOURCE_UNAVAILABLE_SECONDS`), at start-up or later. One issue per entity; the sources of an `unmanaged` appliance are not watched |
| An appliance is switched on but not drawing power | Only for an appliance with both a `connected_sensor` and an `ev_soc_sensor`: without them EMS cannot tell an unplugged or full car from a fault, so no repair is raised (the `Not consuming` binary sensor still turns on). EMS switched it on and it has drawn less than 0.5 A for 5 minutes: the same condition, grace period and exemptions (power-sensor dropout, unavailable switch, car at 95 % or more) as the `Not consuming` binary sensor. For a charger: the car is not charging while it should be. One issue per appliance; it clears when the appliance draws power or EMS switches it off |
| An appliance does not follow its on/off command / its ampere setpoint | The command was accepted, but 30 s later (`COMMAND_VERIFY_SECONDS`) the switch or the setpoint entity still reads something else, 3 times in a row. EMS keeps repeating the command meanwhile. Typical causes: the appliance limits the value itself, or something else writes the same entity. It clears once the entity reads what EMS commanded |
| Commands to an appliance are failing | 3 commands in a row (`ISSUE_WRITE_FAILURES`) to an appliance's switch or setpoint raised an error. It clears on the next command that succeeds. A command that is accepted but not carried out is the row above |

## The debug log

Turn on `debug_log` in the integration's options to write the full per-cycle decision trace to `ems_debug.log` in the Home Assistant config directory (2 MB per file, 3 files kept). It is off by default, since it forces debug logging and disk writes. Useful lines to search for:

- `control starting; adopted appliance state:` shows what the controller took over after a restart.
- `setpoint cut` marks a setpoint lowered for the grid ceiling.
- `shed for the quarter-hour peak` marks an appliance switched off for the peak, with the lockout.
- `grid measurement lost` and `grid sensors stale` are explained in [Restarts and lost measurements](restarts-and-lost-measurements.md).
