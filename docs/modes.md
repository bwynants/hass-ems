# Runtime modes

## In short

- **Every appliance has a mode**, chosen with its `Mode` select entity or the mode buttons on the [dashboard card](dashboard-card.md). The choice survives restarts.
- **`partial_solar`** (the default) runs once the averaged surplus passes a threshold you set, and may top up from the grid.
- **`full_solar`** never imports: it runs only while the surplus covers the appliance's minimum.
- **`forced`**, shown as *Always on*, runs whenever it can reach its minimum, using solar on top of grid power. It does not wait for sun or a cheap tariff; peak protection still applies.
- **`off_peak`** runs freely in the cheap tariff period and only on a worthwhile surplus otherwise.
- **`unmanaged`** means EMS leaves the appliance alone and counts its draw as house load.
- **Charge once** runs an appliance on grid power one time, now or at the next off-peak period, and then returns to its mode by itself: see [Charge once](#charge-once).
- **Whatever the mode, the quarter-hour peak limit applies**: see [Peak protection](peak-protection.md).

## The modes

Each appliance gets a **Select** entity to change its mode from the HA UI. Modes are saved persistently.

| Mode | Behaviour |
|---|---|
| `partial_solar` | Runs when averaged excess solar ≥ `partial_min_excess_amps` A, or when the excess of the moment covers `min_amps` by itself *(default)*. **Start/stop are asymmetric** with the same 0.5 A deadband as the `min_amps` gate (`ON_OFF_HYSTERESIS_AMPS`): to *start*, the averaged excess must clear the threshold by that margin; once *on* it holds down to the threshold itself, so an average hovering at the threshold can't flip it each time the time hysteresis expires |
| `full_solar` | Solar-only — never imports from the grid, no partial-coverage or off-peak fallback. **Start/stop are asymmetric:** to *start*, both the current *and* the averaged solar excess must cover the appliance (`remaining ≥ min_amps` **and** `avg_excess ≥ min_amps`), so a momentary spike won't commit it to a run it can't sustain; to *stay on*, only the averaged excess must still cover it (`avg_excess ≥ min_amps`), so a short solar dip won't drop a long-running appliance the next cycle |
| `forced` | Runs whenever it can reach `min_amps`. Solar surplus and grid peak-headroom are **additive**: solar is used *on top of* grid power, scaling the setpoint up to `max_amps` (the grid-imported part stays bounded by the High/peak limit). An adjustable charger steers the quarter to the aim limit (`High limit − 0.1 kW`), which keeps it steadily below the demand cap. Without the quarter-hour sensors there is no such room to scale into: it runs at `min_amps`, more only on solar surplus |
| `off_peak` | Runs freely during the **cheapest** tariff period. That is normally the off-peak window; but with dynamic tariffs, when the peak price drops **below** the off-peak price the peak window becomes the cheap one and it runs freely there too. Otherwise (peak hours, peak dearer) it runs when the excess of the moment covers `min_amps`, or when the averaged excess passes a breakeven calculated from the import and export prices. While exporting earns more than the off-peak price it does not run on the sun at all: see [When exporting pays more](#when-exporting-pays-more). During off-peak hours **at sundown** (solar ≤ `SUNDOWN_SOLAR_W`) it scales up on cheap grid like `forced` — additive budget up to the peak limit — instead of running at `min_amps`. (Eligibility only — the quarter-hour demand cap still applies.) |
| `unmanaged` | EMS ignores the appliance entirely: it neither switches it on/off nor adjusts its amps, and its draw is treated as base load. A [home battery](battery.md#discharging) that discharges for the house therefore also discharges for it, a car included. This is how an appliance is taken out of EMS's hands |

## Off-peak by day

In the cheap hours an `off_peak` appliance always runs. How fast depends on the sun and on one setting of the appliance, *Off-peak by day: full rate up to the peak limit* (`off_peak_full_by_day`):

| | After sundown (solar at most 100 W) | With sun, as in the weekend |
|---|---|---|
| **Off** (default) | Up to the peak limit | At `min_amps`, more only on solar surplus |
| **On** | Up to the peak limit | Up to the peak limit, the solar surplus on top |

- **It needs the quarter-hour sensors.** Without them there is no limit to scale up to, and the setting does nothing.
- **It changes the cheap hours only.** In the dear hours the condition in the table above applies.

## When exporting pays more

In the dear hours an `off_peak` appliance runs on the sun because that costs only the export compensation you miss. When that compensation (`gain_peak`) is **higher than the off-peak import price** (`cost_offpeak`), waiting is cheaper: the sun is sold now and the energy bought back in the cheap hours. EMS then does not start the appliance in the dear hours, however much sun there is, and the status reads *Off – peak tariff, surplus below breakeven*. One that is running stops after its usual delay.

- With compensation of 0.30 and an off-peak price of 0.20 €/kWh, waiting saves 0.10 €/kWh.
- When the peak price is the lower of the two import prices, the appliance runs freely as described above.
- To charge on the sun by day whatever the prices are, choose `partial_solar` or `full_solar`.

## A single tariff

A contract with one price around the clock has no cheap period, so there is nothing for `off_peak` to wait for. EMS takes the contract to be single-tariff when no `peak_tariff_sensor` is configured.

- `off_peak` is not offered in the `Mode` select or on the card.
- An appliance that still has `off_peak` stored is run as `partial_solar`, so it never charges from the grid on its own. A repairs issue asks you to choose another mode; the stored mode comes back when a tariff sensor is configured.
- The off-peak import and export prices are not used.
- Peak protection is the same as with two tariffs.

To charge when the sun covers enough of it, use `partial_solar`. Its threshold (`partial_min_excess_amps`) sets how much grid power you accept with the sun: a 9 A appliance with a threshold of 4 A starts when the sun covers 4 A and takes the other 5 A from the grid. Each kWh then costs (5 × import price + 4 × export compensation) / 9. A higher threshold makes the mix cheaper and the appliance run less often.

## Rules that apply in every mode

- **Priority.** Appliances are served in priority order (lower number first). Each first gets its **minimum**, in priority order; what is left goes to the first in priority, then the next.
  - A charger first in priority leaves a running second one its minimum plus 0.5 A, and takes the rest. It also makes room for a second one that is off, once the averaged surplus covers both minimums; that one starts when the room is really there.
  - When the surplus no longer covers the minimums, the **last in priority stops**. Its run condition is judged on the averaged surplus less the minimums of the appliances ahead of it, so a second `full_solar` charger never runs at its minimum on imported power, and a second `partial_solar` one needs its threshold from its own share.
  - On grid power under the peak limit the same holds, with the room under the limit in place of the surplus; see [peak protection](peak-protection.md).
- **Switch delay.** After a change, an appliance holds its on/off state for its `hysteresis_on_off_seconds` (default 120) before it may change again. Peak protection does not wait for it when it has to switch an appliance off.
- **Start margin.** On the sun, an appliance that is off starts only once 0.5 A more than it needs (`min_amps`, or the threshold of `partial_solar`) is there; once on it stays on down to that figure itself.
- **Averaging.** The surplus a mode judges on is averaged over the appliance's `averaging_window_seconds` (default 180), so a passing cloud or a kettle does not flip it.
- **Setpoint steps.** The ampere setpoint is quantised to the setpoint entity's own step and held for `fixed_amps_hysteresis_seconds` (default 120) between changes. On grid power it steps up faster, every 30 seconds. In every mode, peak protection cuts it sooner when the import is over the limit.
- **Connection.** An appliance whose `connected_sensor` is off is skipped.

## Electric cars: force charge below a level

Give an appliance the car's state-of-charge sensor (`ev_soc_sensor`) and it gets a *Force charge below* number entity (default 0, which is off). While the car is plugged in and below that level, the appliance is driven as `forced`, whatever mode is selected, and goes back to its own mode at the level. The peak limit still applies. While the car stays plugged in, a state of charge that drops out keeps its last known value; without any reading it never forces, and `unmanaged` is never overridden.

## Charge once

EMS never leaves *Always on* (`forced`) by itself, so a charger switched to it for one urgent charge stays there. *Charge once* is for that one charge. Every appliance has a **Charge once** select, with buttons on the [dashboard card](dashboard-card.md):

| Choice | What happens |
|---|---|
| `off` | Nothing: the appliance runs in its mode |
| `now` | It is driven as *Always on* at once |
| `now_battery` | The same, and the [home battery](battery.md#a-boost-the-battery-for-the-car-once) may discharge for it while it lasts: a boost. Offered only with a home battery |
| `next_off_peak` | It runs in its own mode until the tariff sensor goes off-peak, and is then driven as *Always on*. If it is already off-peak it starts at once. Offered only when a peak tariff sensor is configured |

The mode itself is never changed. While the charge runs the status reads *On – charging once*; when it ends the select goes back to `off` and the appliance is in its own mode again.

Two settings go with it:

| Setting | |
|---|---|
| **Charge once up to** (number, %) | *EV chargers and the home battery only.* The state of charge at which the charge is done (default 100) |
| **Charge once for at most** (number, hours) | The longest a charge lasts, counted from when it starts charging (default 8; 0 = no limit) |

**The charge ends when:**

- the car reaches *Charge once up to*;
- the car is unplugged while it is charging;
- the appliance has drawn power during the charge and then draws nothing for 5 minutes while EMS has it switched on: a car that stops at its own charge limit. This needs a `power_sensor`;
- another car is plugged in (with an `ev_car_sensor`);
- the time limit passes;
- the off-peak period ends, for `next_off_peak` only, also when the car is not full;
- you choose another mode by hand, or set the select to `off`.

**It waits when:**

- no car is plugged in yet: a charge asked for in the afternoon starts when the car is there, and for `next_off_peak` when it is also off-peak;
- the tariff sensor has been unavailable for more than 15 minutes, for `next_off_peak` only: the charge pauses and the appliance runs in its own mode. It goes on when the sensor reads off-peak again and ends when it reads peak.

**What to know:**

- **Peak protection keeps applying.** The charge is throttled, held off or shed for the quarter-hour limit like any `forced` appliance.
- **An unknown reading ends nothing.** A state of charge or a connected sensor that drops out does not end the charge; the time limit is the backstop.
- **It survives a restart.** The request, and when the charge started, are kept. The five minutes of drawing nothing count again from zero.
- **Not for `unmanaged`.** EMS would switch such an appliance on and not off again, so the select stays `off`.
- **"Off-peak" is the tariff sensor.** The rule that treats the peak window as the cheap one when its price is lower (dynamic tariffs) does not start a `next_off_peak` charge.
- **For automations**: `select.select_option` on `select.<name>_charge_once`. Its `phase` attribute reads `idle`, `waiting`, `active` or `paused`.

## Electric cars: several cars at one charger

When two cars share a charger, the state-of-charge sensor is usually a template sensor that follows whichever car is plugged in. Give the appliance a second one, the `ev_car_sensor`, whose state is the name of that car:

```yaml
template:
  - sensor:
      - name: Connected car
        state: >
          {% if is_state('binary_sensor.car_one_connected_at_home', 'on') %}Car one
          {% elif is_state('binary_sensor.car_two_connected_at_home', 'on') %}Car two
          {% else %}{{ none }}{% endif %}
```

- **The name is shown** in the status sensor's `car` attribute, on the dashboard card and in the decision log.
- **Another name is another car.** What EMS learnt about the previous car is dropped: the state of charge it was holding over a sensor dropout, how far the car charged under its setpoint, and the *not consuming* timer. This also covers the cable moving from one car to the other so quickly that the charger never reports "not connected".
- **A dropout is not a swap.** While something stays plugged in and the sensor reads `unknown`, the last known car is kept.
- **Nothing is decided on the name.** Use the same conditions in both template sensors, so they change together.

## A home battery

A [home battery](battery.md) has the same modes, with its own meaning for each: it is not switched on and off but charged and discharged. Above its reserve it stands in the priority order with the appliances; below it comes first.

## Why is it on or off?

Each appliance has a `Status` sensor that says, in plain words, why it is on or off right now: see [Entities](entities.md#per-appliance) and [Diagnostics and repairs](diagnostics-and-repairs.md).
