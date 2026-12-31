# Home battery

## In short

- **What it is for.** A home battery stores the sun for the house, and keeps a reserve for the quarter-hour peak.
- **What you need.** A state-of-charge sensor, a power sensor, and a number entity that sets the battery's power. Any battery with those works; one that only has modes does not. See [Is your battery suitable](#is-your-battery-suitable).
- **A preset fills in the entities** of a battery EMS knows: for now the Anker SOLIX Solarbank Max AC.
- **Below its reserve the battery comes first.** It takes the sun before any appliance, and is charged back up from the grid in the cheap tariff period.
- **Above its reserve it follows its priority and its mode**, like an appliance.
- **It never charges another battery** (a car, for one), unless you ask for it once: a [boost](#a-boost-the-battery-for-the-car-once). That holds for appliances EMS manages: a car on an `unmanaged` charger [counts as the house](#discharging). It discharges for the house and for appliances that are not themselves a battery.
- **It weighs what a stored kWh costs** against your prices: storing and discharging happen when they pay.
- **A new battery starts `unmanaged`.** EMS counts with it but does not drive it, and its status says what EMS would do. Choose another mode when that looks right.
- **One battery** per EMS entry.

## Is your battery suitable

EMS drives the battery itself: every control cycle (10 seconds) it works out the power and writes it. That needs a battery whose integration offers:

| | |
|---|---|
| A state of charge sensor (%) | Required |
| A power sensor (W) | Required. One signed sensor (positive charging), or one for charging and one for discharging. Preferably what the battery takes from and gives to the grid (the AC side): see [Which power sensor](advanced/battery.md#which-power-sensor) |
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
3. **Check the form.** What the battery needs is at the top; *Control*, *Capacity and limits* and *Efficiency and cost* are sections that open with a click. *Control* is open while the power setpoint is still to be picked:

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
| Capacity (kWh) | ❌ | For the reserve in kWh, [leaving room for the sun](#leave-room-for-the-sun), *Smart* discharging, learning the efficiency and keeping what the stored energy was bought for |
| Maximum charge power (W) | ❌ | Lower than the setpoint entity's maximum |
| Maximum discharge power (W) | ❌ | Lower than the setpoint entity's maximum: 800 W on an ordinary socket, for example |
| Discharge floor of the device (%) | ❌ | The state of charge the device itself never goes below (default 5) |
| Round-trip efficiency (%) | ❌ | What comes back out of what goes in (default 85). See [What a stored kWh is worth](advanced/battery.md#what-a-stored-kwh-is-worth) |
| Charge energy counter | ❌ | A counter of what the battery took from the house (kWh), on its AC side. With the next one, the efficiency is learnt instead of taken from the figure above. See [The efficiency, learnt](advanced/battery.md#the-efficiency-learnt) |
| Discharge energy counter | ❌ | A counter of what the battery gave to the house (kWh), on its AC side |
| Cost per cycle (per kWh) | ❌ | The wear per kWh discharged, in the currency of your prices (default 0: left out) |
| Minimum discharge power (W) | ❌ | A shortfall under this is not discharged for (default 100; 0 discharges for any shortfall) |
| Charge limit of the device (%) | ❌ | The state of charge at which it stops charging (default 100). Set it to the charge limit in the battery's own app: with a higher value here, a battery that stops at its own limit is reported as not doing what EMS asked |
| Watts per unit of the setpoint | ❌ | Only for a setpoint that is not in W or kW: 230 for one in amps at 230 V, a hundredth of the rated power for one in percent |
| Setpoint discharges on a positive value | ❌ | For a signed setpoint that works the other way round |
| Power sensor is negative while charging | ❌ | For a single signed power sensor that works the other way round |
| Setpoint readback sensor | ❌ | A sensor that reads the setpoint the device itself holds (W). See [The setpoint](advanced/battery.md#the-setpoint) |
| Readback is positive while discharging | ❌ | For a readback that is positive while discharging and negative while charging |

4. **With a direction or an operating-mode select, a last step asks which of its options means what.** The options are read from the entity. For the operating mode these are the option that obeys the setpoint and, optionally, the option to [give the battery back](advanced/battery.md#taking-over-and-giving-back) in.

When you change the battery later (**Reconfigure**), these choices are in the *Control* section of the form. The extra step only comes back after you pick another direction or operating-mode select.

Then:

1. Leave the mode on **Unmanaged** for a day. The status sensor's `would_power` and `would_reason` attributes, and the [card](dashboard-card.md), show what EMS would do in the mode *Solar only*. Meanwhile the battery runs in its own mode: in a self-consumption mode with its own meter it also discharges into a car that is charging, which EMS cannot stop. Keep this phase short, or put the battery in a mode that does not discharge.
2. Set the **Peak reserve**.
3. Choose a mode.

### Anker SOLIX Solarbank Max AC

Not tested on the device. The preset was written from the source of the official integration (`anker-charging/ha-anker-solix-official`, version 1.5.1) and has to be confirmed on your unit.

- Use that integration, which talks to the battery locally over Modbus, and switch on third-party control in the Anker app.
- **The preset fills in:** the state of charge, the battery charging and discharging power, the battery power setpoint, the battery power direction (*charge* / *discharge*), and the operating mode, with *third-party control* as the mode that obeys the setpoint and *self-consumption* as the mode to give the battery back in. The capacity and the device's two charge limits are read from the device.
- **Maximum power:** the setpoint entity's own maximum is not always what your battery may do. The preset therefore fills in the factory defaults: 3,000 W charging and 800 W discharging. Raise the discharge power to 3,500 W only once the battery is on a dedicated circuit and that is unlocked in the Anker app.
- **The setpoint and the direction only exist in third-party control.** In any other mode those two entities are unavailable in Home Assistant. That is expected: EMS switches the mode first and writes a cycle later.
- Firmware up to 1.0.2.23 stops answering when the internet connection drops.
- **Reading the setpoint back.** The integration's setpoint entity shows what was last written, not what the battery holds. Home Assistant's own `modbus` integration can read it next to the Anker integration (tested on a Solarbank Max AC); pick the sensor as *Setpoint readback sensor*, with *Readback is positive while discharging* switched on (the preset does that):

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

## What it does

How EMS drives the battery, in the terms you set it up with. The rules behind it (what a stored kWh is worth, the learnt efficiency, how the setpoint is written, taking over and giving back) are in [Home battery in depth](advanced/battery.md).

### The reserve

The **Peak reserve** (default 20 %) is what the battery keeps for a quarter-hour peak.

- **Below it the battery comes first**, whatever its priority: it takes the sun before any appliance.
- **It is restored from the grid** in the cheap tariff period, up to the reserve and no further. On a single tariff it is restored at any time. Restoring starts 3 % under the reserve, so charging and discharging do not alternate at the boundary.
- **The Critical reserve** is where it stops waiting for the cheap period. Down at that charge, the battery is charged from the grid in the peak tariff period too, to 5 % above it and no further; the rest of the reserve waits for the cheap period. The default is 0: never in the peak period. The charge stays under the quarter-hour limit like any other, and the appliances make room for it. Set within 3 % of the reserve or above it, it counts as 3 % under it. On a single tariff it does nothing.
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

- **The sun is shared by priority.** Appliances with a lower priority number take the surplus first; the battery takes what they leave, up to its maximum charge power; appliances after it get the rest. A full battery takes nothing.
- **Charging from the grid stays under the quarter-hour limit** and, where a [main fuse](peak-protection.md#the-connections-own-limit) is set, under what the connection may carry. It takes the room the appliances ahead of the battery leave.
- **[Charge once](modes.md#charge-once)** works for the battery too: one charge from the grid, now or in the next cheap period.

In `full_solar` in winter there is little surplus, and the battery is then only the peak reserve.

### Discharging

Above the reserve the battery covers what the house draws beyond the sun, in the peak and the off-peak period alike.

- **Never more than the house draws.** Counted are the house itself and the managed appliances that are not a battery. An appliance with a car battery sensor is a battery; so is one with *This appliance is a battery* switched on.
- **So it never charges another battery.** A car on grid power draws from the grid, whatever the battery does. The one exception is a [boost](#a-boost-the-battery-for-the-car-once).
- **A car on an `unmanaged` charger does get the battery's power.** What an unmanaged appliance draws counts as house load, and so does a car on a socket EMS does not know. When the battery discharges for the house, it discharges for that car too, down to the reserve. To prevent it, give the charger another mode, or set [Discharge for the house](#discharging-for-the-house-when) to *Never* while the car charges.
- **Not for a small shortfall.** Under the *minimum discharge power* (100 W), averaged over a minute, the battery stays off; once discharging it goes on down to half of that. At a few tens of watts a battery mostly feeds its own losses.
- **Only when it pays**: see [What a stored kWh is worth](advanced/battery.md#what-a-stored-kwh-is-worth).
- **When you let it**: see [Discharging for the house: when](#discharging-for-the-house-when).
- **Not while its mode is charging it from the grid** (`off_peak` in the cheap period, `forced`, a one-off charge): what it gave the house it would buy back a moment later.
- **Down to the reserve.** Having reached it, the battery discharges again once it is 2 % above.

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

### A boost: the battery for the car, once

*Charge once* on a charger has a third choice with a battery: **Now, with the battery** (`now_battery`). It is a one-off charge like *Now*, and for as long as it runs the battery may discharge for that charger.

- **The battery covers the charger's draw with the house's**, up to its maximum discharge power.
- **The charger sees what the battery gives**, so it charges faster than the quarter-hour limit alone allows: with 3.5 kW from the battery under a limit of 3.6 kW, up to about 7 kW. The limit on the meter itself still holds.
- **It is not weighed** against what a stored kWh costs, and ignores what is kept for the peak period: you asked for it.
- **It stops at *Boost: discharge down to*** (a number on the battery; default the peak reserve). It never goes under the reserve, whatever is set. The charge then goes on from the grid: the select reads *Now*.
- **It ends with the charge:** the car is full or unplugged, another car is plugged in, the time limit passes (*Charge once for at most*), or you choose another mode. See [Charge once](modes.md#charge-once).
- **Not with an `unmanaged` battery:** the charge then runs as *Now*.
- While a boost runs, every appliance sees what the battery gives, not only the one that asked.
- The status reads *Discharging – boost for a one-off charge*.

### The quarter-hour peak

The battery does not change how the appliances are treated: they are planned, throttled and shed exactly as without one.

- **The appliances do not see the battery discharge.** What it gives is added back to the grid reading and to the quarter so far before the appliances are judged. A car charger gets no extra room because the battery is covering the house.
- **Above the reserve** the battery covers the house anyway, so the meter ends the quarter lower than the appliances are planned for. That is extra margin.
- **Below the reserve it steps in only when nothing is left to cut:** no managed appliance is drawing, and the house alone would end the quarter over the High limit. It then gives what is too much, down to the device's discharge floor, and never more than the house draws.
- **The warnings stay on the real meter.** While the battery covers what the house is over, *High* and *Critical* stay off, as they do while an appliance can still be cut.

When it waits, when it answers and what that does to the warnings is in [The quarter-hour peak](advanced/battery.md#the-quarter-hour-peak); the limits are in [Peak protection](peak-protection.md).

## The solar forecast

With a solar forecast on the solar source of **Settings → Dashboards → Energy**, EMS works out what the sun is expected to offer the battery up to the end of the solar day: per hour, the part of the forecast that is counted on, less the house's learned load, up to the battery's maximum charge power.

- **By itself it is information**, on the *Expected sun for the battery* sensor and the card. It steers the battery only through [Leave room for the sun](#leave-room-for-the-sun) and the *Smart* choice of [Discharge for the house](#discharging-for-the-house-when).
- How much of the forecast is counted on, and how today's own sun corrects it, is in [The solar forecast](advanced/battery.md#the-solar-forecast).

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
| **Status** | Sensor (enum) | What the battery is doing and why. Attributes: `mode`, `power` (the setpoint in force; positive charging), `would_power` and `would_reason` (what EMS would do, while `unmanaged`), `state_of_charge`, `charge_power`, `discharge_power`, `claimed_power` (what the appliances after it must leave), `before_appliances`, `peak_need`, `reserve`, `critical_reserve` (in force; 0 = off), `floor`, `usable_reserve_kwh`, `max_charge_power`, `max_discharge_power`, `charge_once`, `not_followed`, `boost`, `boost_floor`, `offpeak_floor`, `stored_cost` (what a kWh out of the battery costs, from what the energy above the reserve was [bought for](advanced/battery.md#what-a-stored-kwh-is-worth)), `price_now` (what importing costs now), and the [efficiency](advanced/battery.md#the-efficiency-learnt): `efficiency`, `efficiency_learned`, `efficiency_charged_kwh`, `efficiency_needed_kwh` and `standby_kwh` |
| **Helping prevent the peak** | Binary sensor | On while the battery discharges and that keeps the [quarter-hour peak](#the-quarter-hour-peak) down: nothing managed is left to cut and the house alone would end the quarter over the High limit. That is so below the reserve (status *Discharging – quarter-hour peak*) and above it, where it covers the house anyway. Attributes: `covers_peak` (it gives all of what the house is over, so the quarter is held under High; false when it is at its maximum and only lowers the quarter), `peak_need` and `discharge_power` (as on the status sensor) |
| **Mode** | Select | See [Charging](#charging) |
| **Peak reserve** | Number (%) | See [The reserve](#the-reserve) |
| **Critical reserve** | Number (%) | Default 0: off. Down at it, the battery is charged from the grid in the peak tariff period too. See [The reserve](#the-reserve) |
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
| `restoring_critical` | Peak tariff period: charging from the grid off the critical reserve |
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
| `grid_unknown` | No grid reading this cycle (the meter dropped out): what it was last told stands. See [Lost grid measurement](advanced/restarts-and-lost-measurements.md#lost-grid-measurement) |
| `unmanaged`, `unavailable` | |

## Safety

- **EMS sets the battery to 0 W** when *Auto switching* is switched off, when the grid sensors are stale or lost, when Home Assistant shuts down, and when the integration is reloaded or removed.
- **After the mode is set to `unmanaged`** the battery is set to 0 W, given back in its own mode where that is configured, and then left alone: see [Taking over and giving back](advanced/battery.md#taking-over-and-giving-back).
- **While the battery's sensors are unavailable** nothing is written. After a minute EMS assumes the worst case for the appliances: no charging is counted, and the last discharge is still counted.
- **No charge starts while the meter is over what the quarter-hour limit still allows.** One that already runs stops once no managed appliance is left to cut.
- **What EMS cannot prevent:** if Home Assistant crashes or loses the battery, a battery without a watchdog keeps its last setpoint. A charge goes on to its charge limit and can set a peak; a discharge goes on to its floor.

## Repairs

| Issue | |
|---|---|
| *… does not do what EMS asked* | For 3 minutes the battery charged while told to stop, ran the other way, or did next to nothing on a setpoint of 500 W or more. Something else is driving it: its own app, another operating mode. Tapering off near full and stopping near empty are not reported |
| *Commands to … are failing* | Writing the setpoint failed three cycles in a row |
| *Source entity unavailable: …* | A sensor of the battery, or its operating mode select (without one: its power setpoint), has been missing or unavailable for more than 3 minutes |

They clear by themselves.

## Limits to know

- One battery per EMS entry.
- The battery is single-setpoint: EMS does not balance phases.
- An appliance ahead of the battery in priority, with other appliances after it, is the one case where the shares are approximate: the appliances after the battery see its claim as house load, but what they set aside for each other is still worked out on the whole surplus.
- What the battery discharged in a quarter is forgotten on a restart; for the rest of that quarter the appliances get the room it made.
