# Restarts and lost measurements

## In short

- **EMS decides every 10 seconds.**
- **After a restart it waits for its sensors** (at most 3 minutes) and then carries on from what the appliances are actually doing, so a running appliance is not switched off and on again.
- **While Home Assistant shuts down it commands nothing.**
- **If the grid sensor becomes unavailable** for a minute, running appliances are held at their minimum and nothing is started until it is back.
- **If the grid sensors merely go quiet** for 10 minutes, setpoints are not raised, but nothing else changes.

## Update interval

The coordinator polls every **10 seconds** (`CONTROLLER_UPDATE_INTERVAL`). Hysteresis and averaging windows are expressed in seconds and are sampled at this rate. The quarterly-demand entities refresh on a separate **~10 second** cycle.

## Restart behaviour

A restart or reload must not disturb a running appliance, so the controller does two things before it decides anything.

**It waits for its sources.** Home Assistant sets this integration up before the inverter, meter and power integrations have populated their entities, and a missing reading is indistinguishable from "no surplus". Until every configured source entity reports — grid, solar, house load, voltage, tariff, and each managed appliance's switch, power sensor, setpoint and connected sensor — the controller observes without commanding, and without feeding those blank readings into the averaging history. `Spare Amps` reads unknown during this window and the status sensor's `warming_up` attribute is `true`, listing what it is waiting on. The wait is capped at **180 seconds** (`STARTUP_GRACE_SECONDS`): past that it starts anyway and logs a warning naming whatever is still unavailable, so a deleted sensor can't stall control permanently. Critical quarter-hour demand overrides the wait, since shedding works off the appliances' own on/off state rather than the budget.

**It adopts what the appliances are already doing.** Each appliance's on/off state, current setpoint and hysteresis timers are restored from `.storage` and reconciled against the live entities (the physical state wins — an appliance may have been switched by hand while HA was down). A short restart therefore resumes mid-hysteresis-window rather than re-arming it; a long outage lets the window expire naturally. The first cycle after startup is a no-op for an appliance that should keep running, and a genuine off decision still has to outlast the hysteresis window.

Look for `control starting; adopted appliance state: …` in the log to see exactly what was adopted.

**It stays silent while HA shuts down.** Shutdown tears the source integrations down one at a time, and a template built on their entities can collapse to a valid-looking default the moment they go unavailable (a tariff sensor reading "off-peak" because its meter counters vanished). A cycle run on that picture would command an appliance milliseconds before HA dies and leave it that way for the whole restart. From the moment Home Assistant announces the shutdown (`homeassistant_stop`) the controller skips its cycle and ignores tariff-trigger refreshes, until the process ends; the entities keep their last values. `hass.is_stopping` alone did not cover it: it is False again in the last stage of the shutdown, and one more cycle ran there at every restart, reading the grid, the sun and the house as 0 W.

## Lost grid measurement

When the `grid_export_sensor` is configured but has been **unavailable** for 60 seconds (`GRID_LOST_SECONDS`), the surplus budget can no longer be trusted: the solar − house-load fallback knows nothing of the base load. Until the reading is back:

- every **running** appliance with a setpoint is set to its `min_amps` at once; an on/off appliance is left on;
- **nothing is started** and nothing is switched off for the budget (a silent meter does not show an overload); an appliance whose connected sensor goes off is still released;
- the Critical backstop keeps working, since it reads the demand sensors;
- the appliance status reads *Grid reading lost – held at minimum, nothing started*, and the status sensor's `measurement_lost` attribute is `true`.

When the reading returns, setpoints climb back by the usual bounded steps after the 60 s post-cut hold, not straight to the old current. A sensor that is merely quiet (publishing only on change) is not "lost": that is the *grid sensors stale* case, which only holds the ramp-up. During the first 60 seconds of an outage EMS still uses the solar − house-load fallback, as before.

## Stale grid sensors

A grid sensor that is still present but has not reported for 10 minutes (`GRID_STALE_SECONDS`) is treated as frozen. The optimizer then holds the setpoints (no ramp-up), does not keep or defer a shed on the projection, and a repair is raised (see [Diagnostics and repairs](diagnostics-and-repairs.md#repairs)).

Both the `grid_export_sensor` and the `demand_power_consumed_sensor` count as proof of life, and the window is deliberately wide: meters that publish only on change go quiet for minutes on a flat load while perfectly healthy. A feed that really dies goes `unavailable` instead, which is the lost-measurement case above.
