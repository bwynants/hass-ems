# Sun hold-back

## In short

- **What it is for.** A car on an `off_peak` charger is normally filled from the grid overnight. When tomorrow's sun is expected to deliver part of that, the hold-back stops the night charge earlier and leaves that part for the sun.
- **What it needs.** A car battery sensor on the appliance, the battery's capacity, and a solar forecast in Home Assistant's Energy dashboard. A connected sensor makes it much better.
- **It learns by itself** what your house draws, when the car is usually plugged in, and how much of the solar forecast your panels really deliver. That takes a couple of weeks.
- **Start in shadow.** In `shadow` it plans and keeps a daily review but changes nothing. Switch it to `on` once the review shows it would have worked for you.
- **Optionally self-tuning.** In `auto` it is on, and it works out from the reviewed nights how much of the estimate to count on, per car. It needs a season of nights before it does anything different from `on`.
- **It errs on the side of a full car.** Only surplus the charger can really use counts, only for the hours the car is usually home, and only the share of the forecast that the sun delivered on most days (70 % until that is known).

## Is it for you

It pays when the car is regularly at home, plugged in, during daylight after a night on the charger. If the car leaves every morning, there is nothing to gain: the learned plug-in habit will say so and nothing will be held back.

It applies only to an appliance in `off_peak` mode. The saving per kWh is the difference between your off-peak price and what you are paid for injection.

## Setting it up

1. On the appliance (reconfigure it under the integration), set:

   | Field | |
   |---|---|
   | Car battery (SoC) sensor | Required. Also what makes the appliance an EV charger |
   | Connected sensor | Strongly recommended: without it the car is assumed to be home whenever the sun shines |
   | Car battery capacity (kWh) | The usable capacity |
   | Car battery capacity sensor | Instead of the number, for a charger that serves several cars: an entity giving the capacity of the car that is plugged in |
   | Car needed by | Optional: a date-time or time helper with the moment the car must be at its target |

2. Make sure **Settings → Dashboards → Energy** has a solar forecast (Forecast.Solar, Solcast, ...) on its solar source. EMS reads the same forecast; several arrays are added up.
3. Set the appliance's **Charge target** (default 80 %).
4. Set **Sun hold-back** to **Shadow**.

## What it works out

Every 10 seconds, for the hours from now until the end of the solar day (20:00, or the next day's 20:00 once today's sun is over) or until *Car needed by*, whichever comes first:

1. **Surplus per hour** = the solar forecast less the house's learned load for that weekday and hour.
2. **Usable** only when it covers the charger's minimum power (below that the car would import the rest), and up to its maximum.
3. **Weighted** by how often the car has been plugged in at that weekday and hour, and by the share of the forecast that is counted on (see [How much of the forecast is counted on](#how-much-of-the-forecast-is-counted-on)).

The sum is the *expected sun for the car*. From it:

```
grid charge until = charge target − expected sun ÷ battery capacity × 100
```

Example: target 80 %, a 60 kWh battery and 15 kWh of expected sun give 80 − 25 = 55 %. The night charges to 55 % and stops; the status reads *Off – waiting for tomorrow's sun*.

As the day passes and less sun is left to come, the level rises back to the target, so whatever the sun did not deliver is bought in the next cheap period.

## What it never does

- **It never holds back below the force-charge level.** *Force charge below* still charges at once.
- **It never holds back a one-off charge.** [Charge once](modes.md#charge-once) charges past the limit, and that night is left out of the review and the self-tuning.
- **It never acts on an unknown state of charge.** If the car's battery sensor drops out, charging continues as without the hold-back.
- **It never counts sun after *Car needed by*.** Set that to tomorrow morning and nothing is held back tonight.
- **It does not affect other modes.** `forced`, `partial_solar` and `full_solar` ignore it.
- **It does not stop surplus charging.** A held-back car still takes real surplus when there is some.

## Learning

| What | Learned from | Usable after |
|---|---|---|
| House load per weekday and hour | EMS's own readings: solar production less the surplus, with the managed appliances taken out | Two days for a rough figure per hour; it sharpens per weekday over the following weeks |
| Plug-in habit per weekday and hour | The appliance's connected sensor | The same; an hour never seen plugged in counts as "away" |
| The same, per car | The connected sensor together with the connected-car sensor, where one is configured | The same; until a car has its own figure for an hour, the charger's is used |

| Working day or day off, per hour | The optional workday sensor | A couple of weeks |
| Share of the forecast counted on | The forecast as it stood before sunrise, against what the panels produced that day | Five full days; 70 % until then |

The first two are running averages over roughly the last eight samples of each weekday-hour, so a changed routine shows within weeks. Everything learned is stored and survives restarts. While an hour has no house figure yet, it is skipped and the status reads `learning`.

## A habit per car

On a charger that serves several cars, with a connected-car sensor configured, each car gets its own plug-in habit next to the charger's. The charger's habit says "a car is usually plugged in on Tuesday at noon"; a car's own says whether it is that car.

The estimate uses the habit of the car that is plugged in. Where that car has no figure for an hour yet, the charger's stands in, so a car seen for the first time is not treated as never home. With no car plugged in, or without a connected-car sensor, the charger's habit is used as before.

EMS keeps a habit for at most six cars per charger.

## Working days and holidays

The house load and the plug-in habit are learned per weekday, which covers a fixed week, a four-day week included. What they cannot know is a day that breaks the pattern: a public holiday, a day's leave, a working Saturday. An optional workday sensor tells them.

### Setting it up

1. Add Home Assistant's **Workday** integration (Settings → Devices & services). Set your country, and under *Workdays* the days you really work: for a four-day week, Monday to Thursday.
2. In the EMS options, pick its binary sensor as **Workday sensor**.
3. For a day's leave, add the date under *Add holidays* in the Workday integration's options.

### What changes

- **Each hour is learned twice:** under its weekday as before, and under "working day" or "day off" as the sensor says. EMS also learns which of the two each weekday usually is.
- **A day that is what its weekday usually is** is expected exactly as before.
- **A day that is the other kind** is expected to go like that kind in general. A public holiday on a Tuesday is treated like a day off: the car is expected at home and the sun is held back for. A working Saturday is treated like a working day.
- **A weekday not seen often enough yet** takes its kind of day instead of the calendar's Monday-to-Friday guess.

Today's kind comes from the sensor's state; the next two days are asked from the Workday integration, every six hours. The sensor's `workdays` attribute on *Expected sun for the car* shows what EMS has for the coming days.

It takes a couple of weeks with the sensor configured before "working day" and "day off" are known well enough to stand in for a weekday. Until then, and without a sensor, the weekday's own habit is used.

## How much of the forecast is counted on

A solar forecast is wrong in its own way on every roof: one runs steadily high, another is right on clear days and far off under broken cloud. EMS measures that instead of assuming it.

- **What is recorded.** Each day, the forecast for that day as it stood just before its first hour of sun (the forecast the night's decision rested on), and what the panels then produced.
- **What is derived.** Per day, *produced ÷ forecast*. The share counted on is the value that the sun reached or beat on three days in four, so it follows the poorer days, not the average one.
- **Recent days weigh more.** A day counts half as much after two weeks, and 45 days are kept, so the share moves with the seasons.
- **Bounds.** Never more than 100 % of the forecast, also when the forecast runs low, and never less than 30 %.
- **A gradual start.** Until five days can be judged the share is 70 %. After that it moves from 70 % toward the measured value as days are added: with five days it is halfway, with a month it is nearly there.

A day is left out when its forecast was under 1 kWh, when EMS was not running before sunrise, or when the production readings have a hole of more than a tenth of the daylight hours (a restart, a lost sensor).

The share in use is on the card ("Share counted on") and in the sensor's `share` attribute; `forecast_share` is this forecast figure, also when `auto` uses a tuned share instead. The diagnostics download lists the days behind it under `sun_holdback.forecast_accuracy`: forecast, production and their ratio, with `typical` as the middle day (below 1 the forecast runs high for your roof).

If your inverter is limited in what it may export, production on bright days stays under the forecast. The share then comes out lower, which is right: that sun was not there for the car either.

## The entities

On the appliance's device (only for appliances with a car battery sensor):

| Entity | |
|---|---|
| **Sun hold-back** (select) | `off`, `shadow`, `on` or `auto` (on, [self-tuning](#self-tuning-the-auto-mode)) |
| **Charge target** (number, %) | What the car should reach |
| **Expected sun for the car** (sensor, kWh) | The estimate. Attributes: `status` (`ok`, `off`, `no_capacity`, `no_forecast`, `learning`; with `no_capacity` the estimate is still shown, only `grid_charge_until` is missing, e.g. while no car is plugged in), `active`, `grid_charge_until`, `need_kwh`, `needed_by`, `forecast_share` (the share of the forecast counted on), `forecast_share_learned` (false while it is still the 70 % default), `forecast_days` (the days it rests on), `share` and `share_source` (the share really in use, and whether it is the `default`, from the `forecast` or `tuned`), `tuning`, `tuned_share`, `tuned_level`, `tuned_nights`, `habit` and `habit_of` (whose plug-in habit the estimate uses: the connected car's name, or empty for the charger's; see [Self-tuning](#self-tuning-the-auto-mode)), `workdays` (the coming days as the [workday sensor](#working-days-and-holidays) has them), `hours` (the hour-by-hour working) and `review` |

The [dashboard card](dashboard-card.md) has a "Sun hold-back" block on the appliance: the off / shadow / on / self-tuning buttons, the reason when there is no plan, and the plan's figures (expected sun, grid charge until, charge target, needed to target, battery, car needed by, the share counted on, and in shadow and on what the self-tuning would use instead). "Details" unfolds the hour-by-hour working and the daily review.

## The review: deciding whether to switch it on

The sensor's `review` attribute (and the diagnostics download) lists the last days, newest first:

| Field | Meaning |
|---|---|
| `car` | The car that was plugged in that night, where a connected-car sensor is configured |
| `share` | The share of the estimate that was counted on that night |
| `planned_kwh` | What the hold-back left (or in shadow, would have left) unbought the night before |
| `offered_kwh` | What the sun could really have put in that car that day while it was plugged in: the surplus left after the appliances served before the charger. Sun that another car got does not count |
| `covered_kwh` | The part of the plan the sun covered |
| `short_kwh` | The part it did not: how far the car would have been under its target by evening |
| `saving` | `covered_kwh` × (off-peak price − injection price) |

After two or three weeks in shadow: if `short_kwh` is usually zero or small and `saving` adds up, switch to **On**. If `short_kwh` is often large, the forecast or your routine does not suit it; leave it off.

The review keeps 90 days.

## Self-tuning: the auto mode

### In short

- **`auto` is `on` with a share that tunes itself.** Once a day it replays the reviewed nights and uses the share of the estimate that would have worked best.
- **It is per car**, and it tells days the car is usually home from days it is only sometimes home.
- **It replaces the forecast share**; the two are never stacked. The replay already holds the forecast's error, the house-load error and the days the car was away.
- **It needs a connected sensor** and ten usable nights. Until then `auto` behaves exactly like `on`.
- **It may decide to hold nothing back.** If the car is often gone on the days in question, the share goes to 0.
- **`shadow` and `on` show what `auto` would use**, so you can judge it before switching.

### What it records

On the first night cycle with the car plugged in, the review notes: which car, what it still needs to reach its target, the sun estimate before any share is taken of it, the share in force, and the plug-in habit of the coming day.

The habit is a figure from 0 to 1: the part of that day's usable sun that falls in hours the car has usually been plugged in. A day with a habit of 0.7 or more is a "usually home" day, the rest are "sometimes home". It follows what the car really does, not the calendar: a fixed day off in a four-day week ends up with the weekend by itself.

### The replay

For each share from 0 % to 100 % in steps of 5, a night is replayed:

```
plan    = the smaller of (what the car needed) and (share × estimate)
covered = the part of the plan the sun offered
short   = the rest
score   = covered − 3 × short
```

A night counts half as much after three weeks. The share with the best score over the nights wins; when several score the same, the one closest to the current share stands. A share moves at most 10 points a day.

The 3 is how much a shortfall is minded. A shortfall costs no money, since the rest is bought in the next cheap period; what it costs is a car under its target in the evening. At 3, one kWh short cancels three kWh saved, which comes down to counting on what the sun delivered on roughly three days in four.

A night is replayed only when the need and the estimate were both at least 0.5 kWh. The replay does not depend on the share that was in force, so it keeps learning in every mode, and a share that fell to 0 climbs back when the sun delivers again.

### Which share is used

The most specific group that has ten usable nights:

1. this car on this kind of day;
2. this car on all days;
3. the charger over all cars;
4. the forecast share, as in `on`.

Without a connected-car sensor there is one "car", so the first two steps are the charger's.

### What you see

| Attribute | |
|---|---|
| `share`, `share_source` | The share in use, and whether it is `tuned`, from the `forecast`, or the `default` |
| `tuned_share` | What `auto` uses, or would use, for the connected car on a day like the coming one. Empty while there are too few nights |
| `tuned_level` | Which group it comes from: `car_day`, `car` or `charger` |
| `tuned_nights` | The nights that group rests on |
| `tuning` | `ok`, `learning` (too few nights) or `no_connected_sensor` |
| `habit` | The plug-in habit of the hours the estimate covers |

The diagnostics download has every group's share and night count under `sun_holdback.tuning`.

### What to expect

- **Nothing in winter.** With no sun to hold back for there are no usable nights, and nothing to gain either.
- **Weeks before the first tuned share**, and most of a season before each car has its own share per kind of day. The ladder above does the work until then.
- **Nights from before the update do not count**: they lack the figures the replay needs.

## Limits to know

- The plug-in habit is per car only with a connected-car sensor; without one it is per charger (any car plugged in). A car's own habit starts when that car is first seen after the update, so for a few weeks the charger's still fills the gaps.
- "Plugged in" is what is learned, not "at home": a car parked at home without the cable counts as away.
- The estimate and the offer both assume the charger's current range. A car that takes less than the charger allows gets less than either says.
- A one-off day at home (a public holiday, a day's leave) is only known with a [workday sensor](#working-days-and-holidays). A day off that moves from week to week has to be entered there too; otherwise every weekday looks like a "sometimes home" day.
- There is one workday sensor for the whole house. Two cars with different working weeks on one charger share it.
- The tuned share is never above 100 % of the estimate, also for a car that is home more than its habit says.
- The plug-in habit is a habit, not a fact. On the Saturday you go out, the car leaves less full than its target; that is what *Car needed by* and the force-charge level are for.
- The solar forecast is corrected as a whole day, by one share. An error that depends on the hour (morning shade, say) or on the kind of weather is not learned separately.
- The share is learned from the forecast before sunrise. During the day the forecast is usually better than that, so the share is on the cautious side then.
- The house-load figure is learned from the moment the integration runs; older history is not read.
- If no forecast has been readable for 3 hours, the status becomes `no_forecast` and nothing is held back.
