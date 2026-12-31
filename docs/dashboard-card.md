# Dashboard card

## In short

- **The card comes with the integration.** There is no dashboard resource to add: edit a dashboard, **Add card**, and pick **EMS**.
- **It needs no entity ids.** It asks the integration which entities belong to it, so renamed entities keep working.
- **It shows** the quarter-hour demand against its limits, each appliance with the reason it is on or off, and the most recent decisions.
- **It controls** each appliance's and the home battery's mode, *Charge once*, and the *Auto switching* switch. The mode and *Charge once* buttons can be hidden.
- **A second card, *EMS flow*,** draws the same as a picture: see [The flow card](#the-flow-card).
- **Six smaller cards** each answer one question: the running quarter, the battery, the decisions of the last hours, the month's peaks, the solar forecast, and a one-line tile. See [The smaller cards](#the-smaller-cards).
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
| `show_modes` | `true` | Show the mode and *Charge once* buttons; `false` makes the appliance and battery blocks read-only |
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
- **An appliance is coloured by what EMS decided:** green running, orange limited for the quarter-hour peak, red cut or shed by the Critical backstop, blue waiting out a switch delay, grey off or unmanaged. Under its name is the reason, as on the status sensor.
- **The house** is what is left: what comes in, less what the battery takes and the appliances draw. An appliance without a power sensor is counted at its current times the voltage.
- **Under the picture:** the quarter-hour estimate against the High limit and the month peak, with the time left.
- **Click** a node for the history of its entity (the house has none).

It controls nothing; the modes are on the EMS card.

| Option | Default | |
|---|---|---|
| `entry_id` | the first EMS entry | Which EMS entry to show |
| `title` | the entry's title | |
| `show_quarter` | `true` | Show the quarter-hour demand under the picture |

It needs the solar and grid sensors of the set-up; while one of them gives no reading, that node and the house show no figure.

## The smaller cards

Six more cards come with the integration, each for one question. **Add card** and pick one by name, or use its type. They control nothing.

| Card | Type | Shows |
|---|---|---|
| EMS quarter hour | `custom:ems-quarter-card` | The running quarter as it builds up, minute 0 to 15 |
| EMS battery | `custom:ems-battery-card` | The home battery: level, status, what it is worth |
| EMS decisions | `custom:ems-timeline-card` | What EMS decided over the last hours, per appliance |
| EMS month peak | `custom:ems-month-peak-card` | The highest quarter hour of each day of the month |
| EMS solar forecast | `custom:ems-forecast-card` | Today's forecast per hour against what came |
| EMS tile | `custom:ems-tile-card` | One line for an overview or a phone |

All take `entry_id` (default: the first EMS entry) and `title` (default: the card's own name, none for the tile; an empty title hides it). The decisions card also takes `hours` (default `12`, 1 to 48).

### EMS quarter hour

- **The solid line** is the meter's running average of this quarter; **the dashed line** runs on to where the estimate says it ends. It turns red when that is at or over the High limit.
- **The horizontal lines** are the shed limit (dashed), the High limit and the month peak.
- **A vertical mark** is a moment EMS stepped in for the peak this quarter (a setpoint lowered, an appliance shed); the last four are listed underneath.
- It reads the history of the meter's *current quarter average* sensor, so it needs the demand sensors. The quarter is the clock's; a meter that runs some seconds behind shows the previous quarter's value for those seconds, which the card leaves out.

### EMS battery

- **The bar** is the state of charge, with the device's floor and the reserve marked. It turns orange at or under the reserve.
- **What a stored kWh costs against the grid price now**, with whether discharging pays: see [What a stored kWh is worth](advanced/battery.md#what-a-stored-kwh-is-worth).
- **The round-trip efficiency** in use, learnt or configured, and how far the learning is.
- **What was lost standing by**, the reserve kept for a peak in kWh, and the sun still expected.

### EMS decisions

- **One bar per appliance and one for the battery**, coloured by what EMS decided: on, held for the peak, critical, waiting, off, not managed; for the battery also charging and discharging.
- **Hover** a piece for the time and the reason, as on the status sensor. **Click** a row for the sensor's history.
- It reads the history of the status sensors from Home Assistant's recorder, so it reaches back as far as the recorder keeps them.

### EMS month peak

- **One bar per day**: the highest quarter hour of that day, from the long-term statistics of the meter's *current quarter average* sensor. The highest day is orange, today is lighter.
- **The lines** are the High limit and the month peak as EMS has it, which is never under the *minimal peak* you set.
- A day the recorder has no statistics for has no bar. Statistics are written per hour, so today's bar can run up to an hour behind.

### EMS solar forecast

- **Per hour of today**: the forecast as it stood when the hour began (light) and what was produced (solid). The running hour is lighter.
- **Underneath**: how the last hours went against the forecast, and the share of the forecast EMS counts on, with the number of days it was learnt from. See [the forecast](battery.md).
- The hours are recorded from the moment EMS runs: on the first day there is little to see.

### EMS tile

- **The dot** is green, orange when *High* is on or the estimate is at the High limit, red when *Critical* is on, and grey when auto switching is off.
- **The line** reads the estimate against the High limit, the spare power and how many appliances are active. Without demand sensors it shows EMS's status.
