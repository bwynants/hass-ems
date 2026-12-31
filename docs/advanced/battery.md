# Home battery in depth

This page is the detail behind [Home battery](../battery.md): read that first for setting a battery up, its modes and its entities.

## In short

- **Taking a battery over takes two cycles**; giving it back sets it to 0 W first.
- **Restoring the reserve comes before the appliances**, and grows into the room they leave.
- **The round-trip efficiency is learnt** from the battery's two energy counters.
- **A stored kWh has a price:** what it was bought for, the efficiency and the cost per cycle decide when charging and discharging pay.
- **For a quarter-hour peak the battery waits** while it can still make it up, and the warnings follow the real meter.
- **The setpoint moves half way**, and is written again when it may have been lost.
- **Only part of the solar forecast is counted on.**

## Taking over and giving back

- **A new battery is not touched.** It starts `unmanaged`, in whatever mode it is in.
- **Taking over takes two cycles** on a battery with an operating-mode select: EMS first puts it in the mode that obeys the setpoint, and writes the setpoint in the next cycle. On some batteries the setpoint entity only exists in that mode. Whatever setpoint the battery still held from an earlier time stands for those 10 seconds.
- **The direction is chosen before the first setpoint**, also for 0 W, and again after every take-over.
- **The direction select is checked every cycle.** The Anker SOLIX integration keeps the direction in memory only: after it is reloaded the select reads *charge* again, and a discharge setpoint in force would then charge. When the select no longer shows the direction EMS chose, EMS chooses it again and writes the setpoint at once (0 W, the direction, the power), without waiting for the next scheduled write. The same happens when someone turns it by hand.
- **Giving back:** when you set the mode to `unmanaged`, the battery is set to 0 W and then put in the *operating mode to give the battery back in*, where one is configured. The same happens when the battery is removed from EMS, or EMS itself is removed. Without that option the battery stays where it is, at 0 W.
- **Not on a failure.** When EMS stops controlling for another reason (auto switching off, lost readings, a restart), the battery stays in the mode that obeys the setpoint, at 0 W: its own mode might discharge into a car.

## The reserve: restoring

What the reserve is for is in [The reserve](../battery.md#the-reserve).

- **Restoring comes before the appliances.** What the battery charges counts as house load, so a car on grid power is throttled to make room. Only when the house alone fills the quarter-hour limit does the battery charge less.
- **It grows into that room.** A car's setpoint follows a load that stays after about a minute and a half. So the battery takes what is free under the limit right now plus 800 W (`GRID_RAMP_W`), and more as the car comes down. Until it has, the house is over the limit by no more than those 800 W; a car already at its minimum is then shed as usual. The same holds for charging from the grid in `off_peak` and `forced`.

## Charging on the sun

The modes are in [Charging](../battery.md#charging).

- **On the average surplus, not the one of a moment.** On the sun the battery charges what the surplus has averaged over the last half minute (3 cycles). It starts once that average reaches 100 W and stops when it falls under 50 W. A kettle switched on for ten seconds lowers the charge instead of stopping it (on a small surplus, a few hundred watts, it does stop), and a surplus of a few tens of watts does not start it. For that half minute the battery may take a little from the grid, or leave a little of the sun to the grid.

## The efficiency, learnt

With the battery's two energy counters configured, EMS works the round-trip efficiency out itself and uses it in place of the configured figure.

- **What it counts:** what came out, plus what is still in the battery, over what went in, since the window started.
- **What the battery loses standing by is left out.** While it neither charges nor discharges, every percent its state of charge drops is counted as its own consumption, not as a conversion loss. That loss is there whether a kWh is stored or not, so it says nothing about what storing one costs. In winter, as a peak reserve only, it is nearly all the battery loses.
- **It takes a while.** A figure is given once the battery has charged three times its capacity in the window (21 kWh for a 7 kWh battery). Until then the configured efficiency is used. After ten capacities the window starts again; the last figure stands meanwhile.
- **A figure under 50 % or over 102 % is not taken:** that is a counter or a capacity that is wrong. The *Capacity* must be filled in.
- **Where to see it:** the attributes of the battery's status sensor: `efficiency` (in use, %), `efficiency_learned`, `efficiency_charged_kwh` of `efficiency_needed_kwh`, and `standby_kwh` (lost standing by in this window).
- **Which side the counters measure matters.** Counters on the battery's DC side leave the inverter's losses out and give too good a figure; the grid (AC) side is what a stored kWh really costs.
- **A discharge counter must not count the battery's own consumption.** EMS already adds what is lost standing by; a counter that goes up while the battery gives nothing counts it twice.
- **A battery without counters on its AC side** can be given two: see [the Anker SOLIX](../battery.md#energy-counters-on-the-ac-side) for how.

## What a stored kWh is worth

EMS weighs every kWh against the four prices of the set-up (import and export, peak and off-peak; see [Configuration](../configuration.md)), the battery's *round-trip efficiency* and its *cost per cycle*.

```
a stored kWh costs = what it was bought for ÷ efficiency + cost per cycle
```

| Decision | Happens when |
|---|---|
| Discharging for the house | the import price now is at least what a stored kWh costs; in the peak period of a dual tariff always, if the peak price is the higher one and is more than the cost per cycle |
| Charging on the sun | a kWh of sun stored now (export price ÷ efficiency + cost per cycle) costs less than the dearest import price |
| Charging from the grid in `off_peak` | the import price now ÷ efficiency + cost per cycle is less than the dearest import price |

With the default prices (0.40 / 0.20 import, 0.10 export), 85 % and no cost per cycle, a battery that only charges on the sun always pays on all three, and nothing is held back. It starts to matter with a cost per cycle, with a high export price, with dynamic prices (at an import price of 0.10 the battery leaves the house on the grid), and for what was charged from the grid.

**What it was bought for** is kept as one average for the energy above the reserve:

- **The sun is bought at the export price** of the moment it is stored: that is the income given up. **What comes from the grid is bought at the import price** of that moment. The sun's part of a charge is the surplus the battery is entitled to, after the appliances ahead of it; the rest is the grid's.
- **Each charge is mixed in by its energy.** 2 kWh of sun at 0.10 and 2 kWh from the grid at 0.20 make 4 kWh at 0.15.
- **So a kWh charged in the cheap period is not given back in it.** At 0.20 and 85 % it costs 0.235 out of the battery: more than the 0.20 it would save there, less than the 0.40 of the dear period. That matters after `off_peak`, `forced` or a one-off charge.
- **What was bought in the peak period is still given back in it.** At 0.40 and 85 % it costs 0.47 out of the battery, more than any import price. But what it cost is spent, and there is no dearer moment to keep it for: held back it would sit in a full battery, with no room for the sun to bring the average down. On a single tariff the price of the moment is all there is to go by, and the rule above stands.
- **It is one average, not a layer per source.** A battery that is half sun and half grid is discharged in the cheap period too (0.15 ÷ 0.85 is under 0.20), the grid's half with it.
- **Discharging leaves the average as it is**, and so does standing by. Down at the reserve nothing bought is left, and it starts again. The reserve itself is not in it: that is there for the quarter-hour peak, which is never weighed.
- **Where nothing is known** (a battery that has just been added, or one without a *capacity*) what is stored counts as sun at the export price of now. The average is kept over a restart, to the cent.

- **The cost per cycle** is the purchase price ÷ (capacity × number of cycles). 2,000 for 7 kWh and 6,000 cycles is about 0.05 per kWh.
- **Never weighed:** restoring the reserve, a discharge for the quarter-hour peak, `forced`, a one-off charge and a boost. Those are safety or your own choice.
- **Under the reserve the sun is always stored**, whatever exporting pays.
- The status reads *Waiting – discharging does not pay now* or *Waiting – charging does not pay now*, and the `stored_cost` and `price_now` attributes say why.

## The quarter-hour peak

The battery does not change how the appliances are treated: they are planned, throttled and shed exactly as without one.

- **The appliances do not see the battery discharge.** What it gives is added back to the grid reading and to the quarter so far before the appliances are judged. A car charger gets no extra room because the battery is covering the house.
- **Above the reserve** the battery covers the house anyway, so the meter ends the quarter lower than the appliances are planned for. That is extra margin.
- **Below the reserve it steps in only when nothing is left to cut:** no managed appliance is drawing, and the house alone would end the quarter over the High limit. It then gives what is too much, down to the device's discharge floor, and never more than the house draws.
- **Its own charging is not the house.** What the battery charges from the grid is on the meter too, but it is left out of what the house is over: stopping the charge is all it takes. So a house that fits under the limit by itself only stops the charge; the battery does not discharge for it. A battery that is `unmanaged` is not EMS's to stop, and what it charges counts as the house.
- **It does not start charging in a quarter an appliance is being cut for.** While a managed appliance draws there is no peak for the battery: the appliance is throttled or shed first. But with the meter over what the quarter still allows, the battery does not come on top of it with a charge. A charge that already runs goes on: the appliances after it are making room for it, which takes them a minute.
- **It waits while it can still make it up.** What the house is over is spread over the rest of the quarter: that is the *need*. The battery answers once the need reaches half its discharge power (1,750 W for a 3,500 W battery), not before. A peak in the house (an oven heating up) is often gone before then, and the reserve is left alone. If it stays, the need grows as the quarter runs out and the battery answers in time, with the other half of its power as margin. Once it answers, it goes on until the need is gone. While it waits the status is *Waiting – the peak can still be made up later*, nothing is charged, and the announcements are held as when it discharges.
- **Its first answer is the whole need; after that it moves part of the way.** Each cycle the discharge goes 40 % of the way to the need. The need is the meter's reading with the discharge added back, and a meter, or the battery's own sensor, can be a cycle or two behind the setpoint. Followed whole, such a reading would make the discharge swing between full power and nothing, and the quarter could end over the limit. A need within what the battery can give counts as covered while the discharge is on its way to it. Right after the first answer the need can read as nearly twice what it is, for the same reason; a battery that held the quarter keeps counting as holding it for three such cycles.
- **The warnings stay on the real meter.** *Quarterly Demand High* comes on when the quarter is still heading over the limit with the battery discharging at its maximum, or empty. While the battery covers what the house is over, or waits with the power to make it up, *High* and *Critical* stay off, as they do while an appliance can still be cut. If the quarter would end over the limit even with the battery at full power, they come on after 60 seconds all the same.
- **The announcement waits only while the battery covers the peak.** As with an appliance being cut, the *high* and *critical* announcements are held while the battery gives all that the house is over. A battery that is too small, at its maximum with the house still over, holds nothing back: the announcement goes out as without a battery, so someone can still switch something off.

See [Peak protection](../peak-protection.md) for the limits.

## The setpoint

- **It moves half way.** A setpoint that follows the sun or the house moves half the way to what is wanted at each write; a step under 300 W is taken whole. The battery's own meter is read less often than the grid meter, and without this a reading that lags would make the battery swing between nothing and full power.
- **Down at once; up every cycle on the sun, otherwise at most every 20 seconds.** Less power is written in the next cycle. More power is too while charging on the sun. Charging from the grid and discharging wait until 20 seconds after the last write: a meter that does not show that write yet reads as more room, and the battery would go over a limit or feed the grid.
- **Small changes are not written:** under 50 W, or 3 % of the setpoint when that is more. Going to 0 W, a peak discharge and a stop because EMS is not controlling are written at once.
- **Between charging and discharging it is at 0 W for 60 seconds**, counted from the last moment it charged (or discharged). A passing cloud therefore makes it change direction at most once a minute. A peak discharge does not wait.
- **The maximum is kept per direction.** Some integrations give the setpoint entity the maximum of the direction selected now. EMS then uses for each direction the maximum it showed when that direction was last selected.
- **While its power cannot be read**, nothing new is written: what it was last told stands.
- **The unchanged setpoint is written again when it may have been lost.** A device that restarted has forgotten it, and not every integration can read it back (the Anker SOLIX one shows what was last written, not what the device holds). So it is written again:
  - at once when the battery can be reached again after its entities were unavailable;
  - every 5 minutes while the battery does not do what it was told (its measured power more than 15 %, or 150 W, off the setpoint);
  - once an hour otherwise.
- **With a setpoint readback sensor the device answers that itself.** The unchanged setpoint is then written again only when the sensor shows that the device holds another one: a minute after the last write at the earliest (the sensor is polled), and every 5 minutes while it keeps differing. Within 20 W, or 3 % of the setpoint, it is the same setpoint. The clock and the "does not follow" rule above no longer apply; while the sensor cannot be read they do.
- A battery that takes less than it was offered for 30 seconds (nearly full) hands the rest on to the appliances after it.

## Which power sensor

What EMS needs to know is how much the battery adds to or takes off the grid reading. A sensor on the battery's DC side reads a few percent off that, because of the conversion losses.

- **While the battery does what it was told** (its measured power within 15 %, or 150 W, of the setpoint, and always in the 20 seconds after a write), EMS counts the setpoint rather than the measurement. A lagging meter and a DC-side meter therefore do not throw the setpoint off.
- **When it clearly does something else** (tapering off near full, another mode), the measurement is counted.

Where the integration offers both, still pick the sensor for the AC side (what the battery takes from or gives to the house): it is what the check on [whether the battery follows](../battery.md#repairs) compares with.

## The solar forecast

What the forecast is used for is in [The solar forecast](../battery.md#the-solar-forecast).

- **Only part of the forecast is counted on:** the share your panels delivered on three days in four, learned from the days before. Until five days are measured it is 70 %; after that the measured share weighs more as the days add up. The share is taken of the production before the house's load comes off: with 4 kW forecast, a share of 70 % and a house that draws 1 kW, 1.8 kW is counted.
- **The house's load per weekday and hour is learned** from EMS's own readings. That takes a couple of days. With a [workday sensor](../configuration.md) public holidays count as days off.
- **By itself it is information**, on the *Expected sun for the battery* sensor and the card. Only *Leave room for the sun* and "Smart" discharging act on it.
- **Today's own sun corrects the rest of today.** What the panels produced in the last three finished hours, divided by the forecast of those hours as it stood when each began, is today's ratio (`today_ratio`). The hours of today still to come are counted at a share halfway between the learned one and that ratio, never above 1 (`share_today`): after a morning at 30 % of its forecast and a learned share of 70 %, the afternoon counts for 50 %. Tomorrow keeps the learned share. There is no ratio until an hour of sun is over, nor when those hours had under 0.5 kWh of forecast; the learned share then stands.
- **What follows from it:** on a day far under its forecast, *Leave room for the sun* leaves less room and "Smart" discharging keeps more, from the next full hour on. At night nothing changes.
