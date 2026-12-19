"""Cut, refresh and generate replay scenarios.

    python tests/scenario_tool.py cut  RECORDING.jsonl FROM TO NAME
    python tests/scenario_tool.py refresh [NAME ...]
    python tests/scenario_tool.py check   [NAME ...]
    python tests/scenario_tool.py synth

cut      copies the lines of a recording (``ems_cycles.jsonl`` from the Home
         Assistant config directory) whose time lies in [FROM, TO] into
         tests/scenarios/NAME.jsonl. FROM/TO are ISO times in the recording's
         own zone (UTC), e.g. 2026-12-09T13:30 2026-12-09T13:45.
refresh  replays scenarios and overwrites the recorded decisions (the
         appliances' and, where recorded, the home battery's) with what
         the code decides now. Run it when a change in behaviour is intended;
         the diff of the scenario file then shows exactly what changed.
check    replays scenarios and prints the differences (what the test does).
synth    regenerates the synthetic seed scenario.
"""
from __future__ import annotations

import json
import pathlib
import sys
from datetime import datetime, timedelta, timezone

_HERE = pathlib.Path(__file__).resolve().parent
_INTEGRATION = _HERE.parent / "custom_components" / "energy_management_system"
if str(_INTEGRATION) not in sys.path:
    sys.path.append(str(_INTEGRATION))

from ems_core import replay  # noqa: E402
from ems_core.const import (  # noqa: E402
    DEMAND_QUARTER_SECONDS, MODE_FORCED, CONTROLLER_UPDATE_INTERVAL,
)
from ems_core.models import ApplianceInput, EnergyInput  # noqa: E402
from ems_core.optimizer import optimize, record_excess  # noqa: E402

SCENARIOS = _HERE / "scenarios"


def read(path) -> list[dict]:
    with open(path, encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def write(path, records) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, separators=(",", ":")) + "\n")


def scenario_paths(names=None) -> list[pathlib.Path]:
    if names:
        return [SCENARIOS / (n if n.endswith(".jsonl") else n + ".jsonl") for n in names]
    return sorted(SCENARIOS.glob("*.jsonl"))


def check(path) -> list[str]:
    """Differences between a scenario's recorded decisions and today's."""
    problems = []
    for number, record in enumerate(read(path), start=1):
        lines = replay.diff(record["result"], replay.replay(record),
                            replay.record_names(record))
        if "battery" in record:
            lines += replay.diff_battery(record["battery"].get("result"),
                                         replay.replay_battery(record))
        for line in lines:
            problems.append(f"{path.name} line {number} ({record['now']}): {line}")
    return problems


def _parse(text: str) -> datetime:
    value = datetime.fromisoformat(text)
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def cut(recording, start, end, name) -> int:
    lo, hi = _parse(start), _parse(end)
    kept = []
    for record in read(recording):
        now = datetime.fromisoformat(record["now"])
        now = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
        if lo <= now <= hi:
            kept.append(record)
    if not kept:
        print("no lines in that window")
        return 1
    target = scenario_paths([name])[0]
    write(target, kept)
    print(f"wrote {len(kept)} cycles to {target}")
    return 0


def refresh(names) -> int:
    for path in scenario_paths(names):
        records = read(path)
        changed = 0
        for record in records:
            now_result = replay.replay(record)
            touched = now_result != record["result"]
            record["result"] = now_result
            if "battery" in record:
                now_battery = replay.replay_battery(record)
                touched = touched or now_battery != record["battery"].get("result")
                record["battery"]["result"] = now_battery
            changed += touched
        write(path, records)
        print(f"{path.name}: {changed} of {len(records)} cycles changed")
    return 0


# ---- the synthetic seed scenario -------------------------------------------

def simulate_base_load_step() -> list[dict]:
    """One quarter: a car charging in forced mode, a base-load step mid-way.

    A simple closed loop, not a house model: the car draws what it was set to
    one cycle earlier, the base load steps from 1 to 3.2 kW between minutes 5
    and 8, and the ceilings are worked out from the quarter's energy so far:
    the shed limit at 4.2 kW, the aim limit at 4.4 kW and the High limit at
    4.5 kW.
    """
    voltage = 230.0
    high_kw, shed_kw, aim_kw = 4.5, 4.2, 4.4
    start = datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc)
    states: dict = {}
    energy = EnergyInput(
        grid_w=None, solar_w=0.0, house_load_w=0.0, voltage=voltage, off_peak=True,
        cost_peak=0.40, cost_offpeak=0.20, gain_peak=0.10, gain_offpeak=0.10,
    )
    records = []
    setpoint, on, used_ws = 6.0, False, 0.0
    cycles = DEMAND_QUARTER_SECONDS // CONTROLLER_UPDATE_INTERVAL
    for i in range(cycles):
        seconds = i * CONTROLLER_UPDATE_INTERVAL
        now = start + timedelta(seconds=seconds)
        base_w = 3200.0 if 300 <= seconds < 480 else 1000.0
        car_a = setpoint if on else 0.0
        grid_w = base_w + car_a * voltage
        energy.grid_w = grid_w
        left = DEMAND_QUARTER_SECONDS - seconds
        def rest(limit_kw, boundary=None):
            if seconds < 60:
                return boundary
            kw = max((limit_kw * DEMAND_QUARTER_SECONDS - used_ws / 1000.0) / left, 0.0)
            return kw * 1000 / voltage

        ceilings = dict(
            proj_amps=rest(shed_kw),
            aim_amps=rest(aim_kw, boundary=aim_kw * 1000 / voltage),
            high_proj_amps=rest(high_kw),
        )
        app = ApplianceInput(
            uid="car", name="Car", priority=1, min_amps=6, max_amps=16,
            mode=MODE_FORCED, has_fixed_amps=True,
            fixed_amps_value=setpoint if on else 6.0, fixed_amps_hold_seconds=120,
            partial_min_excess_amps=4.0, hysteresis_seconds=120,
            averaging_window_seconds=180, connected=True, entity_on=on,
            measured_amps=car_a, has_power_sensor=True,
        )
        excess = -grid_w / voltage + car_a
        record_excess([app], states, excess)
        snapshot = replay.snapshot_optimize(
            [app], states, excess, high_kw * 1000 / voltage, energy, now,
            **ceilings,
        )
        result = optimize(
            [app], states, excess, high_kw * 1000 / voltage, energy, now,
            **ceilings,
        )
        records.append(replay.with_result(snapshot, result))
        used_ws += grid_w * CONTROLLER_UPDATE_INTERVAL
        on = "car" in result.active
        for cmd in result.fixed_amps_commands:
            setpoint = cmd.value
    return records


def simulate_two_chargers() -> list[dict]:
    """One quarter: two cars in forced mode, the second plugging in at minute 3.

    The same closed loop as above on a 5.0 kW High limit (shed 4.8, aim 4.9)
    and a 0.7 kW base load: 18.7 A of room, less than the first car's maximum
    plus the second's minimum. The first makes room, the second starts, and
    a 2 kW kettle between minutes 8 and 9 sheds neither.
    """
    voltage = 230.0
    high_kw, shed_kw, aim_kw = 5.0, 4.8, 4.9
    start = datetime(2026, 12, 1, 19, 0, tzinfo=timezone.utc)
    states: dict = {}
    energy = EnergyInput(
        grid_w=None, solar_w=0.0, house_load_w=0.0, voltage=voltage, off_peak=True,
        cost_peak=0.40, cost_offpeak=0.20, gain_peak=0.10, gain_offpeak=0.10,
    )
    records = []
    cars = {"car1": dict(setpoint=6.0, on=False), "car2": dict(setpoint=6.0, on=False)}
    used_ws = 0.0
    cycles = DEMAND_QUARTER_SECONDS // CONTROLLER_UPDATE_INTERVAL
    for i in range(cycles):
        seconds = i * CONTROLLER_UPDATE_INTERVAL
        now = start + timedelta(seconds=seconds)
        base_w = 2700.0 if 480 <= seconds < 540 else 700.0
        draw = {uid: car["setpoint"] if car["on"] else 0.0 for uid, car in cars.items()}
        grid_w = base_w + sum(draw.values()) * voltage
        energy.grid_w = grid_w
        left = DEMAND_QUARTER_SECONDS - seconds

        def rest(limit_kw, boundary=None):
            if seconds < 60:
                return boundary
            kw = max((limit_kw * DEMAND_QUARTER_SECONDS - used_ws / 1000.0) / left, 0.0)
            return kw * 1000 / voltage

        ceilings = dict(
            proj_amps=rest(shed_kw),
            aim_amps=rest(aim_kw, boundary=aim_kw * 1000 / voltage),
            high_proj_amps=rest(high_kw),
        )
        apps = [
            ApplianceInput(
                uid=uid, name=uid, priority=n + 1, min_amps=6, max_amps=16,
                mode=MODE_FORCED, has_fixed_amps=True,
                fixed_amps_value=car["setpoint"] if car["on"] else 6.0,
                fixed_amps_hold_seconds=120, partial_min_excess_amps=4.0,
                hysteresis_seconds=120, averaging_window_seconds=180,
                connected=uid == "car1" or seconds >= 180, entity_on=car["on"],
                measured_amps=draw[uid], has_power_sensor=True,
            )
            for n, (uid, car) in enumerate(cars.items())
        ]
        excess = -grid_w / voltage + sum(draw.values())
        record_excess(apps, states, excess)
        args = (apps, states, excess, high_kw * 1000 / voltage, energy, now)
        snapshot = replay.snapshot_optimize(*args, **ceilings)
        result = optimize(*args, **ceilings)
        records.append(replay.with_result(snapshot, result))
        used_ws += grid_w * CONTROLLER_UPDATE_INTERVAL
        for uid, car in cars.items():
            car["on"] = uid in result.active
        for cmd in result.fixed_amps_commands:
            cars[cmd.uid]["setpoint"] = cmd.value
    return records


def main(argv) -> int:
    if len(argv) >= 2 and argv[1] == "cut" and len(argv) == 6:
        return cut(*argv[2:6])
    if len(argv) >= 2 and argv[1] == "refresh":
        return refresh(argv[2:])
    if len(argv) >= 2 and argv[1] == "check":
        problems = [p for path in scenario_paths(argv[2:]) for p in check(path)]
        print("\n".join(problems) or "all scenarios replay as recorded")
        return 1 if problems else 0
    if len(argv) == 2 and argv[1] == "synth":
        target = SCENARIOS / "synthetic_base_load_step.jsonl"
        write(target, simulate_base_load_step())
        print(f"wrote {target}")
        target = SCENARIOS / "synthetic_two_chargers.jsonl"
        write(target, simulate_two_chargers())
        print(f"wrote {target}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
