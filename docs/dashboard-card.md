# Dashboard card

## In short

- **The card comes with the integration.** There is no dashboard resource to add: edit a dashboard, **Add card**, and pick **EMS**.
- **It needs no entity ids.** It asks the integration which entities belong to it, so renamed entities keep working.
- **It shows** the quarter-hour demand against its limits, each appliance with the reason it is on or off, and the most recent decisions.
- **It controls** each appliance's mode and the *Auto switching* switch. The mode buttons can be hidden.
- **A second card, *EMS flow*,** draws the same as a picture: see [The flow card](#the-flow-card).
- **After an update,** restart Home Assistant and reload the browser tab once.

## Adding and configuring it

The integration ships its own card. It is loaded automatically: there is no dashboard resource to add. Edit a dashboard, **Add card**, and pick **EMS** (or add it by hand):

```yaml
type: custom:ems-card
```

It shows, for one EMS entry:

- **Header**: spare and managed power, the battery's power when there is one (+ charging, − discharging), and the *Auto switching* toggle.
- **Quarter-hour demand** (when the demand sensors are configured): the estimate as a bar with the shed, High and Critical limits marked, the month peak, the time left in the quarter and the room left for the rest of it. While High or Critical is on, a warning says how many kW the house may still draw to stay under the month peak, and how much the current draw is over that.
- **The home battery**, where one is configured: what it does and why, its power, its state of charge with the reserve and the device's floor marked, the mode buttons, charge once, and what the sun is expected to add. While it is `unmanaged`, the status also says what EMS would do. See [Home battery](battery.md).
- **One block per appliance**, in priority order: why it is on or off and since when, its draw against the setpoint range, the mode buttons, the car's state of charge (with the car's name where the charger knows which one is plugged in) and force-charge level where set, and a warning when it is switched on but draws nothing. Click the name for the status sensor's history.
- **Charge once**: the off / now / now with the battery / at off-peak buttons, and what a requested charge is waiting for. See [Charge once](modes.md#charge-once). Not shown for an `unmanaged` appliance.
- **Recent decisions** from the decision log, and a link to open repairs.

All options are optional and can be set in the card's visual editor:

| Option | Default | |
|---|---|---|
| `entry_id` | the first EMS entry | Which EMS entry to show |
| `title` | the entry's title | |
| `show_modes` | `true` | Show the mode buttons; `false` makes the appliance blocks read-only |
| `show_log` | `true` | Show the recent decisions |
| `log_entries` | `8` | How many decisions to show (1–30) |

The card needs no entity ids: it asks the integration which entities belong to the entry, so renamed entities keep working. After updating the integration, restart Home Assistant and reload the browser tab once.

## The flow card

A second card draws what EMS is doing as a picture. It is loaded with the integration too: **Add card** and pick **EMS flow**, or:

```yaml
type: custom:ems-flow-card
```

- **Left, where the power comes from:** the sun, the grid and the home battery.
- **Right, where it goes:** the rest of the house, then the managed appliances in priority order.
- **In the middle, EMS:** how many appliances are active and how much power is spare, or why it is not switching (auto switching off, waiting for the sensors, meter lost).
- **A line is as thick as the power on it**, and its dots run the way the power flows. A battery that charges and a grid that is fed run the other way, in another colour.
- **An appliance is coloured by what EMS decided:** green running, orange limited for the quarter-hour peak, red shed by the Critical backstop, blue waiting out a switch delay, grey off or unmanaged. Under its name is the reason, as on the status sensor.
- **The house** is what is left: what comes in, less what the battery takes and the appliances draw. An appliance without a power sensor is counted at its current times the voltage.
- **Under the picture:** the quarter-hour estimate against the High limit and the month peak, with the time left.
- **Click** a node for the history of its entity.

It controls nothing; the modes are on the EMS card.

| Option | Default | |
|---|---|---|
| `entry_id` | the first EMS entry | Which EMS entry to show |
| `title` | the entry's title | |
| `show_quarter` | `true` | Show the quarter-hour demand under the picture |

It needs the solar and grid sensors of the set-up; without a grid sensor the grid and the house show no figure.
