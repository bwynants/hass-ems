# Troubleshooting

## In short

- **Start with the appliance's `Status` sensor** (or the dashboard card): it names the reason an appliance is on or off.
- **Then look at Settings → Repairs** for a sensor or appliance problem EMS has already found.
- **An appliance that stays off for up to 15 minutes** after a busy moment was shed for the quarter-hour peak; that is expected.
- **Nothing happening after a restart** is the warm-up, which lasts at most 3 minutes.
- **For anything else,** download the diagnostics; see [Diagnostics and repairs](diagnostics-and-repairs.md).

## Symptoms

| Symptom | Check |
|---|---|
| Appliance never turns on | Verify `grid_export_sensor` is available and returning a numeric value, positive when importing and negative when exporting: the surplus is read from it, and without a reading nothing is started |
| Appliance turns on/off rapidly | Increase `hysteresis_on_off_seconds` |
| `Not consuming` is on | EMS switched the appliance on but its power sensor reads ~0 for 5+ minutes: a charger fault, the cable, a session not authorised with the charge card, or the car itself refusing (for example a charge limit set *in the car* below 95 %; the SoC exemption only covers ≥ 95 %). Check the appliance's own status before suspecting EMS |
| Car plugged in below the threshold but not charging | Is `Force charging` `on`? If **off**: the SoC sensor has given no reading since the car was plugged in, the threshold is 0, the connected sensor is off, the mode is `unmanaged`, or *Auto switching* is off. If **on** but the charger is off/throttled: the quarter-hour **High** limit is blocking it (`Quarterly Demand High Limit`, `Max Power To Peak Limit`). Note forced/EV charging only scales up on grid power when the quarterly-demand sensors are configured; without them it imports at `min_amps` only |
| All appliances forced off | Quarter-hour demand reached **Critical** — check `Quarterly Demand Critical` and your `peak_critical_safety` margin |
| Appliance amps keep dropping | Quarter-hour demand near the **High** limit — the optimizer is throttling to avoid the peak (`Max Power To Peak Limit`); an adjustable appliance is steered to end the quarter 0.1 kW under it (the aim limit). Look for `setpoint cut` in the log |
| Appliance stays off for up to 15 minutes after a peak shed | Expected — an appliance shed for the quarter-hour peak is locked out until the next quarter (`shed for the quarter-hour peak ... locked out` in the log). It restarts on the next quarter's first cycle that has room for `min_amps`, once its mode wants it on and its switch delay has passed |
| Appliance ramps up slowly after a load switched off | Expected — upward setpoint writes are capped at 2 A per write and held for 60 s after a grid-driven cut |
| Setpoints stuck / "grid sensors stale" warning | None of the `grid_export_sensor`, the `demand_power_consumed_sensor` and the `demand_power_current_peak_sensor` has reported in >600 s (frozen feed). The optimizer holds setpoints (no ramp-up) to avoid a runaway; fix the sensor's connection. Meters that publish only on change (ESPHome with a delta filter, MQTT, a template chain off either) go quiet for minutes on a flat load while perfectly healthy; that is why the quarter's running average counts too. A feed that really dies goes `unavailable` instead; see [Restarts and lost measurements](advanced/restarts-and-lost-measurements.md#lost-grid-measurement) |
| Nothing happens for a while after a restart | Expected — the controller is warming up. Check the status sensor's `warming_up_waiting_on` attribute for the source entities it is still waiting on |
| Appliance stops and restarts after every HA restart | Enable the debug log and check for `control starting; adopted appliance state: …`: the state next to the appliance's name is what the controller took over. A running appliance should be taken over as on |
| Options dialog doesn't open | Ensure Home Assistant is 2026.8.0 or later |
