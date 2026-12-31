# Diagnostics and repairs

## In short

- **Each appliance's `Status` sensor** says why it is on or off right now; its history shows when that changed.
- **Download diagnostics** gives one file with the configuration, the last decisions and a log of the last 300 changes.
- **Repairs** (Settings → Repairs) lists the problems EMS cannot solve itself: a silent meter, a missing sensor, an appliance that does not obey. Each clears by itself. The urgent ones also have a problem binary sensor, so an `alert` can nag about them.
- **The debug log** is an opt-in file with the full trace of every 10-second cycle, for when the rest is not enough.

## The status sensor

`sensor.<name>_status` is described in [Entities](entities.md#per-appliance). Its state is one of a fixed set of reasons, for example *On – solar surplus*, *On – held down by the peak limit*, *Off – start waits for the switch delay* or *Off – shed for the peak until the next quarter*. The [dashboard card](dashboard-card.md) shows it for every appliance.

## Diagnostics

**Settings → Devices & services → Energy Management System → ⋮ → Download diagnostics** gives one JSON file with what is needed to see why EMS did what it did, without the debug log:

- `decision_log`: the last 300 changes of any appliance's on/off state, reason, setpoint or plugged-in car (time, appliance, on/off, reason, mode, setpoint, draw, available amps, car). One entry per change, not per cycle, so it usually reaches back hours. Kept in memory: a reload or restart starts it afresh.
- `control.result`: the last cycle's result, including each appliance's current decision.
- `appliance_states`: the controller's runtime state per appliance (hysteresis timers, setpoint tracking, peak lockout).
- `demand`: the quarter-hour demand figures.
- `battery`: the home battery's configuration, runtime state and last decision.
- `charge_once`: the one-off charges that are waiting or running.
- `solar_forecast`: the forecast, the learned house load and how well the forecast has matched your panels.
- `source_entities`: every configured entity with its state and when it last reported.
- `config`, `appliances` and the open repairs `issues`.

The file holds the names of your appliances and cars, entity ids and readings; nothing is redacted.

## Repairs

Problems EMS cannot solve itself are raised under **Settings → Repairs** (in English and Dutch). Each one clears by itself once the condition is gone; none survives a restart, they are detected again within minutes.

| Issue | Raised when |
|---|---|
| Grid sensors have stopped reporting | None of the `grid_export_sensor`, the `demand_power_consumed_sensor` and the `demand_power_current_peak_sensor` has reported for 10 minutes (`GRID_STALE_SECONDS`) — the same condition that makes the optimizer hold the setpoints |
| No grid power sensor is configured | The entry has no `grid_export_sensor`, so there is no surplus to read. EMS holds the running appliances at their minimum and starts nothing until one is selected in the options. See [Without a grid sensor](advanced/surplus.md#without-a-grid-sensor) |
| Source entity unavailable | A configured source (grid, solar, voltage, tariff, a managed appliance's switch, power sensor, setpoint or connected sensor, or the home battery's state of charge, power sensors and control entity) has been missing or unavailable for 3 minutes (`ISSUE_SOURCE_UNAVAILABLE_SECONDS`), at start-up or later. One issue per entity; the sources of an `unmanaged` appliance are not watched |
| An appliance does not follow its on/off command / its ampere setpoint | The command was accepted, but 30 s later (`COMMAND_VERIFY_SECONDS`) the switch or the setpoint entity still reads something else, 3 times in a row. EMS keeps repeating the command meanwhile. Typical causes: the appliance limits the value itself, or something else writes the same entity. It clears once the entity reads what EMS commanded |
| An appliance is in off-peak mode, but no peak tariff sensor is set | The appliance has `off_peak` stored and no `peak_tariff_sensor` is configured, so there is no cheap period to wait for. EMS runs it as `partial_solar` meanwhile. It clears when you choose another mode or configure a tariff sensor. See [A single tariff](modes.md#a-single-tariff) |
| Commands to an appliance are failing | 3 commands in a row (`ISSUE_WRITE_FAILURES`) to an appliance's switch or setpoint, or to the home battery, raised an error. It clears on the next command that succeeds. A command that is accepted but not carried out is the issue *does not follow its command* above |
| The home battery does not do what EMS asked | For 3 minutes the battery has done something else than it was told. See [Home battery](battery.md#repairs) |

A repairs issue is not an entity, so an automation or an `alert` cannot watch it. The issues that need attention right away therefore also turn on a problem binary sensor (see [Entities](entities.md)):

| Binary sensor | On while |
|---|---|
| `Grid sensors stale` (EMS device) | the "Grid sensors have stopped reporting" issue stands |
| `Command not followed` (each appliance) | one of the three command issues above stands for that appliance |
| `Not consuming` (appliances with a power sensor) | EMS switched the appliance on but it draws nothing. This one has no repairs issue: it is an operational alarm, not something to repair, so watch the binary sensor instead |

The [problem warning blueprint](blueprints.md#problem-warning) watches them and notifies you. Or write an `alert` on them yourself, for example:

```yaml
alert:
  ems_grid_stale:
    name: EMS grid sensors stale
    entity_id: binary_sensor.ems_grid_sensors_stale
    state: "on"
    repeat: 30
    can_acknowledge: true
    notifiers:
      - mobile_app_my_phone
```

## The debug log

Turn on `debug_log` in the integration's options to write the full per-cycle decision trace to `ems_debug.log` in the Home Assistant config directory (2 MB per file, with 3 older files kept). It is off by default, since it forces debug logging and disk writes. Useful lines to search for:

- `control starting; adopted appliance state:` shows what the controller took over after a restart.
- `setpoint cut` marks a setpoint lowered for the grid ceiling.
- `shed for the quarter-hour peak` marks an appliance switched off for the peak, with the lockout.
- `grid measurement lost` and `grid sensors stale` are explained in [Restarts and lost measurements](advanced/restarts-and-lost-measurements.md).
