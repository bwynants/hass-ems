# Peak protection (capacity tariff)

## In short

- **What it is for.** The Belgian *capaciteitstarief* bills the highest quarter-hour average of the month. EMS keeps the managed appliances from setting a new one.
- **What you need.** Three sensors from your meter: the running average of the current quarter, the current power, and the month's highest quarter. Without the first and the last this feature does nothing.
- **How it acts.** It lowers an appliance's ampere setpoint step by step as the quarter fills up, cuts it to the minimum when that is not enough, and switches the appliance off only as a last resort.
- **A shed lasts until the next quarter.** An appliance switched off for the peak stays off for the rest of that quarter hour.
- **It applies in every mode** except `unmanaged`, the solar ones included: what the house already imports counts against the limit, and a setpoint the quarter has no room for is cut at once.
- **You are warned only when EMS cannot fix it.** The High and Critical sensors stay off while there is still a managed appliance to cut.

## What you need

Set these in the integration's options (see [Configuration](configuration.md)):

| Field | What it is |
|---|---|
| `demand_power_current_peak_sensor` | The running average power over the current quarter hour |
| `demand_power_consumed_sensor` | The current power consumption, used to project the quarter to its end |
| `demand_month_max_sensor` | The highest quarter-hour demand recorded this month |

Peak-aware control is always on; it has no effect until the first and the last of these are configured. Without `demand_power_consumed_sensor` the estimate does not look ahead: it is the average so far, and High and Critical come late. The values refresh about every 10 seconds.

## The limits

All values are in kW and are exposed as sensors (see [Entities](entities.md#quarter-hour-demand)).

| Limit | Value | Role |
|---|---|---|
| Month peak | The month's highest quarter so far, never below `minimal_peak_warning` (default 4) | What must not be exceeded |
| Critical limit | Month peak − `peak_critical_safety` (default 0.2) | Backstop: everything managed is shed |
| High limit | Month peak − `peak_high_safety` (default 0.4) | The instantaneous ceiling for grid import |
| Aim limit | High limit − 0.1 (fixed) | Where an appliance with a setpoint steers the quarter to end. The 0.1 kW covers the lag between writing a setpoint and the meter showing it |
| Shed limit | The aim limit | What an on/off appliance is kept on against, and what a start is judged on |

The thresholds are entered as plain numbers in the options; no helper entities are needed.

The quarter is the meter's, not the clock of Home Assistant: EMS learns how far the meter runs behind and counts on that. See [Peak protection in depth](advanced/peak-protection.md#the-quarter-is-the-meters).

## The connection's own limit

The limits above are about the average of a quarter. In a quarter that started quietly the draw of the moment may go well past them. On a small connection set the *Main fuse* (`main_fuse_amps`) and the *Connection type* (`connection_type`) as well: a ceiling on what the house imports at any moment.

| Connection type | What a fuse of 25 A allows |
|---|---|
| Single-phase, 230 V | 25 A × 230 V = 5.8 kW |
| Three-phase with neutral, 3 × 400 V + N | 3 × 25 A × 230 V = 17.3 kW |
| Three-phase without neutral, 3 × 230 V | √3 × 25 A × 230 V = 10.0 kW |

- **What it does.** No managed appliance is started, raised or kept on past it, whatever the quarter has room for. The setpoint is lowered first; an appliance that does not fit at its minimum is switched off after about 30 s, and with the quarter-hour sensors set it then stays off until the next quarter. Charging the home battery from the grid stays under it too.
- **It works without the quarter-hour sensors.** It only limits then: `forced` still imports at `min_amps` only.
- **It does not replace the fuse.** EMS answers within 10 to 30 seconds, and a fuse takes a small excess for that long. What EMS does not manage it cannot lower.
- **It counts the total.** One phase can be overloaded while the total is under the limit. Where one phase carries much more than the others, such as a single-phase charger on a three-phase connection, enter a lower value.
- **A discharging home battery is not counted on.** The limit is judged as if the battery were idle, except during a boost.
- **The status is the same** as for the peak: *held down by the peak limit*, *shed for the peak*.

## What happens as a quarter fills up

In this order:

1. **The setpoint is lowered** to what the ceiling allows.
2. **The setpoint is cut to `min_amps`.** An appliance whose setpoint is still above its minimum is never switched off: the short budget is answered with this cut first.
3. **The switch-off is deferred** while it can be (see [Shedding as late as possible](advanced/peak-protection.md#shedding-as-late-as-possible)).
4. **The appliance is shed** once the budget has been short for 3 consecutive cycles, about 30 s (`PEAK_GATE_SHED_CYCLES`). It is then locked out until the next quarter.
5. **Critical backstop.** If demand still reaches the Critical limit, every managed appliance is cut to its minimum and then switched off.

Starting is never debounced: an appliance that is off stays off the moment the budget is short.

The status sensor's `peak_limited_appliances` attribute lists the appliances the peak logic acted on in the current cycle, and each appliance's own `Status` sensor names the step it is in. An appliance that is switched on but draws nothing is not listed: acting on it takes nothing off the meter.

The details of each step (how the setpoint is planned, why the switch-off waits, how it ramps back up) are in [Peak protection in depth](advanced/peak-protection.md).

### An appliance that draws nothing

A charger with a full car is switched on but draws nothing. While the quarter has room for it, it stays on. Once the quarter has none, or at Critical, the appliance's setting *At a peak, switch off even when it draws nothing* (`idle_off_at_peak`) decides:

- **On (default): it is switched off** like any other, so it cannot start drawing in the middle of the peak.
- **Off: it stays on** as long as it draws less than 0.5 A (about 115 W), since switching it off takes nothing off the meter. A setpoint above the minimum is lowered to it. If it starts drawing and there is still no room, it is shed in the usual steps, so for about 30 s it may add its minimum to the peak. This needs a `power_sensor`; without a live reading it is switched off.

Outside a peak the setting does nothing. With [the connection's own limit](#the-connections-own-limit) set, it applies there as well.

## The High and Critical sensors

`Quarterly Demand High` means *a peak risk EMS cannot remove itself*.

- **High** turns on when the estimate is at or over the High limit (from minute 6 of the quarter, with 0.2 kW hysteresis) **and** no managed appliance is still drawing power. While there is load to cut or shed, the controller does that instead, and a High that was on turns off again. A home battery counts too while EMS has it charging, or while it covers the peak or waits with the power to.
- **Critical** turns on when the estimate is at or over the Critical limit (from minute 8) **and** High is on. It never stands without High, so it cannot turn on either while an appliance is still running.
- Once nothing sheddable is left (after a shed, or with a full car drawing nothing), High turns on if the estimate is still at the limit.
- A shed is given 20 s to show on the meter before the flags are judged, and the hold-back lapses after 60 s when EMS evidently is not shedding: see [When High and Critical turn on](advanced/peak-protection.md#when-high-and-critical-turn-on).
- With *Auto switching* off EMS cuts nothing, not even at Critical. Both sensors then go by the estimate alone, whatever is running.

`Max Power To Peak Limit` is a monitoring sensor only; the optimizer does not use it.

## When you have to act yourself

Once High or Critical is on, EMS has nothing left to cut: what remains is yours to switch off. The `Room Under Month Peak` sensor says how far to go.

- **Its value** is the average power the whole house may still draw from now to the end of the quarter without setting a new month peak.
- **`reduce_by`** is how much the current draw (`power`) is over that. Switch off that much and the quarter ends at the month peak; a little more and it ends under it.
- **`seconds_to_act`** is how long the house can go on at the current draw before all of that room is used up. A large `reduce_by` early in the quarter can wait, a small one near its end cannot: use this one to decide when to warn. It is empty while the draw fits, and 0 when there is no room left.
- **0** as the value means the peak can no longer be kept this quarter. Every kW less still lowers the new peak.
- In the first minute of a quarter the value is unknown.
- The [dashboard card](dashboard-card.md) shows this as a warning in the quarter-hour block while High or Critical is on, and the `high` and `critical` announcements carry the room, the current draw and `reduce_by`.

The figure is against the month peak itself, not the High limit: after a High the question is no longer the safety margin but the bill.

## Announcements

The `Quarterly Demand Alert` event entity fires at most once per quarter for each of *high*, *critical* and a closing message (*new month peak* or *cleared*), for use in notification automations. Its timing and attributes are in [Entities](entities.md#quarter-hour-demand). The [peak announcement blueprint](blueprints.md#peak-announcement) turns it into a message without writing an automation.

The announcement is held while EMS is throttling or shedding for the peak, the Critical backstop included, and while a home battery covers all of what the house is over (see [Battery](battery.md#the-quarter-hour-peak)). Acting on an appliance that draws nothing does not hold it, since that takes nothing off the meter: once everything managed is off, the announcement follows within a minute if the risk is still there.

The announcement is also held while nothing has to be switched off: what the house draws now still ends the quarter under the month peak (`reduce_by` is 0). High and Critical sit a margin under the month peak, so they can be on over a quarter that is not at risk. Once the draw no longer fits, the announcement follows at once; a quarter that fits to its end is not announced, and gets no *cleared* either.

A `high` or `critical` announcement carries what to do about it: `power` (what the house draws now), `room` (what it may draw on average to the end of the quarter to stay under the month peak) and `reduce_by` (the difference).

## With a home battery

A [home battery](battery.md) does not change how the appliances are treated: they are planned, throttled and shed as without one.

- What the battery discharges is added back to the grid reading and to the quarter so far before the appliances are judged, so its help is not room for a car charger.
- Under its reserve the battery discharges for a peak only when no managed appliance is left to cut and the house alone would end the quarter over the High limit.
- What the battery charges from the grid to restore its reserve counts as house load: the appliances make room for it.

The details are in [The quarter-hour peak](battery.md#the-quarter-hour-peak).

## When the meter stops reporting

Peak protection is only as good as the readings behind it. What EMS does when they go quiet or disappear is in [Restarts and lost measurements](advanced/restarts-and-lost-measurements.md).
