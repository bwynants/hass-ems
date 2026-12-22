# How the surplus is calculated

The detail behind the sensors asked for in [Configuration](../configuration.md).


Excess power (amps) is calculated from the net grid power. The value is **signed**:
exporting gives a positive surplus, importing a negative one (it is deliberately
*not* clamped to 0 — the sign is needed so the managed add-back reconstructs the
true gross surplus):
```
excess_amps = -grid_power_W / voltage
```
The current draw of managed appliances is then added back so allocation works from
the gross surplus.

For a cycle without a grid reading the surplus counts as 0: with the add-back the
appliances are offered exactly what they draw now, so nothing is started and nothing
is cut on a figure that is not there. See
[Lost grid measurement](restarts-and-lost-measurements.md#lost-grid-measurement).

## Without a grid sensor

Up to 0.17 the grid sensor was optional, and without one the surplus was estimated
as solar − house load, from a `house_load_sensor`. That estimate and its sensor are
gone: it was only right when the house sensor happened to include the managed
appliances, and a home battery could not be taken out of it.

An installation that ran without a grid sensor keeps its entry, but EMS holds the
running appliances at their minimum and starts nothing, and raises the repair *No
grid power sensor is configured*. Select a grid power sensor in the options to go on.
A `house_load_sensor` still stored in the entry is ignored and dropped the next time
the options are saved.
