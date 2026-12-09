# Development

## In short

- **The decision logic is plain Python** in `ems_core/`, with no Home Assistant imports. Its tests need only `pytest`.
- **Replay scenarios** are real (or generated) control cycles kept in `tests/scenarios/`. A code change that makes any of them decide differently fails the tests and says where.
- **To capture a scenario**, switch on *Record control cycles* in the options, wait for the moment you want, and cut it out of `ems_cycles.jsonl` with the scenario tool.
- **Every push is checked on GitHub**: the tests, Home Assistant's hassfest and the HACS validation.

## Running the tests

```
python -m pip install pytest
python -m pytest tests -q
```

`tests/conftest.py` puts the integration folder on the path, so `import ems_core` works without Home Assistant installed.

## Layout

| Part | Where | Tested by |
|---|---|---|
| Decisions: surplus, modes, peak gate, setpoints | `ems_core/` | `tests/test_*.py` and the replay scenarios |
| Reading entities, sending commands, repairs, the card's data | `control.py`, `coordinator.py`, `issues.py`, `card.py` | Not unit-tested; checked on a running instance |
| The dashboard card | `www/ems-card.js` | Not unit-tested |

Keep new decision logic in `ems_core/` so it stays testable.

## Replay scenarios

A scenario is a file of JSON lines, one per 10-second control cycle. Each line holds what the decision core received in that cycle (the budget, the peak ceilings, every appliance's readings, settings and runtime state) and what it decided. `tests/test_replay.py` runs every line through today's code and compares the decisions: which appliances are on, the reason for each, and the setpoints written.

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

A recording holds appliance names, entity-independent ids and power readings. It holds no entity ids, tokens or location.

### When a scenario fails

```
python tests/scenario_tool.py check
```

lists every cycle and appliance whose decision changed. If the change is a bug, fix the code. If it is the behaviour you meant to change, accept it:

```
python tests/scenario_tool.py refresh
```

That rewrites the recorded decisions to what the code decides now. Commit the scenario with the code, so the diff shows exactly which cycles changed and how.

### The seed scenario

`synthetic_base_load_step.jsonl` is generated, not recorded: one quarter with a car charging in `forced` mode and a base-load step from 1 to 3.2 kW between minutes 5 and 8, in a simple closed loop. It exists so the replay machinery is exercised before real scenarios are added. `python tests/scenario_tool.py synth` regenerates it.

## Checks on GitHub

`.github/workflows/validate.yml` runs on every push and pull request:

| Job | What it checks |
|---|---|
| Tests and replay scenarios | `pytest tests` |
| Hassfest | Home Assistant's validator for the manifest, translations and services |
| HACS validation | The repository layout that HACS and the Marketplace expect |
