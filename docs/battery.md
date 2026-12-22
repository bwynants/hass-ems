# Home battery

## In short

- **What it is for.** A home battery stores the sun for the house, and keeps a reserve for the quarter-hour peak.
- **What you need.** A state-of-charge sensor, a power sensor, and a number entity that sets the battery's power. Any battery with those works; one that only has modes does not. See [Is your battery suitable](#is-your-battery-suitable).
- **A preset fills in the entities** of a battery EMS knows: for now the Anker SOLIX Solarbank Max AC.
- **Below its reserve the battery comes first.** It takes the sun before any appliance, and is charged back up from the grid in the cheap tariff period.
- **Above its reserve it follows its priority and its mode**, like an appliance.
- **It never charges another battery** (a car, for one), unless you ask for it once: a [boost](#a-boost-the-battery-for-the-car-once). It discharges for the house and for appliances that are not themselves a battery.
- **It weighs what a stored kWh costs** against your prices: storing and discharging happen when they pay.
- **A new battery starts `unmanaged`.** EMS counts with it but does not drive it, and its status says what EMS would do. Choose another mode when that looks right.
- **One battery** per EMS entry.

## Is your battery suitable

EMS drives the battery itself: every control cycle (10 seconds) it works out the power and writes it. That needs a battery whose integration offers:

| | |
|---|---|
| A state of charge sensor (%) | Required |
| A power sensor (W) | Required. One signed sensor (positive charging), or one for charging and one for discharging. Preferably what the battery takes from and gives to the grid (the AC side): see [Which power sensor](#which-power-sensor) |
| A number entity for the power | Required. Signed (negative discharges, or the other way round), or with a separate select for the direction. In W or kW; another unit (amps, percent) with the watts one unit stands for |
| A select for the operating mode | Optional. For a battery that only obeys the setpoint in one of its modes |

The battery's own self-consumption mode is not used. In it the battery would discharge into a car on grid power, and a reserve could not be kept.

**Not supported:** a battery that cannot be told a power. Those that only switch between modes (self-consumption, hold, force charge), take a target for the grid instead of for themselves, or only let their backup reserve be moved, leave the regulating to the device. The rules below, the priority order and "never into a car" first, cannot be kept on them.

**How to check yours:** in Home Assistant, open the battery's device and look for a number entity in W or kW that makes it charge or discharge at that power when you change it by hand. If setting it to 500 makes the battery charge 500 W, and its own power sensor follows, it will work.

**The battery must not have a watchdog problem you cannot live with.** If Home Assistant stops, EMS first sets the battery to 0 W. If Home Assistant crashes, the battery keeps doing what it was last told, up to its own limits. See [Safety](#safety).

## Setting it up

Open the integration, **Add home battery**:

1. **Pick the battery**: a preset, or *Another battery: set it up by hand*.
2. **With a preset, pick the battery's device.** EMS looks its entities up and fills in the form of the next step. They are found by the id the battery's integration gives them, not by name, so renamed entities are found too. An entity the device does not have (any more) is named at the top of the form, for you to fill in.
3. **Check the form:**

| Field | Required | |
|---|---|---|
| Name | ✅ | |
| Priority | ✅ | Where the battery stands among the appliances above its reserve. Lower numbers first |
| State of charge sensor | ✅ | In percent |
| Charge power sensor | ✅ | In watts. Without a discharge sensor it is taken to be signed |
| Discharge power sensor | ❌ | For a battery that reports the two directions apart |
| Power setpoint | ✅ | The number entity that sets the power. Its minimum, maximum and step are used |
| Direction select | ❌ | The select that says whether the setpoint charges or discharges. Without one the setpoint is taken to be signed |
| Operating mode select | ❌ | EMS switches it to the mode that obeys the setpoint before it writes |
| Capacity (kWh) | ❌ | For the reserve in kWh and for [leaving room for the sun](#the-solar-forecast) |
| Maximum charge power (W) | ❌ | Lower than the setpoint entity's maximum |
| Maximum discharge power (W) | ❌ | Lower than the setpoint entity's maximum: 800 W on an ordinary socket, for example |
| Discharge floor of the device (%) | ❌ | The state of charge the device itself never goes below (default 5) |
| Round-trip efficiency (%) | ❌ | What comes back out of what goes in (default 85). See [What a stored kWh is worth](#what-a-stored-kwh-is-worth) |
| Charge energy counter | ❌ | A counter of what the battery took from the house (kWh), on its AC side. With the next one, the efficiency is learnt instead of taken from the figure above. See [The efficiency, learnt](#the-efficiency-learnt) |
| Discharge energy counter | ❌ | A counter of what the battery gave to the house (kWh), on its AC side |
| Cost per cycle (per kWh) | ❌ | The wear per kWh discharged, in the currency of your prices (default 0: left out) |
| Minimum discharge power (W) | ❌ | A shortfall under this is not discharged for (default 100; 0 discharges for any shortfall) |
| Charge limit of the device (%) | ❌ | The state of charge at which it stops charging (default 100). Set it to the charge limit in the battery's own app: with a higher value here, a battery that stops at its own limit is reported as not doing what EMS asked |

| Watts per unit of the setpoint | ❌ | Only for a setpoint that is not in W or kW: 230 for one in amps at 230 V, a hundredth of the rated power for one in percent |
| Setpoint discharges on a positive value | ❌ | For a signed setpoint that works the other way round |
| Power sensor is negative while charging | ❌ | For a single signed power sensor that works the other way round |
| Setpoint readback sensor | ❌ | A sensor that reads the setpoint the device itself holds (W). See [The setpoint](#the-setpoint) |
| Readback is positive while discharging | ❌ | For a readback that is positive while discharging and negative while charging |

4. **With a direction or an operating-mode select, a last step asks which of its options means what.** The options are read from the entity. For the operating mode these are the option that obeys the setpoint and, optionally, the option to [give the battery back](#taking-over-and-giving-back) in.

Then:

1. Leave the mode on **Unmanaged** for a day. The status sensor's `would_power` and `would_reason` attributes, and the [card](dashboard-card.md), show what EMS would do. Meanwhile the battery runs in its own mode: in a self-consumption mode with its own meter it also discharges into a car that is charging, which EMS cannot stop. Keep this phase short, or put the battery in a mode that does not discharge.
2. Set the **Peak reserve**.
3. Choose a mode.

### Anker SOLIX Solarbank Max AC

Not tested on the device. The preset was written from the source of the official integration (`anker-charging/ha-anker-solix-official`, version 1.5.1) and has to be confirmed on your unit.

- Use that integration, which talks to the battery locally over Modbus, and switch on third-party control in the Anker app.
- **The preset fills in:** the state of charge, the battery charging and discharging power, the battery power setpoint, the battery power direction (*charge* / *discharge*), and the operating mode, with *third-party control* as the mode that obeys the setpoint and *self-consumption* as the mode to give the battery back in. The capacity and the device's two charge limits are read from the device.
- **Maximum power:** the setpoint entity allows up to 10 kW, whatever the battery can do. The preset therefore fills in the factory defaults: 3,000 W charging and 800 W discharging. Raise the discharge power to 3,500 W only once the battery is on a dedicated circuit and that is unlocked in the Anker app.
- **The setpoint and the direction only exist in third-party control.** In any other mode those two entities are unavailable in Home Assistant. That is expected: EMS switches the mode first and writes a cycle later.
- Firmware up to 1.0.2.23 stops answering when the internet connection drops.
- **Reading the setpoint back.** The integration's setpoint entity shows what was last written, not what the battery holds. Home Assistant's own `modbus` integration can read it next to the Anker integration (tested on a Solarbank Max AC); pick the sensor as *Setpoint readback sensor* and switch on *Readback is positive while discharging*:

  ```yaml
  modbus:
    - name: anker_solix_readback
      type: tcp
      host: 192.168.1.50        # the battery's address
      port: 502
      sensors:
        - name: Anker Setpoint Readback
          unique_id: anker_setpoint_readback
          device_address: 1
          address: 10071        # + discharging, - charging
          input_type: holding
          data_type: int32
          unit_of_measurement: W
          device_class: power
          scan_interval: 30
  ```

- <a id="energy-counters-on-the-ac-side"></a>**Energy counters on the AC side.** The preset fills in the battery's own two counters (*cumulative charge energy* and *cumulative discharge energy*). Replace them: they measure the cells, not what the battery takes from and gives to the house. The conversion losses are not in them, and the discharge counter also goes up while the battery stands by (0.2 to 0.3 kWh a day on a Solarbank Max AC), so the learnt efficiency comes out too high. The same holds for the battery in the Energy dashboard, which then shows a discharge on a day the battery gave nothing. The battery has no kWh counters on its AC side, but it has the power there, and Home Assistant can add that up:

  1. **Settings → Devices & services → Helpers → Create helper → Integral sensor**, twice:

     | | Charged | Discharged |
     |---|---|---|
     | Input sensor | the integration's `grid_import_power` (in Dutch *Afnemend vermogen van het net*) | the integration's `load_power` (in Dutch *Thuis Lading*) |
     | Metric prefix | k | k |
     | Time unit | Hours | Hours |
     | Integration method | Left Riemann sum | Left Riemann sum |
     | Max sub-interval | 1 minute | 1 minute |
     | Device class | Energy | Energy |

     The maximum sub-interval keeps the helper counting while the power does not change.
  2. In EMS, open the battery (**Reconfigure**) and pick the two helpers as *Charge energy counter* and *Discharge energy counter*. They start at 0; EMS takes that as a replaced counter and starts its window again.
  3. In **Settings → Dashboards → Energy**, pick the same two helpers for the battery, and the two power sensors for its power.

  Checked on one Solarbank Max AC without an Anker meter: there the two power sensors follow what the battery takes and gives at its own connection, within 1 %. Check on yours that they read 0 while the battery does nothing and the house draws power.
- Features of the Anker app (backup reserve, fast charging, storm guard) override the setpoint. EMS reports a battery that does not do what it was told, see [Repairs](#repairs).

## Taking over and giving back

- **A new battery is not touched.** It starts `unmanaged`, in whatever mode it is in.
- **Taking over takes two cycles** on a battery with an operating-mode select: EMS first puts it in the mode that obeys the setpoint, and writes the setpoint in the next cycle. On some batteries the setpoint entity only exists in that mode. Whatever setpoint the battery still held from an earlier time stands for those 10 seconds.
- **The direction is chosen before the first setpoint**, also for 0 W, and again after every take-over.
- **The direction select is checked every cycle.** The Anker SOLIX integration keeps the direction in memory only: after it is reloaded the select reads *charge* again, and a discharge setpoint in force would then charge. When the select no longer shows the direction EMS chose, EMS chooses it again and writes the setpoint at once (0 W, the direction, the power), without waiting for the next scheduled write. The same happens when someone turns it by hand.
- **Giving back:** when you set the mode to `unmanaged`, the battery is set to 0 W and then put in the *operating mode to give the battery back in*, where one is configured. The same happens when the battery is removed from EMS, or EMS itself is removed. Without that option the battery stays where it is, at 0 W.
- **Not on a failure.** When EMS stops controlling for another reason (auto switching off, lost readings, a restart), the battery stays in the mode that obeys the setpoint, at 0 W: its own mode might discharge into a car.

## How it is driven

### The reserve

The **Peak reserve** (default 20 %) is what the battery keeps for a quarter-hour peak.

- **Below it the battery comes first**, whatever its priority: it takes the sun before any appliance.
- **It is restored from the grid** in the cheap tariff period, up to the reserve and no further. On a single tariff it is restored at any time. Restoring starts 3 % under the reserve, so charging and discharging do not alternate at the boundary.
- **Restoring comes before the appliances.** What the battery charges counts as house load, so a car on grid power is throttled to make room. Only when the house alone fills the quarter-hour limit does the battery charge less.
- **It grows into that room.** A car's setpoint follows a load that stays after about a minute and a half. So the battery takes what is free under the limit right now plus 800 W (`GRID_RAMP_W`), and more as the car comes down. Until it has, the house is over the limit by no more than those 800 W; a car already at its minimum is then shed as usual. The same holds for charging from the grid in `off_peak` and `forced`.
- **What a peak can draw on** is the reserve less the device's discharge floor. With a 7 kWh battery, a reserve of 30 % and a floor of 10 %, that is 1.4 kWh: 24 minutes at 3.5 kW.

### Charging

Above the reserve the battery charges according to its mode:

| Mode | Charging |
|---|---|
| `full_solar` (*Solar only*) | The sun only |
| `partial_solar` | Starts once the sun covers part of the battery's minimum charge power and takes the rest from the grid. Only offered when the power setpoint has a minimum of 200 W or more |
| `off_peak` (*Off-peak from the grid*) | The sun by day; from the grid in the cheap tariff period. Only offered with a peak tariff sensor |
| `forced` (*Always from the grid*) | From the grid whenever there is room under the quarter-hour limit |
| `unmanaged` | EMS does not drive the battery |

- **On the minute's surplus, not the one of a moment.** On the sun the battery charges what the surplus has averaged over the last minute. It starts once that average reaches 100 W and stops when it falls under 50 W. A kettle switched on for ten seconds lowers the charge a little instead of stopping it, and a surplus of a few tens of watts does not start it. Every start and stop is a write to the device. For that minute the battery may take a little from the grid, or leave a little of the sun to the grid.
- **The sun is shared by priority.** Appliances with a lower priority number take the surplus first; the battery takes what they leave, up to its maximum charge power; appliances after it get the rest. A full battery takes nothing.
- **Charging from the grid stays under the quarter-hour limit**, and takes the room the appliances ahead of the battery leave.
- **[Charge once](modes.md#charge-once)** works for the battery too: one charge from the grid, now or in the next cheap period.

In `full_solar` in winter there is little surplus, and the battery is then only the peak reserve.

### Discharging

Above the reserve the battery covers what the house draws beyond the sun, in the peak and the off-peak period alike.

- **Never more than the house draws.** Counted are the house itself and the managed appliances that are not a battery. An appliance with a car battery sensor is a battery; so is one with *This appliance is a battery* switched on.
- **So it never charges another battery.** A car on grid power draws from the grid, whatever the battery does. The one exception is a [boost](#a-boost-the-battery-for-the-car-once).
- **Not for a small shortfall.** Under the *minimum discharge power* (100 W), averaged over a minute, the battery stays off; once discharging it goes on down to half of that. At a few tens of watts a battery mostly feeds its own losses.
- **Only when it pays**: see [What a stored kWh is worth](#what-a-stored-kwh-is-worth).
- **When you let it**: see [Discharging for the house: when](#discharging-for-the-house-when).
- **Not while its mode is charging it from the grid** (`off_peak` in the cheap period, `forced`, a one-off charge): what it gave the house it would buy back a moment later.
- **Down to the reserve.** Having reached it, the battery discharges again once it is 2 % above.

### The efficiency, learnt

With the battery's two energy counters configured, EMS works the round-trip efficiency out itself and uses it in place of the configured figure.

- **What it counts:** what came out, plus what is still in the battery, over what went in, since the window started.
- **What the battery loses standing by is left out.** While it neither charges nor discharges, every percent its state of charge drops is counted as its own consumption, not as a conversion loss. That loss is there whether a kWh is stored or not, so it says nothing about what storing one costs. In winter, as a peak reserve only, it is nearly all the battery loses.
- **It takes a while.** A figure is given once the battery has charged three times its capacity in the window (21 kWh for a 7 kWh battery). Until then the configured efficiency is used. After ten capacities the window starts again; the last figure stands meanwhile.
- **A figure under 50 % or over 102 % is not taken:** that is a counter or a capacity that is wrong. The *Capacity* must be filled in.
- **Where to see it:** the attributes of the battery's status sensor: `efficiency` (in use, %), `efficiency_learned`, `efficiency_charged_kwh` of `efficiency_needed_kwh`, and `standby_kwh` (lost standing by in this window).
- **Which side the counters measure matters.** Counters on the battery's DC side leave the inverter's losses out and give too good a figure; the grid (AC) side is what a stored kWh really costs.
- **A discharge counter must not count the battery's own consumption.** EMS already adds what is lost standing by; a counter that goes up while the battery gives nothing counts it twice.
- **A battery without counters on its AC side** can be given two: see [the Anker SOLIX](#energy-counters-on-the-ac-side) for how.

### What a stored kWh is worth

EMS weighs every kWh against the four prices of the set-up (import and export, peak and off-peak; see [Configuration](configuration.md)), the battery's *round-trip efficiency* and its *cost per cycle*.

```
a stored kWh costs = what it was bought for ÷ efficiency + cost per cycle
```

| Decision | Happens when |
|---|---|
| Discharging for the house | the import price now is at least what a stored kWh costs; in the peak period of a dual tariff always, unless the cost per cycle alone is more than the import price |
| Charging on the sun | a kWh of sun stored now (export price ÷ efficiency + cost per cycle) costs less than the dearest import price |
| Charging from the grid in `off_peak` | the import price now ÷ efficiency + cost per cycle is less than the dearest import price |

With the default prices (0.40 / 0.20 import, 0.10 export), 85 % and no cost per cycle, a battery that only charges on the sun always pays on all three, and nothing changes. It starts to matter with a cost per cycle, with a high export price, with dynamic prices (at an import price of 0.10 the battery leaves the house on the grid), and for what was charged from the grid.

**What it was bought for** is kept as one average for the energy above the reserve:

- **The sun is bought at the export price** of the moment it is stored: that is the income given up. **What comes from the grid is bought at the import price** of that moment. The sun's part of a charge is the surplus the battery is entitled to, after the appliances ahead of it; the rest is the grid's.
- **Each charge is mixed in by its energy.** 2 kWh of sun at 0.10 and 2 kWh from the grid at 0.20 make 4 kWh at 0.15.
- **So a kWh charged in the cheap period is not given back in it.** At 0.20 and 85 % it costs 0.235 out of the battery: more than the 0.20 it would save there, less than the 0.40 of the dear period. That matters after `off_peak`, `forced` or a one-off charge.
- **What was bought in the peak period is still given back in it.** At 0.40 and 85 % it costs 0.47 out of the battery, more than any import price. But what it cost is spent, and there is no dearer moment to keep it for: held back it would sit in a full battery, with no room for the sun to bring the average down. On a single tariff the price of the moment is all there is to go by, and the rule above stands.
- **It is one average, not a layer per source.** A battery that is half sun and half grid is discharged in the cheap period too (0.15 ÷ 0.85 is under 0.20), the grid's half with it.
- **Discharging leaves the average as it is**, and so does standing by. Down at the reserve nothing bought is left, and it starts again. The reserve itself is not in it: that is there for the quarter-hour peak, which is never weighed.
- **Where nothing is known** (just after this was added, or without a *capacity*) what is stored counts as sun at the export price of now. The average is kept over a restart, to the cent.

- **The cost per cycle** is the purchase price ÷ (capacity × number of cycles). 2,000 for 7 kWh and 6,000 cycles is about 0.05 per kWh.
- **Never weighed:** restoring the reserve, a discharge for the quarter-hour peak, `forced`, a one-off charge and a boost. Those are safety or your own choice.
- **Under the reserve the sun is always stored**, whatever exporting pays.
- The status reads *Waiting – discharging does not pay now* or *Waiting – charging does not pay now*, and the `stored_cost` and `price_now` attributes say why.

### Discharging for the house: when

The *Discharge for the house* select says in which tariff period the battery discharges for the house.

| Choice | Off-peak period | Peak period |
|---|---|---|
| **Always** (default) | Discharges down to the reserve | Discharges down to the reserve |
| **Smart** | Discharges only what tomorrow's sun is expected to refill; the rest is kept for the peak period | Discharges down to the reserve |
| **Only in the peak period** | Keeps everything for the peak period | Discharges down to the reserve |
| **Never** | Does not discharge | Does not discharge |

- **"Never" makes the battery a reserve for the quarter-hour peak alone.** It still charges on the sun as its mode says, a [quarter-hour peak](#the-quarter-hour-peak) is still answered, and a [boost](#a-boost-the-battery-for-the-car-once) still runs: you ask for that one yourself. The status reads *Kept – discharging for the house is off*.
- **That is not the same as a reserve of 100 %.** A battery under its reserve is restored from the grid in the off-peak period and takes the sun before every appliance. With "Never" it charges on the sun only, in its turn.
- **"Smart"** uses the [solar forecast](#the-solar-forecast): the battery discharges down to `charge limit − expected sun ÷ capacity × 100`, the same figure as [Leave room for the sun](#leave-room-for-the-sun). That sun would otherwise be exported. With no forecast, or no capacity configured, it keeps everything.
- **Without a peak tariff sensor** there is no off-peak period: only *Always* and *Never* are offered, and a stored *Smart* or *Only in the peak period* runs as *Always*.
- With *Smart* and *Only in the peak period* the status reads *Kept for the peak period* in the off-peak period; the `offpeak_floor` attribute is the level it keeps.
- *Smart* does not know when the next peak period starts or what the house will need in it: it only looks at whether the sun will refill what is discharged.
- The select was called *Discharge in the off-peak period* up to 0.18.0, and *Only in the peak period* was its *Never*. An existing entity keeps its entity id and what it was set to.

### A boost: the battery for the car, once

*Charge once* on a charger has a third choice with a battery: **Now, with the battery** (`now_battery`). It is a one-off charge like *Now*, and for as long as it runs the battery may discharge for that charger.

- **The battery covers the charger's draw with the house's**, up to its maximum discharge power.
- **The charger sees what the battery gives**, so it charges faster than the quarter-hour limit alone allows: with 3.5 kW from the battery under a limit of 3.6 kW, up to about 7 kW. The limit on the meter itself still holds.
- **It is not weighed** against what a stored kWh costs, and ignores what is kept for the peak period: you asked for it.
- **It stops at *Boost: discharge down to*** (a number on the battery; default the peak reserve). It never goes under the reserve, whatever is set. The charge then goes on from the grid: the select reads *Now*.
- **It ends with the charge:** the car is full or unplugged, another car is plugged in, the time limit passes (*Charge once for at most*), or you choose another mode. See [Charge once](modes.md#charge-once).
- While a boost runs, every appliance sees what the battery gives, not only the one that asked.
- The status reads *Discharging – boost for a one-off charge*.

### The quarter-hour peak

The battery does not change how the appliances are treated: they are planned, throttled and shed exactly as without one.

- **The appliances do not see the battery discharge.** What it gives is added back to the grid reading and to the quarter so far before the appliances are judged. A car charger gets no extra room because the battery is covering the house.
- **Above the reserve** the battery covers the house anyway, so the meter ends the quarter lower than the appliances are planned for. That is extra margin.
- **Below the reserve it steps in only when nothing is left to cut:** no managed appliance is drawing, and the house alone would end the quarter over the High limit. It then gives what is too much, down to the device's discharge floor, and never more than the house draws.
- **Its own charging is not the house.** What the battery charges from the grid is on the meter too, but it is left out of what the house is over: stopping the charge is all it takes. So a house that fits under the limit by itself only stops the charge; the battery does not discharge for it. A battery that is `unmanaged` is not EMS's to stop, and what it charges counts as the house.
- **It does not start charging in a quarter an appliance is being cut for.** While a managed appliance draws there is no peak for the battery: the appliance is throttled or shed first. But with the meter over what the quarter still allows, the battery does not come on top of it with a charge. A charge that already runs goes on: the appliances after it are making room for it, which takes them a minute.
- **It waits while it can still make it up.** What the house is over is spread over the rest of the quarter: that is the *need*. The battery answers once the need reaches half its discharge power (1,750 W for a 3,500 W battery), not before. A peak in the house (an oven heating up) is often gone before then, and the reserve is left alone. If it stays, the need grows as the quarter runs out and the battery answers in time, with the other half of its power as margin. Once it answers, it goes on until the need is gone. While it waits the status is *Waiting – the peak can still be made up later*, nothing is charged, and the announcements are held as when it discharges.
- **Its first answer is the whole need; after that it moves part of the way.** Each cycle the discharge goes 40 % of the way to the need. The need is the meter's reading with the discharge added back, and a meter, or the battery's own sensor, can be a cycle or two behind the setpoint. Followed whole, such a reading made the discharge swing between full power and nothing about once a minute, and the quarter ended over the limit. A need within what the battery can give counts as covered while the discharge is on its way to it. Right after the first answer the need can read as nearly twice what it is, for the same reason; a battery that held the quarter keeps counting as holding it for three such cycles.
- **The warnings stay on the real meter.** *Quarterly Demand High* comes on when the quarter is still heading over the limit with the battery discharging at its maximum, or empty. While the battery covers what the house is over, or waits with the power to make it up, *High* and *Critical* stay off, as they do while an appliance can still be cut. If the quarter would end over the limit even with the battery at full power, they come on after 60 seconds all the same.
- **The announcement waits only while the battery covers the peak.** As with an appliance being cut, the *high* and *critical* announcements are held while the battery gives all that the house is over. A battery that is too small, at its maximum with the house still over, holds nothing back: the announcement goes out as without a battery, so someone can still switch something off.

See [Peak protection](peak-protection.md) for the limits.

### The setpoint

- **It moves half way.** A setpoint that follows the sun or the house moves half the way to what is wanted at each write; a step under 300 W is taken whole. The battery's own meter is read less often than the grid meter, and without this a reading that lags would make the battery swing between nothing and full power.
- **Down at once, up at most every 20 seconds.** Less power is written in the next cycle; more power waits until 20 seconds after the last write.
- **Small changes are not written:** while charging under 100 W, while discharging under 50 W, or 3 % of the setpoint when that is more. A discharge keeps the narrow band because what it gives too much goes out to the grid at the export price. Going to 0 W, a peak discharge and a stop because EMS is not controlling are written at once.
- **Between charging and discharging it is at 0 W for 60 seconds**, counted from the last moment it charged (or discharged). A passing cloud therefore makes it change direction at most once a minute. A peak discharge does not wait.
- **While its power cannot be read**, nothing new is written: what it was last told stands.
- **The unchanged setpoint is written again when it may have been lost.** A device that restarted has forgotten it, and not every integration can read it back (the Anker SOLIX one shows what was last written, not what the device holds). So it is written again:
  - at once when the battery can be reached again after its entities were unavailable;
  - every 5 minutes while the battery does not do what it was told (its measured power more than 15 %, or 150 W, off the setpoint);
  - once an hour otherwise.
- **With a setpoint readback sensor the device answers that itself.** The unchanged setpoint is then written again only when the sensor shows that the device holds another one: a minute after the last write at the earliest (the sensor is polled), and every 5 minutes while it keeps differing. Within 20 W, or 3 % of the setpoint, it is the same setpoint. The clock and the "does not follow" rule above no longer apply; while the sensor cannot be read they do.
- A battery that takes less than it was offered for 30 seconds (nearly full) hands the rest on to the appliances after it.

### Which power sensor

What EMS needs to know is how much the battery adds to or takes off the grid reading. A sensor on the battery's DC side reads a few percent off that, because of the conversion losses.

- **While the battery does what it was told** (its measured power within 15 %, or 150 W, of the setpoint, and always in the 20 seconds after a write), EMS counts the setpoint rather than the measurement. A lagging meter and a DC-side meter therefore do not throw the setpoint off.
- **When it clearly does something else** (tapering off near full, another mode), the measurement is counted.

Where the integration offers both, still pick the sensor for the AC side (what the battery takes from or gives to the house): it is what the check on [whether the battery follows](#repairs) compares with.

## The solar forecast

With a solar forecast on the solar source of **Settings → Dashboards → Energy**, EMS works out what the sun is expected to offer the battery up to the end of the solar day: per hour, the part of the forecast that is counted on, less the house's learned load, up to the battery's maximum charge power.

- **Only part of the forecast is counted on:** the share your panels delivered on three days in four, learned from the days before. Until five days are measured it is 70 %. The share is taken of the production before the house's load comes off: with 4 kW forecast, a share of 70 % and a house that draws 1 kW, 1.8 kW is counted.
- **The house's load per weekday and hour is learned** from EMS's own readings. That takes a couple of days. With a [workday sensor](configuration.md) public holidays count as days off.
- **It is information**, on the *Expected sun for the battery* sensor and the card.
- **Today's own sun corrects the rest of today.** What the panels produced in the last three finished hours, divided by the forecast of those hours as it stood when each began, is today's ratio (`today_ratio`). The hours of today still to come are counted at a share halfway between the learned one and that ratio, never above 1 (`share_today`): after a morning at 30 % of its forecast and a learned share of 70 %, the afternoon counts for 50 %. Tomorrow keeps the learned share. There is no ratio until an hour of sun is over, nor when those hours had under 0.5 kWh of forecast; the learned share then stands.
- **What follows from it:** on a day far under its forecast, *Leave room for the sun* leaves less room and "Smart" discharging keeps more, from the next full hour on. At night nothing changes.

### Leave room for the sun

The *Leave room for the sun* select (default **Off**) lets the forecast limit how far the mode charges the battery from the grid:

```
grid charge until = charge limit − expected sun ÷ capacity × 100
```

never under the reserve. With a 7 kWh battery and 3.5 kWh of expected sun, the night charges to 50 %.

- It applies in `off_peak` and `forced`. In the solar modes nothing is charged from the grid above the reserve, so it changes nothing there, and the select is hidden: it comes back when one of those two modes is chosen. One you hid yourself stays hidden.
- A one-off charge ignores it.
- It needs the battery's capacity.

## Entities

On the battery's own device:

| Entity | Type | |
|---|---|---|
| **Status** | Sensor (enum) | What the battery is doing and why. Attributes: `mode`, `power` (the setpoint in force; positive charging), `would_power` and `would_reason` (what EMS would do, while `unmanaged`), `state_of_charge`, `charge_power`, `discharge_power`, `claimed_power` (what the appliances after it must leave), `before_appliances`, `peak_need`, `reserve`, `floor`, `usable_reserve_kwh`, `max_charge_power`, `max_discharge_power`, `charge_once`, `not_followed`, `boost`, `boost_floor`, `offpeak_floor`, `stored_cost` (what a kWh out of the battery costs, from what the energy above the reserve was [bought for](#what-a-stored-kwh-is-worth)) and `price_now` |
| **Helping prevent the peak** | Binary sensor | On while the battery discharges and that keeps the [quarter-hour peak](#the-quarter-hour-peak) down: nothing managed is left to cut and the house alone would end the quarter over the High limit. That is so below the reserve (status *Discharging – quarter-hour peak*) and above it, where it covers the house anyway. Attributes: `covers_peak` (it gives all of what the house is over, so the quarter is held under High; false when it is at its maximum and only lowers the quarter), `peak_need` and `discharge_power` (as on the status sensor) |
| **Mode** | Select | See [Charging](#charging) |
| **Peak reserve** | Number (%) | See [The reserve](#the-reserve) |
| **Charge once** | Select | `off`, `now`, `next_off_peak` |
| **Charge once up to** | Number (%) | Default 100 |
| **Charge once for at most** | Number (h) | Default 8; 0 = no limit |
| **Leave room for the sun** | Select | `off` or `on`. Hidden in a mode that does not charge from the grid |
| **Discharge for the house** | Select | `always`, `smart`, `never` (only in the peak period) or `off` (never). See [Discharging for the house: when](#discharging-for-the-house-when) |
| **Boost: discharge down to** | Number (%) | How far a [boost](#a-boost-the-battery-for-the-car-once) may take the battery; never under the reserve |
| **Expected sun for the battery** | Sensor (kWh) | Attributes: `status` (`ok`, `no_forecast`, `learning`), `full_at` (the hour in which the battery is expected to be full), `room_kwh`, `grid_charge_until`, `active`, `share`, `share_learned`, `today_ratio`, `share_today`, `hours` |

The states of *Status*:

| State | |
|---|---|
| `charging_solar` | Charging on the surplus |
| `charging_grid`, `charging_once` | Charging from the grid: its mode, or a one-off charge |
| `restoring` | Charging from the grid up to the reserve |
| `reserve_wait` | Under the reserve, waiting for the cheap period |
| `discharging` | Covering the house |
| `peak` | Discharging for the quarter-hour peak |
| `peak_wait` | The house is over what the quarter allows, but the battery can still make it up later: it waits. See [The quarter-hour peak](#the-quarter-hour-peak) |
| `at_reserve` | The house draws more than the sun gives, and the reserve is kept |
| `room_for_sun` | Grid charging stopped to leave room for the sun |
| `full`, `idle` | |
| `switch_delay` | At 0 W before changing direction |
| `discharge_not_worth`, `charge_not_worth` | Discharging, or charging, does not pay on the prices of this moment |
| `kept_for_peak` | Off-peak period: what is left is kept for the peak period |
| `house_off` | Discharging for the house is switched off: kept for a quarter-hour peak |
| `boost` | Discharging for a one-off charge that asked for the battery |
| `held` | At 0 W because EMS is not controlling |
| `grid_unknown` | No grid reading this cycle (the meter dropped out): what it was last told stands. See [Lost grid measurement](restarts-and-lost-measurements.md#lost-grid-measurement) |
| `unmanaged`, `unavailable` | |

## Safety

- **EMS sets the battery to 0 W** when *Auto switching* is switched off, when the grid sensors are stale or lost, when Home Assistant shuts down, and when the integration is reloaded or removed.
- **After the mode is set to `unmanaged`** the battery is set to 0 W, given back in its own mode where that is configured, and then left alone: see [Taking over and giving back](#taking-over-and-giving-back).
- **While the battery's sensors are unavailable** nothing is written. After a minute EMS assumes the worst case for the appliances: no charging is counted, and the last discharge is still counted.
- **Nothing is charged from the grid while the house is over the quarter-hour limit.**
- **What EMS cannot prevent:** if Home Assistant crashes or loses the battery, a battery without a watchdog keeps its last setpoint. A charge goes on to its charge limit and can set a peak; a discharge goes on to its floor.

## Repairs

| Issue | |
|---|---|
| *… does not do what EMS asked* | For 3 minutes the battery charged while told to stop, ran the other way, or did next to nothing on a setpoint of 500 W or more. Something else is driving it: its own app, another operating mode. Tapering off near full and stopping near empty are not reported |
| *Commands to … are failing* | Writing the setpoint failed several cycles in a row |

Both clear by themselves.

## Limits to know

- One battery per EMS entry.
- The battery is single-setpoint: EMS does not balance phases.
- An appliance ahead of the battery in priority, with other appliances after it, is the one case where the shares are approximate: the appliances after the battery see its claim as house load, but what they set aside for each other is still worked out on the whole surplus.
- What the battery discharged in a quarter is forgotten on a restart; for the rest of that quarter the appliances get the room it made.
