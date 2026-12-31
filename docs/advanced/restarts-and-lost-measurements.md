# Restarts and lost measurements

## In short

- **EMS decides every 10 seconds**, and judges the quarter-hour peak in the same cycle, on the same reading.
- **After a restart it waits for its sensors** (at most 3 minutes) and then carries on from what the appliances are actually doing, so a running appliance is not switched off and on again.
- **While Home Assistant shuts down it commands nothing**, except that a home battery is set to 0 W.
- **If the grid sensor becomes unavailable** for a minute, running appliances are held at their minimum and nothing is started until it is back.
- **If the grid sensors merely go quiet** for 10 minutes, setpoints are not raised, a shed is not put off and a home battery is held at 0 W.

## Update interval

The coordinator polls every **10 seconds** (`CONTROLLER_UPDATE_INTERVAL`). Hysteresis and averaging windows are expressed in seconds and are sampled at this rate.

### One cycle, three steps

The quarter-hour peak is handled in the same cycle as everything else, in this order:

1. **Measure.** The meter's quarter average and power are read, placed in the meter's quarter, and turned into the ceilings: what the house may still draw to the quarter's end.
2. **Decide.** The appliances and the battery are decided on those ceilings.
3. **Judge.** *High* and *Critical* are set on the same reading and on what was just decided, the announcements are worked out, and the quarterly-demand entities are updated.

All three work on figures of the same moment. In the last seconds of a quarter, where a ceiling is what is left divided by the time left, a few seconds' difference is tens of amps.

Three cases are handled apart:

- **A refresh between two cycles.** When a tariff entity changes or a mode is chosen, EMS decides again at once. It then uses the last reading, at most 8 s old (`DEMAND_MIN_STEP_SECONDS`), and judges nothing: the announcements and the stale check count cycles of 10 seconds.
- **A cycle that fails.** The quarter is still judged, as with a controller that does not answer. A controller that has stopped cannot keep *High* off.
- **Shutting down.** Nothing is measured or judged; the entities keep their last values.

## Starting up

A restart or reload must not disturb a running appliance, so the controller does two things before it decides anything.

### It waits for its sources

Home Assistant sets this integration up before the inverter, meter and power integrations have populated their entities, and a missing reading looks exactly like "no surplus". So the controller observes without commanding until every configured source entity reports:

- grid, solar, voltage and tariff;
- each managed appliance's switch, power sensor, setpoint and connected sensor;
- a home battery's state of charge and power sensors, and its operating-mode select, or its power setpoint when it has none;
- with peak protection configured, the quarter average and month peak sensors, until peak control has a reading from both. Without that, the first cycle would run without any quarter-hour ceiling and write an off-peak charger down to its minimum.

While it waits:

- Blank readings are not fed into the averaging history.
- `Spare Amps` reads unknown, and the status sensor's `warming_up` attribute is `true`, with `warming_up_waiting_on` listing what it is waiting on.
- The wait is capped at **180 seconds** (`STARTUP_GRACE_SECONDS`). Past that it starts anyway and logs a warning naming whatever is still unavailable, so a deleted sensor cannot stall control for ever.
- Critical quarter-hour demand overrides the wait: shedding works off the appliances' own on/off state, not the budget.

### It takes over what the appliances are doing

Each appliance's on/off state, current setpoint and hysteresis timers are restored from `.storage` and reconciled against the live entities. The physical state wins: an appliance may have been switched by hand while Home Assistant was down.

- A short restart resumes in the middle of a hysteresis window; a long outage lets the window expire.
- The first cycle after start-up sends no command to an appliance that should keep running.
- A real off decision still has to outlast the hysteresis window.

Look for `control starting; adopted appliance state: …` in the log to see exactly what was taken over.

## Shutting down

From the moment Home Assistant announces the shutdown (`homeassistant_stop`) until the process ends, the controller skips its cycle and ignores tariff-trigger refreshes. The entities keep their last values. The one command that still goes out is to a home battery EMS drives: it is set to 0 W, because it would go on doing what it was last told (see [Safety](../battery.md#safety)).

The reason: a shutdown tears the source integrations down one at a time. Their sensors then read 0 W or unavailable, and a template built on them can collapse to a valid-looking value (a tariff sensor reading "off-peak" because its meter counters vanished). A decision on that picture would be sent to an appliance moments before Home Assistant stops, and the appliance would stay that way for the whole restart.

## Lost grid measurement

When the `grid_export_sensor` has been **unavailable** for 60 seconds (`GRID_LOST_SECONDS`), there is no surplus to go by. Until the reading is back:

- every **running** appliance with a setpoint is set to its `min_amps` at once; an on/off appliance is left on;
- **nothing is started**, and nothing is switched off for the budget (a silent meter does not show an overload);
- an appliance whose connected sensor goes off is still released;
- the Critical backstop keeps working for as long as the [quarter-hour sensors](#lost-quarter-hour-sensors) do;
- a home battery is held at 0 W;
- the appliance status reads *Grid reading lost – held at minimum, nothing started*, and the status sensor's `measurement_lost` attribute is `true`.

During the first 60 seconds of an outage EMS makes no estimate in its place:

- the surplus counts as 0, so the appliances are offered exactly what they draw now: none is started and none is cut;
- their setpoints are held (no ramp-up), and these cycles are kept out of their averaging windows;
- the home battery keeps the power it was last told, with status *Unchanged – no grid reading* (`grid_unknown`).

**A grid sensor that reads 0 while the meter is gone.** The grid sensor is often a template over the meter's own sensors, and one written with `| float(0)` reads 0 W, no import, while the meter is unavailable. That is a believable figure: with a car charging from the grid at night, it looks like a surplus as large as the car's draw, and a battery would charge on it. So when the `demand_power_consumed_sensor` is unavailable, EMS treats the grid reading as missing too, whatever the grid sensor says. Give such a template an `availability` all the same, so the energy dashboard and other users of it see the gap:

```yaml
- name: Power Grid Usage
  availability: "{{ has_value('sensor.power_consumed') and has_value('sensor.power_produced') }}"
  state: "{{ states('sensor.power_consumed') | float(0) - states('sensor.power_produced') | float(0) }}"
```

When the reading returns, setpoints climb back by the usual bounded steps after the 60 s post-cut hold, not straight to the old current.

A sensor that is merely quiet (it publishes only on change) is not "lost". That is the stale case below, which only holds the ramp-up.

## Stale grid sensors

A grid sensor that is still present but has not reported for 10 minutes (`GRID_STALE_SECONDS`) is treated as frozen. The optimizer then:

- holds the setpoints (no ramp-up);
- does not keep an appliance on, or defer a shed, on the strength of the projection;
- holds a home battery at 0 W;
- raises a repair (see [Diagnostics and repairs](../diagnostics-and-repairs.md#repairs)).

Three sensors count as proof of life: the `grid_export_sensor`, the `demand_power_consumed_sensor` and the `demand_power_current_peak_sensor`. One of them reporting is enough. Meters that publish only on change go quiet for many minutes on a flat load while perfectly healthy; the running average of the quarter keeps moving through such a stretch, so a steady load does not raise the alarm. A feed that really dies goes `unavailable` instead, which is the lost-measurement case above.

## Lost quarter-hour sensors

When one of the quarter-hour sensors is unavailable, its last value is used for 5 minutes (`DEMAND_STALE_SECONDS`). After that, until it reports again:

- the quarter-hour entities are unavailable, and nothing is judged or announced;
- the quarter-hour ceilings and the Critical backstop are off; only [the connection's own limit](../peak-protection.md#the-connections-own-limit) still holds, where one is set;
- `forced` imports at `min_amps` only, as without these sensors.

When it is the `demand_power_consumed_sensor`, the grid reading counts as lost too, so after 60 seconds the running appliances are already held at their minimum.
