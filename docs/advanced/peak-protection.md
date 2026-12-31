# Peak protection in depth

This page is the detail behind [Peak protection](../peak-protection.md): read that first for what the feature does, its limits and its warnings.

## In short

- **The quarter is the meter's.** EMS learns how far the meter's quarter runs behind the clock.
- **Two ceilings bound the grid import:** the High limit at every moment, and the draw that ends the quarter at the shed limit.
- **A setpoint is planned on what the house usually draws**, not chased on every reading.
- **A switch-off comes as late as possible**, and lasts until the next quarter.
- **After a cut the setpoint climbs back in bounded steps.**
- **High and Critical are held back** while EMS still has something to cut, within bounds.

## The quarter is the meter's

A meter's clock is rarely the clock of Home Assistant: its running average may drop back some seconds after :00, :15, :30 and :45. What is billed is the meter's quarter, so EMS follows it.

- The offset is learned from the moment the running average drops back, and kept across restarts. Until the first reset has been seen it is 0.
- Every position in the quarter is counted on the meter's quarter: the projection, the first minute, the shed lockout and the alerts.

## Two ceilings

The optimizer scales each appliance against a **grid ceiling**, the lower of:

1. **The High limit**, as an instantaneous bound. It is constant through the quarter.
2. **The projected ceiling**: the average draw from now to the end of the quarter that ends it exactly at the shed limit, worked out from the quarter's energy so far and the seconds remaining.

The projection makes the setpoint step down progressively as a quarter tightens, well before the High limit itself is reached.

- The projection is skipped in the **first minute** of a quarter, because the meter's running average lags the reset. The High limit applies then, with the aim limit as a flat rate for a start and for a setpoint.
- The projection can only tighten the High limit, never loosen it for a start.
- In a steady quarter the projection binds from the first minute and keeps the estimate under the High limit. The 0.1 kW under the High limit is therefore the only margin EMS keeps of its own; no extra reserve is held back on the High limit. How careful EMS is, is set with `peak_high_safety`: a larger value lowers the High limit and everything under it.

### An appliance with a setpoint is its own reserve

While it runs above its minimum, a peak elsewhere in the house is answered by lowering it, so it does not need the shed margin as well.

- Its setpoint steers the quarter to the **aim limit** (0.1 kW under High). In the first minute, without a projection, it holds the aim limit as a flat rate, so the setpoint carries over the quarter boundary.
- Whether it may **stay on** is judged on the projection to the **High limit**, not the shed limit.
- An **on/off appliance** has nothing to lower and keeps the shed limit.
- While an on/off appliance runs on grid power **beside** it, or is about to, the appliance with a setpoint steers to the shed limit too and is judged on it, so it does not use up the room the on/off appliance is judged on.
- A **start** is always judged on the shed limit (the aim limit in the first minute of a quarter), never on the High limit.

### The setpoint is planned, not chased

While such an appliance runs on grid power its setpoint follows what the house *usually* draws: the median of the last three minutes (`PLAN_BASE_SECONDS`), not the reading of this cycle.

- A **short burst** (a kettle) does not move the setpoint. The energy it cost comes back through the projection, spread over the rest of the quarter.
- A **load that stays** moves it once, after about a minute and a half.
- The setpoint is left alone inside a **band**: it goes up only for 0.5 A or more (or to its maximum), down only for 0.2 A or more. A raise must also be worth it over the quarter, so late in a quarter it takes more (1 A with three minutes left, 3 A with one).
- A **lowering** must be worth it as well: under 0.05 A of quarter average (`PLAN_LOWER_WORTH_AMPS`) it is not written. That is 0.75 A with a minute to go and 4.5 A with ten seconds, where the ceiling swings by amps for a few watts. A cut the peak gate or the connection's own limit asks for is always written.
- **Ceilings from the previous quarter are not acted on.** Seconds before a boundary the rest-of-quarter rate can be hundreds of amps. A [refresh between two cycles](restarts-and-lost-measurements.md#one-cycle-three-steps) just after it may still have that reading; it drops the projections and holds the aim limit as a flat rate.
- **One reading does not cut to the minimum.** A car that starts to draw shows on the grid meter a cycle before its own power sensor reports it, so the house seems to draw that much more for one cycle. That reading is planned over like any burst.
- In the **last minute** the setpoint is not raised past the High limit: what is left of the budget is not worth a sprint that is cut again at the boundary.

All of this holds only while the appliance can still make up for it: as long as running on for another minute and acting then would still end the quarter under the High limit. It also holds when the minimum would not save the quarter any more, but switching off a minute from now still does: a cut now gains nothing then. Past that point the current reading decides and the cut is immediate.

### The setpoint gap

A charger draws less than the current it is allowed: at a 12.5 A limit it may draw 11.3 A. EMS learns that gap from the power sensor and adds it to the setpoint, so the appliance draws what was budgeted.

- The gap is capped at 2 A (`SETPOINT_GAP_MAX_AMPS`), so a car that holds back on its own, at its own limit or nearly full, does not wind the setpoint up.
- That cap bounds how far the setpoint sits above the budget, not the budget itself: a car that takes less leaves the quarter under-used, and the room for the rest of it grows. So the setpoint is not raised while the appliance has drawn well under it for a minute: more than 2 A under it, or a quarter of the setpoint when that is more (`SETPOINT_HOLD_BACK_SECONDS`, `SETPOINT_HOLD_BACK_SHARE`). It may still come down, and it is raised again as soon as the appliance takes what it is offered.
- It needs a power sensor; without one nothing is corrected.

### A car that draws nothing

When the charger is on but the car draws less than 0.5 A, the setpoint is not raised, whatever the state of charge. This covers a full car, a car not authorised with the charge card, and a car waiting on its own schedule.

- The setpoint may still be lowered, so a car that starts drawing starts no higher than the budget allows.
- The learnt setpoint gap is dropped.
- The charger stays switched on, so the car can still take power. Whether that holds when the quarter has no room is [a setting](../peak-protection.md#an-appliance-that-draws-nothing).
- As soon as the car draws again, the setpoint is steered as usual.
- It needs a power sensor.

### Several appliances share the room, minimum first

Priority decides who gets what is left, not who runs.

- Every appliance that runs on grid power (`forced`, a force-charged car, a one-off charge, `off_peak` at night or with `off_peak_full_by_day`) has its **minimum set aside**, plus 0.5 A (`RESERVE_MARGIN_AMPS`), before any setpoint is raised. A charger first in priority leaves a second one its minimum and takes the rest.
- An appliance that is **off** gets that only when its minimum still fits beside the minimums of the appliances ahead of it. Those lower their setpoint first; it starts once the room is really there.
- When the minimums do **not** fit, the appliance last in priority goes first: it is throttled to its minimum and then shed. An appliance is not shed while one after it in priority is still on.
- A short burst sheds neither: the appliances wait it out together, as a single one does.

### Base load counts

The import the house is already drawing counts against the ceiling in every mode. A charger in `off_peak`, `partial_solar` or `full_solar` is blocked, or once running throttled and then shed, when the base load plus its minimum would exceed the limit, exactly as a `forced` one is. An appliance's own draw is not counted twice.

**Without the demand sensors**, `forced` charging (and force-charging a car) imports at `min_amps` only: there is no limit to scale up against.

## The steps in detail

The order of the steps is in [What happens as a quarter fills up](../peak-protection.md#what-happens-as-a-quarter-fills-up).

### Cuts do not wait

A reduction the peak asks for does not wait for the appliance's write window (`fixed_amps_hysteresis_seconds`). It waits only for a short settle time after the previous write: 20 s (`PEAK_CUT_SETTLE_SECONDS`), the lag of the appliance's own power sensor.

This holds in every mode. A setpoint that follows the surplus (`partial_solar`, `full_solar`, `off_peak` by day) can end up over the ceiling when the surplus drops: a cloud over a charger at 16 A leaves it importing most of that. Then:

- The setpoint is cut at once to what the ceiling allows, and the appliance is listed in `peak_limited_appliances` with the status *held down by the peak limit*.
- From there it follows the surplus on its normal write window.
- As on grid power, nothing is cut while the appliance can still make up for it later in the quarter, and the hold after a cut applies.
- A move that only follows the sun, with the import under the ceiling, keeps its normal window in both directions.

### Why the switch-off waits three cycles

An appliance's own draw is added back into the budget from its power sensor, which reports more slowly than the grid meter. In the first cycle after a charger starts, the meter already shows the full import while the sensor still shows part of it, so the budget reads short for one cycle. The wait covers that. During those cycles the appliance is held at its minimum, so a real overload is still curbed at once.

### Keeping a running appliance on

Whether a **running** appliance may stay on is judged on the projected ceiling alone (and on [the connection's own limit](../peak-protection.md#the-connections-own-limit), where one is set). Late in a quarter that started quietly, the momentary draw may pass the High limit while the quarter estimate is still under the shed limit. The quarter still has room then, so the appliance stays on.

- It is kept on with its setpoint at least at `min_amps` (an on/off plug is simply left on), and is listed in `peak_limited_appliances`.
- The switch-off wait only counts cycles in which the quarter has no room either.
- This never grants extra power to start, does not apply in the first minute of a quarter, and is off while the grid reading is stale.
- A running on/off appliance is judged on its **measured draw** when that is above `min_amps`.

### Shedding as late as possible

A shed costs the rest of the quarter because of the lockout, and a load peak is often over within minutes. So when even the projection has no room, a running appliance is still not shed while this holds: if it keeps its current draw for 60 s more (`PEAK_SHED_GUARD_SECONDS`) and is switched off then, the quarter still ends under the shed limit with the rest of the house drawing what it draws now.

- The switch-off therefore comes when the house alone is about to fill the quarter. A short burst does not cost the appliance the quarter.
- The price: a quarter that does need the shed ends close to the shed limit rather than well under it. That is what the 0.1 kW under the High limit is the margin for; raise `peak_high_safety` for more.
- In the first minute, without a projection, the High limit stands in for it.
- The deferral is off while the grid reading is stale or the connection's own limit is passed, and it never starts an appliance.

## Ramping back up

- **Bounded steps.** With the quarter-hour sensors or a main fuse set, an upward setpoint write is at most 2 A (`FIXED_AMPS_MAX_STEP_UP`). Downward writes are never limited.
- **Hold after a cut.** After a cut made for the grid ceiling, in any mode, there is no upward write for 60 s (`PEAK_CUT_HOLD_SECONDS`): the load that pushed the setpoint down is usually still there. A throttle to the minimum by the peak gate does not start this hold.
- **Faster on grid power.** In `forced` mode, and in `off_peak` at night (or in all cheap hours with `off_peak_full_by_day`), the setpoint steps up every 30 s (`FIXED_AMPS_RAMP_UP_SECONDS`) instead of once per write window, so 6 → 16 A takes minutes rather than most of a quarter. The hold after a cut stays the brake.
- **Up on the average, down on the moment.** A setpoint that is not [planned](#the-setpoint-is-planned-not-chased) goes up on the lower of the current budget and its 30 s average (`SETPOINT_UP_AVERAGING_SECONDS`), and down on the current budget alone.
- **Using the quarter's budget.** Where the projected ceiling is the looser one (a quarter that started quietly), a running appliance's setpoint is scaled against the projection instead of the High limit, so it uses what the quarter still has room for. Three things bound it:
  - **The appliance's own maximum.** The setpoint also climbs there in steps of 2 A per write, not in one go.
  - **A minimum horizon.** In the last 3 minutes of a quarter (`PEAK_BUDGET_MIN_HORIZON_SECONDS`) the room beyond the High limit is counted as if 3 minutes were left, so it shrinks toward the boundary instead of growing. The setpoint steps down with it and arrives at the boundary close to what the next quarter can hold.
  - **No extra for a start or a first setpoint.** A start is judged on the lower of the two ceilings, and a setpoint written for the first time (after a start, or after a restart that could not read the old one) stays at what the High limit allows and climbs from there.

  At the quarter boundary the setpoint is cut back to what a whole quarter can hold at once. On a small connection, set [the connection's own limit](../peak-protection.md#the-connections-own-limit): without it EMS does not know the main fuse.
- **Lockout.** An appliance shed for the peak, by the optimizer or the Critical backstop, stays off until the next quarter: a restart would meet the same tight projection and be shed again. The lockout is stored, so a reload mid-quarter honours it.

## When High and Critical turn on

What the two sensors mean is in [The High and Critical sensors](../peak-protection.md#the-high-and-critical-sensors). The exact timing:

- **They are judged in the control cycle, after the decision**, on the reading that decision was made on. A load that comes on is therefore seen by the controller before it is judged: an appliance it cuts, or a battery that answers, holds the flags back in that same cycle. See [One cycle, three steps](restarts-and-lost-measurements.md#one-cycle-three-steps).
- **A shed is given 20 s to show on the meter** (`SHED_SETTLE_SECONDS`). The meter still reads the appliance for a cycle after EMS switched it off, and an estimate made on that reading says the quarter is lost when the shed has just saved it. The flags stay held back for those 20 s, and turn on after them only if the house alone is still over the limit. A meter can be later than that. For as long as the appliance's own power sensor still reads the load, the meter is taken to read it too, and for one cycle after; at most 60 s after the shed (`SHED_SETTLE_MAX_SECONDS`), so a sensor that never drops cannot hold the flags back.
- **The hold-back is bounded.** If the estimate stays over the Critical limit for 60 s (`CRITICAL_HOLD_BACK_SECONDS`) with an appliance still running, the optimizer is evidently not shedding (its grid reading disagrees with the demand side, for example a frozen grid sensor), so High and Critical turn on together and the backstop sheds regardless.
- Because the optimizer sheds as late as possible, the estimate may sit over the Critical limit for minutes while an appliance is deliberately kept on. Those 60 s therefore only count once the quarter would end at or over the High limit even with the running appliances switched off now, a point a working optimizer never reaches.
