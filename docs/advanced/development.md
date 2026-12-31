# Development

## In short

- **The decision logic is plain Python** in `ems_core/`, with no Home Assistant imports. Its tests need only `pytest`.
- **There is one loop.** `coordinator.py` runs a cycle every 10 seconds and steps `demand_coordinator.py` in it: `measure` before it decides, `async_judge` after. The demand side has no timer of its own. See [One cycle, three steps](restarts-and-lost-measurements.md#one-cycle-three-steps).
- **Replay scenarios** are real (or generated) control cycles kept in `tests/scenarios/`. A code change that makes any of them decide differently fails the tests and says where.
- **To capture a scenario**, switch on *Record control cycles* in the options, wait for the moment you want, and cut it out of `ems_cycles.jsonl` with the scenario tool.
- **The part that talks to Home Assistant** (start-up, shutdown, lost sensors, reload) is tested in `tests/ha/`, inside a real Home Assistant core. Those tests need `pytest-homeassistant-custom-component`.
- **Every push is checked on GitHub**: both sets of tests, Home Assistant's hassfest and the HACS validation.

## Running the tests

```
python -m pip install pytest
python -m pytest tests -q
```

`tests/conftest.py` puts the integration folder on the path, so `import ems_core` works without Home Assistant installed.

The tests in `tests/ha/` set the integration up in Home Assistant. They need a Python version that the current Home Assistant supports (3.14 at the time of writing) and one more package:

```
python -m pip install -r tests/ha/requirements.txt
python -m pytest tests -q
```

Without that package `tests/ha/` is skipped and the command above still runs the core tests.

### In a container

Without Python 3.14 on the machine, run `tests/ha/` in a container. `tests/ha/Containerfile` builds an image with Python 3.14 and `tests/ha/requirements.txt`. On a Mac with [Apple's `container`](https://github.com/apple/container), from the repository root:

```
container system start          # once after a restart
container build -t ems-ha-test -f tests/ha/Containerfile tests/ha
container run --rm -v "$PWD":/src -w /src -e PYTHONDONTWRITEBYTECODE=1 \
    ems-ha-test python -m pytest tests/ha -q -p no:cacheprovider
```

- **Build once**, and again when `requirements.txt` changes or to get a newer Home Assistant: the image keeps the version it was built with.
- **The repository is mounted, not copied**, so the run tests the files as they are now. `PYTHONDONTWRITEBYTECODE` and `-p no:cacheprovider` keep it from writing into the checkout.
- **The core tests** still run on the machine itself with `python3 -m pytest tests -q`.
- Docker or Podman take the same file: `docker build -t ems-ha-test -f tests/ha/Containerfile tests/ha`, then `docker run` with the same arguments.

What they cover, most with one on/off appliance on a switch and sensors set by the test:

| File | What it checks |
|---|---|
| `test_startup.py` | The warm-up commands nothing until the sources, the demand ones included, report and gives up after the grace; a running appliance is taken over without a command; `unmanaged` is never commanded |
| `test_shutdown.py` | Nothing is decided or commanded after `homeassistant_stop`, also in the last stage where `hass.is_stopping` is False again; a tariff change during shutdown is ignored |
| `test_tariff_and_grid.py` | A tariff blip or an unavailable tariff sensor does not stop a night charge, a real change does; a lost grid reading starts nothing |
| `test_single_tariff.py` | Without a tariff sensor `off_peak` is not offered; an appliance that still has it stored runs as `partial_solar` and is reported until another mode is chosen |
| `test_reload.py` | A reload keeps the runtime state and sends no command; auto switching off commands nothing; a mode change is applied without a reload |
| `test_car.py` | The connected-car sensor: the name is published, a dropout keeps the car, another name drops the held state of charge |
| `test_charge_once.py` | *Charge once*: now and at the next off-peak period, how it ends, that it survives a reload, and that an `unmanaged` appliance is left alone |
| `test_demand_room.py` | The room under the month peak, with what is drawn now and how much is too much |
| `test_demand_alert.py` | The High / Critical announcement carries the power figures, and is not held once the shed has nothing left to do; a shed is not judged before the meter has seen it, and a plug whose sensor never drops does not hold High back |
| `test_battery.py` | The home battery: the budget the appliances are left, a car is never fed, the reserve, a peak answered only once nothing is left to cut, the write order with a direction select, the stop on unload, the set-up flow, a stored kWh that costs too much, the off-peak choice, a boost, taking over a battery whose setpoint only exists in its control mode, giving it back, the Anker preset, the peak announcement held only while the battery covers the peak, the *Helping prevent the peak* binary sensor |
| `test_sun.py` | The battery's sun plan follows how today's sun has gone so far, never above the forecast |
| `test_grid_options.py` | The connection's own limit (a start refused, a switch-off, a battery charge from the grid, set and cleared in the form), `off_peak` at full rate by day, and an appliance that draws nothing at a peak |
| `test_forms.py` | The set-up forms: every field in one section and with its text in each language, what is stored stays flat, a cleared field is dropped, an error keeps what was filled in |
| `test_card.py` | The data behind the dashboard cards: the meter's own sensors in the layout, and today's forecast per hour |
| `test_climate.py` | An appliance on a `climate` entity, whose state is its mode: switched on once and off again |
| `test_diagnostics.py` | The diagnostics download lists every configured entity, the battery's included, and is plain JSON |
| `test_grid_stale.py` | A meter that is quiet on a flat load is not stale while the quarter average moves; with everything silent it is |
| `test_one_loop.py` | The quarter is measured, decided on and judged in one cycle: the controller decides on that cycle's reading, a refresh between two cycles judges nothing, a control cycle that fails still judges, and so does one with auto-switching off |
| `test_timing.py` | The peak scenarios with the meter late (`timing.py`: the clock moves a second at a time and the sensors show what was true 0, 10 or 20 s ago). Judged on rules that hold whatever the timing: no High or Critical in a quarter that ends under High, a quarter the house loses is announced, a home battery that can hold the quarter does, raises no flag while it does, and its discharge does not swing, and the ceilings the controller judges on were true a moment ago |

`tests/ha/conftest.py` has the helpers: `make_entry`, `set_sources`, `run_cycles` (moves the clock one cycle at a time) and `calls` (the switch commands EMS sent). The frontend is not installed in the test run; the card registration is patched out.

## Layout

| Part | Where | Tested by |
|---|---|---|
| Decisions: surplus, modes, peak gate, setpoints | `ems_core/` | `tests/test_*.py` and the replay scenarios |
| The home battery's decisions | `ems_core/battery.py` | `tests/test_battery.py` |
| Reading entities, sending commands, start-up and shutdown | `control.py`, `battery_control.py`, `coordinator.py` | `tests/ha/` |
| Battery presets: which entity of a known integration is what | `battery_presets.py` | `tests/ha/test_battery.py` |
| The quarter-hour demand: reading the meter, High and Critical, the announcements | `ems_core/demand.py`, `ems_core/demand_alerts.py`, `demand_coordinator.py` | `tests/test_demand.py`, `tests/test_demand_alerts.py`, `tests/ha/` |
| The solar forecast and the battery's sun plan | `ems_core/forecast.py`, `ems_core/profile.py`, `ems_core/solar_accuracy.py`, `sun.py` | `tests/test_forecast.py`, `tests/test_solar_accuracy.py`, `tests/ha/test_sun.py` |
| Repairs, the cards' data, the config flow | `issues.py`, `card.py`, `config_flow.py` | `tests/test_issues.py`, `tests/ha/` |
| The dashboard cards | `www/ems-card.js`, `www/ems-flow-card.js`, `www/ems-more-cards.js` | Not unit-tested, but for the reasons the decisions card shows as on: `tests/test_card_reasons.py` |
| The scenario viewer (a development tool) | `tools/scenario_viewer/` | `tests/test_scenario_viewer.py` |
| The forecast backtest (a development tool) | `tools/forecast_backtest.py` | `tests/test_solar_accuracy.py` |

Keep new decision logic in `ems_core/` so it stays testable.

`optimize()` in `ems_core/optimizer.py` is the centre of it. One call is a `_Cycle`: the appliances are taken in priority order and each step is a method (`_budgets`, `_locked_out`, `_peak_gate`, `_target`, `_command`, `_account`). The quarter-hour limits live in `_Ceilings`; what the appliances set aside for each other is worked out up front in `_grid_reserves` and `_solar_reserves`. The module's docstring has the same map.

## Replay scenarios

A scenario is a file of JSON lines, one per 10-second control cycle. Each line holds what the decision core received in that cycle (the budget, the peak ceilings, every appliance's readings, settings and runtime state) and what it decided. `tests/test_replay.py` runs every line through today's code and compares the decisions: which appliances are on, the reason for each, and the setpoints written.

**With a home battery** a line also holds the battery's own call: its readings and settings, its runtime state, what it was told (surplus, peak need, prices) and what it decided. The replay checks that decision too: its reason, its power, whether it is written and what it claims. Two grid figures are then kept apart: `energy.grid_w` is the grid as the appliances were shown it, with the battery taken out, and `battery.meter_w` is what the meter really read.

Each line carries the state it started from, so any run of lines can be cut out of a recording, and a difference is reported at the first cycle it shows in.

**What a scenario cannot tell you** is how the house would have answered a different decision. The readings in the next line are the ones that really happened. A failing scenario says "the code now decides differently here", not "the quarter would have ended higher".

### Capturing one

1. In the integration's options, switch on **Record control cycles**. EMS then writes `ems_cycles.jsonl` in the Home Assistant config directory (rotating, about 40 MB at most, a few days for a typical installation).
2. After the moment you want to keep, copy the file to your machine and cut the window out. Times are UTC:

   ```
   python tests/scenario_tool.py cut ems_cycles.jsonl 2026-12-09T13:30 2026-12-09T13:45 base_load_step_at_14a
   ```

3. Commit the new file in `tests/scenarios/`. Give it a name that says what happened.
4. Switch the recording off again.

A recording holds appliance names, entity-independent ids, power readings and, where configured, the car's name and state of charge. It holds no entity ids, tokens or location.

### When a scenario fails

```
python tests/scenario_tool.py check
```

lists every cycle and appliance (and the battery) whose decision changed. If the change is a bug, fix the code. If it is the behaviour you meant to change, accept it:

```
python tests/scenario_tool.py refresh
```

That rewrites the recorded decisions to what the code decides now. Commit the scenario with the code, so the diff shows exactly which cycles changed and how.

### The seed scenario

Two scenarios are generated, not recorded, each one quarter in a simple closed loop:

- `synthetic_base_load_step.jsonl`: a car charging in `forced` mode and a base-load step from 1 to 3.2 kW between minutes 5 and 8.
- `synthetic_two_chargers.jsonl`: two cars in `forced` mode, the second plugging in at minute 3, and a 2 kW kettle between minutes 8 and 9.

`python tests/scenario_tool.py synth` regenerates both.

### Viewing one, with or without a battery

`tools/scenario_viewer` is a local web page that replays a scenario on a graph. It needs only Python and runs the integration's own `ems_core`, so an edit to the decision logic shows on the next reload:

```
python3 tools/scenario_viewer/server.py      # then open http://localhost:8765
```

- **What it shows:** per quarter and per cycle, the grid, solar, car and battery power; the meter's running quarter average (import only) against the High limit; High and Critical and their announcements as EMS works them out; the car's current and setpoint; the battery's charge and energy left; and every decision reason. Hover for the figures of one cycle; *Every cycle as a table* lists them all.
- **A recorded battery is shown as it was:** the grid as the meter read it, the battery's power, charge and reasons, and the measured quarter next to the one without a battery.
- **A battery can be put in.** Its power, capacity, starting charge, mode, priority, reserve, floor and when it discharges for the house are set on the page, and it is run cycle by cycle as the coordinator runs it. The quarter table puts the result next to the recording.
- **The appliances are not decided again:** they draw what they drew in the recording. That holds for a peak discharge, which only comes once they are cut. A battery that charges ahead of an appliance would in reality have left it less; the page then says how much.
- **Nobody switches off after Critical** holds the house and the appliances at their draw just before the first Critical cycle: what would have happened had nobody acted.
- **The meter's quarter offset** comes from the recording, from the same site's newer recordings for an older one, or from a fit; it can be set by hand.
- English and Dutch; the choice is kept in the link.

`tests/test_scenario_viewer.py` replays every scenario with it and checks two recorded evenings against what EMS did.

## The solar forecast, hour by hour

EMS keeps, per clock hour of the last 45 days, the solar forecast as it stood when the hour began and what the panels produced in it. The hours are in the diagnostics download (`forecast_hourly`) and in `.storage/energy_management_system_sun_<entry id>`.

```
python3 tools/forecast_backtest.py <diagnostics download or .storage file>
```

replays every recorded day: at each hour it predicts the rest of the day from the ratio of the last hours, for several window lengths and weights, and prints how far each was off. Weight 0 is the forecast as it usually turns out; weight 1 is "the rest of today goes like the last hours did". The window and weight that do best are what `RATIO_HOURS` and `TODAY_WEIGHT` in `ems_core/solar_accuracy.py` should be; they are 3 hours and one half until enough days are recorded to say.

## Checks on GitHub

`.github/workflows/validate.yml` runs on every push and pull request:

| Job | What it checks |
|---|---|
| Tests and replay scenarios | `pytest tests` with pytest alone: the core |
| Tests inside Home Assistant | `pytest tests/ha` with Home Assistant installed |
| Hassfest | Home Assistant's validator for the manifest, translations and services |
| HACS validation | The repository layout that HACS and the Marketplace expect |
