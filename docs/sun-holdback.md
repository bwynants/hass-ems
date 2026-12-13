# Sun hold-back

## In short

- **What it is for.** A car on an `off_peak` charger is normally filled from the grid overnight. When tomorrow's sun is expected to deliver part of that, the hold-back stops the night charge earlier and leaves that part for the sun.
- **What it needs.** A car battery sensor on the appliance, the battery's capacity, and a solar forecast in Home Assistant's Energy dashboard. A connected sensor makes it much better.
- **It learns by itself** what your house draws and when the car is usually plugged in, per weekday and hour. That takes a couple of weeks.
- **Start in shadow.** In `shadow` it plans and keeps a daily review but changes nothing. Switch it to `on` once the review shows it would have worked for you.
- **It errs on the side of a full car.** Only surplus the charger can really use counts, only for the hours the car is usually home, and only 70 % of it.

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
3. **Weighted** by how often the car has been plugged in at that weekday and hour, and by a fixed caution of 70 %.

The sum is the *expected sun for the car*. From it:

```
grid charge until = charge target − expected sun ÷ battery capacity × 100
```

Example: target 80 %, a 60 kWh battery and 15 kWh of expected sun give 80 − 25 = 55 %. The night charges to 55 % and stops; the status reads *Off – waiting for tomorrow's sun*.

As the day passes and less sun is left to come, the level rises back to the target, so whatever the sun did not deliver is bought in the next cheap period.

## What it never does

- **It never holds back below the force-charge level.** *Force charge below* still charges at once.
- **It never acts on an unknown state of charge.** If the car's battery sensor drops out, charging continues as without the hold-back.
- **It never counts sun after *Car needed by*.** Set that to tomorrow morning and nothing is held back tonight.
- **It does not affect other modes.** `forced`, `partial_solar` and `full_solar` ignore it.
- **It does not stop surplus charging.** A held-back car still takes real surplus when there is some.

## Learning

| What | Learned from | Usable after |
|---|---|---|
| House load per weekday and hour | EMS's own readings: solar production less the surplus, with the managed appliances taken out | Two days for a rough figure per hour; it sharpens per weekday over the following weeks |
| Plug-in habit per weekday and hour | The appliance's connected sensor | The same; an hour never seen plugged in counts as "away" |

Both are running averages over roughly the last eight samples of each weekday-hour, so a changed routine shows within weeks. They are stored and survive restarts. While an hour has no house figure yet, it is skipped and the status reads `learning`.

## The entities

On the appliance's device (only for appliances with a car battery sensor):

| Entity | |
|---|---|
| **Sun hold-back** (select) | `off`, `shadow` or `on` |
| **Charge target** (number, %) | What the car should reach |
| **Expected sun for the car** (sensor, kWh) | The estimate. Attributes: `status` (`ok`, `off`, `no_capacity`, `no_forecast`, `learning`; with `no_capacity` the estimate is still shown, only `grid_charge_until` is missing, e.g. while no car is plugged in), `active`, `grid_charge_until`, `need_kwh`, `needed_by`, `hours` (the hour-by-hour working) and `review` |

The [dashboard card](dashboard-card.md) has a "Sun hold-back" block on the appliance: the off / shadow / on buttons, the reason when there is no plan, and the plan's figures (expected sun, grid charge until, charge target, needed to target, battery, car needed by). "Details" unfolds the hour-by-hour working and the daily review.

## The review: deciding whether to switch it on

The sensor's `review` attribute (and the diagnostics download) lists the last days, newest first:

| Field | Meaning |
|---|---|
| `car` | The car that was plugged in that night, where a connected-car sensor is configured |
| `planned_kwh` | What the hold-back left (or in shadow, would have left) unbought the night before |
| `offered_kwh` | What the sun could really have put in the car that day while it was plugged in |
| `covered_kwh` | The part of the plan the sun covered |
| `short_kwh` | The part it did not: how far the car would have been under its target by evening |
| `saving` | `covered_kwh` × (off-peak price − injection price) |

After two or three weeks in shadow: if `short_kwh` is usually zero or small and `saving` adds up, switch to **On**. If `short_kwh` is often large, the forecast or your routine does not suit it; leave it off.

## Limits to know

- The plug-in habit is a habit, not a fact. On the Saturday you go out, the car leaves less full than its target; that is what *Car needed by* and the force-charge level are for.
- The solar forecast's own error is not corrected, only discounted by the fixed 70 %.
- The house-load figure is learned from the moment the integration runs; older history is not read.
- If no forecast has been readable for 3 hours, the status becomes `no_forecast` and nothing is held back.
