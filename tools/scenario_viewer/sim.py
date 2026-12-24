"""Replay a recorded scenario with, or without, a home battery.

A scenario (``tests/scenarios/*.jsonl``) is a run of cycle records: what the
grid meter read, what each appliance drew and what EMS decided. Here a
battery is put beside it, and the battery steps of the coordinator are run
on every cycle with the real ``ems_core.battery`` code:

* the battery sees the grid as the coordinator shows it (as if it were idle):
  the recorded reading, since no scenario has a battery;
* its peak need is worked out as in ``_battery_peak_need_w``: only once the
  managed appliances draw nothing, against the High limit's rest of quarter,
  on the meter as it would read with the battery;
* the ceilings it sees are the recorded ones, lowered by what it discharged
  this quarter (``hidden_ceiling_amps``);
* it does what it is told at once, and its power counts on the meter until
  the next cycle.
* while it holds the quarter (waiting with the power to make it up, or
  covering the need: ``battery.peak_hold``) it counts as load EMS can still
  take off, and High and Critical are held back, as in the coordinator;
* an announcement also waits while the draw still fits under the month
  peak (``demand.reduce_by_kw``), as in the demand coordinator.

The appliances are not re-decided: they draw what they drew in the
recording. A battery that discharges for a peak steps in only after they
are cut, so that leaves the peak logic as it is; a battery that charges on
the sun would, in reality, have left the appliances less.
"""
from __future__ import annotations

import json
import pathlib
import sys
from dataclasses import dataclass, replace
from datetime import datetime, timezone

_ROOT = pathlib.Path(__file__).resolve().parents[2]
_INTEGRATION = _ROOT / "custom_components" / "energy_management_system"
if str(_INTEGRATION) not in sys.path:
    sys.path.append(str(_INTEGRATION))

from ems_core import battery, replay  # noqa: E402
from ems_core.const import (  # noqa: E402
    DEMAND_PROJECTION_SKIP_SECONDS, DEMAND_QUARTER_SECONDS, MODE_OFF_PEAK, MODE_UNMANAGED,
    NOT_CONSUMING_AMPS, PEAK_ACTION_HOLD_SECONDS, QUARTER_OFFSET_MAX_SECONDS,
)
from ems_core.demand import compute_demand, reduce_by_kw, rest_of_quarter_kw  # noqa: E402
from ems_core.demand_alerts import DemandAlertState, step_alerts  # noqa: E402
from ems_core.energy import actual_amps, managed_consumption_amps  # noqa: E402
from ems_core.models import EnergyInput  # noqa: E402

SCENARIOS = _ROOT / "tests" / "scenarios"
# The appliance decisions that put the optimizer's result in ``peak_limited``
# (the controller is acting for the peak: the announcement is held).
PEAK_ACTION_REASONS = {
    "peak_limited", "peak_keep", "peak_throttle", "peak_shed_deferred",
    "peak_shed_pending", "peak_shed",
}
DEFAULT_VOLTAGE = 230.0


@dataclass
class BatteryOptions:
    """The battery put in: what it is, and how it starts."""
    max_charge_w: float = 3500.0
    max_discharge_w: float = 3500.0
    capacity_kwh: float = 5.0
    soc: float = 100.0
    mode: str = MODE_OFF_PEAK
    priority: int = 50
    reserve_soc: float = battery.DEFAULT_RESERVE_SOC
    floor_soc: float = battery.DEFAULT_FLOOR_SOC
    dual_tariff: bool = True
    # Discharging for the house: "always", "never" (only in the dear
    # period) or "off" (in neither). The select's "smart" needs the sun
    # forecast, which is not recorded.
    offpeak_discharge: str = "always"


# ---- reading a scenario ----------------------------------------------------

def scenario_names() -> list[str]:
    return sorted(p.stem for p in SCENARIOS.glob("*.jsonl"))


def load(name: str) -> list[dict]:
    path = (SCENARIOS / f"{name}.jsonl").resolve()
    if path.parent != SCENARIOS.resolve() or not path.exists():
        raise FileNotFoundError(name)
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _time(record: dict) -> datetime:
    now = datetime.fromisoformat(record["now"])
    return now if now.tzinfo else now.replace(tzinfo=timezone.utc)


def _voltage(record: dict, fallback: float) -> float:
    v = (record.get("energy") or {}).get("voltage")
    return float(v) if v else fallback


def _implied_so_far_kw(record: dict, offset: float, voltage: float) -> float | None:
    """The quarter so far EMS worked with, read back from its High ceiling.

    ``high_proj_amps`` is the rest-of-quarter ceiling to the High limit
    (``peak_amps``); with the time left, that gives back the energy so far.
    None when the ceiling is missing or clipped at zero.
    """
    high, rest = record.get("peak_amps"), record.get("high_proj_amps")
    if high is None or rest is None or rest <= 0:
        return None
    ts = _time(record).timestamp() - offset
    remaining = DEMAND_QUARTER_SECONDS - int(ts % DEMAND_QUARTER_SECONDS)
    return (high - rest * remaining / DEMAND_QUARTER_SECONDS) * voltage / 1000.0


def recorded_offset(records: list[dict]) -> float | None:
    """The meter's quarter offset (s) the records carry; None in older ones."""
    for record in records:
        if record.get("quarter_offset"):
            return float(record["quarter_offset"])
    return None


def site_offset(name: str) -> float | None:
    """The median offset the same site's newer recordings carry.

    A meter's quarter offset holds from day to day: a recording made before
    EMS learned it takes the one its site has since.
    """
    site = name.split("_", 1)[0]
    found = []
    for other in scenario_names():
        if other != name and other.split("_", 1)[0] == site:
            value = recorded_offset(load(other))
            if value is not None:
                found.append(value)
    if not found:
        return None
    found.sort()
    return found[len(found) // 2]


def quarter_offset(name: str, records: list[dict]) -> tuple[float, str]:
    """The offset to replay with, and where it came from."""
    value = recorded_offset(records)
    if value is not None:
        return value, "recorded"
    if name.startswith("synthetic"):
        return 0.0, "synthetic"
    value = site_offset(name)
    if value is not None:
        return value, "site"
    return fit_quarter_offset(records), "fitted"


def fit_quarter_offset(records: list[dict]) -> float:
    """The meter's quarter offset (s), fitted to the recording.

    Every offset within the limit is tried: from each quarter boundary
    inside the recording, the grid draw is added up, and the offset whose
    sums best match the energy so far that EMS worked with is kept. 0 when
    the recording crosses no boundary. Weak on a light load: a fallback.
    """
    readings = [r for r in records if r["kind"] == "optimize" and r.get("energy")]
    if len(readings) < 2:
        return 0.0
    best, best_err = 0.0, None
    for offset in range(-QUARTER_OFFSET_MAX_SECONDS, QUARTER_OFFSET_MAX_SECONDS + 1):
        err, n = 0.0, 0
        sum_kws, quarter = None, None
        for a, b in zip(readings, readings[1:]):
            ta, tb = _time(a).timestamp() - offset, _time(b).timestamp() - offset
            qa, qb = int(ta // DEMAND_QUARTER_SECONDS), int(tb // DEMAND_QUARTER_SECONDS)
            grid_kw = max(a["energy"]["grid_w"], 0.0) / 1000.0  # import only
            if qb != qa:
                # The boundary: from here the sum is known.
                quarter, sum_kws = qb, grid_kw * (tb - qb * DEMAND_QUARTER_SECONDS)
            elif sum_kws is not None and qb == quarter:
                sum_kws += grid_kw * (tb - ta)
            if sum_kws is None or qb != quarter:
                continue
            # EMS worked out the time left with its own offset (none before
            # it learned one), whatever the meter's is.
            implied = _implied_so_far_kw(b, b.get("quarter_offset") or 0.0,
                                         _voltage(b, DEFAULT_VOLTAGE))
            if implied is None:
                continue
            err += (implied * DEMAND_QUARTER_SECONDS - sum_kws) ** 2
            n += 1
        if n and (best_err is None or err / n < best_err):
            best, best_err = float(offset), err / n
    return best


@dataclass
class Cycle:
    now: datetime
    kind: str
    grid_w: float          # the meter without a battery
    grid_known: bool       # False: filled in between readings, or held
    voltage: float
    record: dict
    apps: list             # the appliances as they drew (ApplianceInput)
    # A Critical cycle records only the appliances: the tariff and the High
    # limit are carried over from the cycle before.
    energy: dict | None = None
    peak_amps: float | None = None
    held: bool = False
    solar_w: float | None = None  # the solar production, when there is a sensor


def cycles(records: list[dict], hold_after_critical: bool = False) -> list[Cycle]:
    """The grid draw of every cycle.

    Critical cycles carry no reading: they are filled in on a straight line
    between the readings around them. With ``hold_after_critical``, from the
    first Critical cycle on, everything is held at what it drew just before:
    what would have happened had nobody switched anything off by hand (and
    EMS, with the house still over, had not started anything again).
    """
    out: list[Cycle] = []
    voltage = DEFAULT_VOLTAGE
    held: Cycle | None = None
    energy, peak = None, None
    for record in records:
        voltage = _voltage(record, voltage)
        energy = record.get("energy") or energy
        if record["kind"] == "optimize":
            peak = record.get("peak_amps")
        if hold_after_critical and held is None and record["kind"] == "critical" and out:
            held = out[-1]
        if held is not None:
            out.append(Cycle(_time(record), record["kind"], held.grid_w, False,
                             held.voltage, record, held.apps, energy, peak, held=True,
                             solar_w=held.solar_w))
            continue
        apps, _ = replay.restore(record)
        grid = (record.get("energy") or {}).get("grid_w")
        out.append(Cycle(_time(record), record["kind"],
                         float("nan") if grid is None else float(grid),
                         grid is not None, voltage, record, apps, energy, peak,
                         solar_w=(energy or {}).get("solar_w")))
    # Fill the gaps.
    known = [i for i, c in enumerate(out) if c.grid_w == c.grid_w]
    for i, c in enumerate(out):
        if c.grid_w == c.grid_w:
            continue
        before = [k for k in known if k < i]
        after = [k for k in known if k > i]
        if before and after:
            a, b = out[before[-1]], out[after[0]]
            f = (c.now - a.now) / (b.now - a.now)
            c.grid_w = a.grid_w + (b.grid_w - a.grid_w) * f
        elif before or after:
            c.grid_w = out[(before or after)[-1 if before else 0]].grid_w
        else:
            c.grid_w = 0.0
    return out


# ---- running it ------------------------------------------------------------

def _battery_input(opts: BatteryOptions, soc: float, power_w: float) -> battery.BatteryInput:
    return battery.BatteryInput(
        uid="battery", name="Battery", mode=opts.mode, priority=opts.priority,
        soc=soc, charge_w=max(power_w, 0.0), discharge_w=max(-power_w, 0.0),
        max_charge_w=opts.max_charge_w, max_discharge_w=opts.max_discharge_w,
        reserve_soc=opts.reserve_soc, floor_soc=opts.floor_soc,
        offpeak_floor_soc=100.0 if opts.offpeak_discharge == "never" else None,
        house_discharge=opts.offpeak_discharge != "off",
    )


def _context(c: Cycle, opts: BatteryOptions, batt: battery.BatteryInput,
             state: battery.BatteryState, need_w: float, quarter: int,
             seconds_left: float, meter_over: bool = False,
             quarter_over: bool = False) -> battery.BatteryContext:
    """The context the coordinator would build (``_run_battery``)."""
    record, v, apps = c.record, c.voltage, c.apps
    ahead = after = feedable = 0.0
    for app in apps:
        if app.mode == MODE_UNMANAGED or not app.entity_on:
            continue
        draw = actual_amps(app) * v
        if app.priority < batt.priority:
            ahead += draw
        else:
            after += draw
        if app.soc is None:      # no EV state of charge: it can be fed
            feedable += draw
    # What the house leaves with the appliances added back (the recorded
    # ``excess_amps``, worked out again: the grid may be filled in or held).
    gross_amps = -c.grid_w / v + managed_consumption_amps(apps)
    hidden = battery.hidden_ceiling_amps(state, quarter, seconds_left, v)
    ceiling = None
    peak = c.peak_amps
    if peak is not None:
        steer = record.get("aim_amps")
        if steer is None:
            steer = record.get("proj_amps")
        if steer is not None:
            steer -= hidden
        ceiling = (peak if steer is None else min(peak, steer)) * v
    energy = c.energy
    off_peak = bool(energy and energy.get("off_peak"))
    kw = {}
    if energy:
        e = replay._load(EnergyInput, dict(energy))
        kw = dict(
            cost_now=e.cost_offpeak if off_peak and opts.dual_tariff else e.cost_peak,
            cost_best=(max(e.cost_peak, e.cost_offpeak) if opts.dual_tariff else e.cost_peak),
            gain_now=e.gain_now,
        )
    return battery.BatteryContext(
        surplus_w=gross_amps * v, ahead_w=ahead, after_w=after, feedable_w=feedable,
        ceiling_w=ceiling, off_peak=off_peak and opts.dual_tariff,
        dual_tariff=opts.dual_tariff, peak_need_w=need_w, meter_over=meter_over,
        quarter_over=quarter_over, **kw,
    )


def run(records: list[dict], opts: BatteryOptions | None, *,
        hold_after_critical: bool = False, offset: float | None = None,
        critical_margin_kw: float = 0.1) -> dict:
    """Replay the scenario; ``opts`` None replays it without a battery."""
    offset = fit_quarter_offset(records) if offset is None else offset
    cs = cycles(records, hold_after_critical)
    state = battery.BatteryState()
    soc = opts.soc if opts else None
    power = 0.0
    series = []
    quarters: dict[int, dict] = {}
    quarter_kws = None   # energy this quarter (kW·s), on the meter with the battery
    current_q = None
    taken_ws = 0.0
    # High and Critical as the demand coordinator would work them out on
    # this meter (with or without the battery): the latches, the hold-back
    # clock and the announcements.
    high_on = critical_on = False
    held_since = None
    alerts = DemandAlertState()
    action_until = None
    # The battery's hold on the quarter, as the coordinator keeps it.
    uncovered = None
    # What the last cycle of a quarter drew past its end: the next quarter's.
    carry_kws = carry_real_kws = 0.0
    for i, c in enumerate(cs):
        ts = c.now.timestamp() - offset
        q = int(ts // DEMAND_QUARTER_SECONDS)
        done = ts % DEMAND_QUARTER_SECONDS
        left = DEMAND_QUARTER_SECONDS - int(done)
        if q != current_q:
            current_q = q
            implied = None
            if i == 0:
                # Only when EMS's quarter (its own offset) is the meter's,
                # and the figure is one the quarter can hold.
                ems_offset = c.record.get("quarter_offset") or 0.0
                ems_q = (c.now.timestamp() - ems_offset) // DEMAND_QUARTER_SECONDS
                implied = _implied_so_far_kw(c.record, ems_offset, c.voltage)
                if ems_q != q or implied is None or not (
                    -0.5 <= implied * DEMAND_QUARTER_SECONDS / max(done, 1.0) <= 50.0
                ):
                    implied = None
            if i == 0 and done > 30:
                # The scenario starts mid-quarter: take what EMS had so far,
                # or assume the first reading held from the boundary.
                quarter_kws = (implied * DEMAND_QUARTER_SECONDS if implied is not None
                               else max(c.grid_w, 0.0) / 1000.0 * done)
                partial = implied is None
                # What EMS had so far is the meter as it really read (with
                # the real battery, when the recording has one).
                carry_real_kws = quarter_kws if implied is not None else 0.0
            else:
                quarter_kws, partial = carry_kws, False
            quarters[q] = dict(
                start=(q * DEMAND_QUARTER_SECONDS + offset), partial_start=partial,
                kws=quarter_kws, seconds=done, high_kw=None, discharged_kwh=0.0,
                charged_kwh={}, solar_kwh=0.0,
                # The meter as it really read, when the recording has a
                # battery in every cycle of the quarter.
                real_kws=carry_real_kws, real_all=True,
            )
            carry_kws = carry_real_kws = 0.0
        until = cs[i + 1].now if i + 1 < len(cs) else None
        dt = (until - c.now).total_seconds() if until else 10.0
        apps = c.apps
        managed = managed_consumption_amps(apps)
        high_amps = c.peak_amps
        high_kw = None if high_amps is None else high_amps * c.voltage / 1000.0
        if high_kw is not None:
            quarters[q]["high_kw"] = high_kw

        decision = None
        need = after_w = 0.0
        held = battery.PeakHold(False, None)
        charge_w = 0.0
        if opts is not None:
            batt = _battery_input(opts, soc, power)
            charge_w, discharge_w = battery.readings(batt, state, c.now)
            battery.note_discharge(state, q, discharge_w, dt)
            meter_over = quarter_over = False
            if high_kw is not None:
                # As ``_battery_peak_need_w``: on the meter with the battery,
                # against the High limit's rest of the quarter.
                allowed = high_kw
                if done >= DEMAND_PROJECTION_SKIP_SECONDS:
                    allowed = rest_of_quarter_kw(
                        quarter_kws / DEMAND_QUARTER_SECONDS, left, high_kw
                    )
                import_w = c.grid_w + power
                quarter_over = battery.peak_need_w(import_w, discharge_w, allowed * 1000.0) > 0
                if managed <= NOT_CONSUMING_AMPS:
                    need = battery.peak_need_w(import_w, discharge_w, allowed * 1000.0, charge_w)
                    meter_over = quarter_over
            ctx = _context(c, opts, batt, state, need, q, left, meter_over, quarter_over)
            after_w = ctx.after_w
            decision = battery.decide(batt, state, ctx, c.now)
            held = battery.peak_hold(batt, decision, need, uncovered)
            uncovered = held.uncovered_cycles
            if decision.power_w is not None:
                power = decision.power_w
            # Not below the floor, not above full.
            room_kwh = opts.capacity_kwh * (100.0 - soc) / 100.0
            left_kwh = opts.capacity_kwh * (soc - opts.floor_soc) / 100.0
            if power > 0 and power * dt / 3.6e6 > room_kwh:
                power = room_kwh * 3.6e6 / dt
            if power < 0 and -power * dt / 3.6e6 > left_kwh:
                power = -max(left_kwh, 0.0) * 3.6e6 / dt

        meter_w = c.grid_w + power
        level, estimate, announced = None, None, []
        if high_kw is not None:
            # compute_demand takes the month maximum and two safeties; only
            # the High limit is recorded, so the month maximum is put at
            # High + the Critical margin + the Critical safety.
            crit_safety = 0.2
            r = compute_demand(
                current_so_far=quarter_kws / DEMAND_QUARTER_SECONDS,
                power_consumed=max(meter_w, 0.0) / 1000.0,
                month_max_src=high_kw + critical_margin_kw + crit_safety,
                minimal=0.0, high_safety=critical_margin_kw + crit_safety,
                crit_safety=crit_safety, seconds_done=int(done),
                minute_in_quarter=int(done // 60), high_on=high_on,
                critical_on=critical_on,
                # As the coordinator's ``peak_sheddable``: an appliance still
                # drawing, the battery charging, or the battery holding the
                # quarter (waiting with the power to make it up, or covering it).
                sheddable_on=(
                    managed > NOT_CONSUMING_AMPS or held.holds
                    or (decision is not None and battery.is_charging(decision))
                ),
                sheddable_kw=(
                    managed * c.voltage / 1000.0 + charge_w / 1000.0
                    + held.spare_w / 1000.0
                ),
                held_seconds=0.0 if held_since is None else (c.now - held_since).total_seconds(),
            )
            if not r.critical_held:
                held_since = None
            elif held_since is None:
                held_since = c.now
            high_on, critical_on = r.high, r.critical
            # Acting for the peak this cycle: the battery holding the quarter,
            # an appliance held down or shed for it, or a Critical shed with
            # load still drawing. The announcement waits PEAK_ACTION_HOLD.
            reasons = {d.get("reason") for d in
                       c.record.get("result", {}).get("decisions", {}).values()}
            acting = (
                bool(reasons & PEAK_ACTION_REASONS)
                or (c.kind == "critical" and managed > NOT_CONSUMING_AMPS)
                or held.holds
            )
            if acting:
                action_until = c.now.timestamp() + PEAK_ACTION_HOLD_SECONDS
            # As the demand coordinator: on the ceiling it publishes (2 decimals).
            ceiling = None if r.peak_ceiling is None else round(r.peak_ceiling, 2)
            reduce_by = reduce_by_kw(max(meter_w, 0.0) / 1000.0, ceiling)
            alerts, announced = step_alerts(
                alerts, quarter_id=q, high=r.high, critical=r.critical,
                minute_in_quarter=int(done // 60),
                hold=action_until is not None and c.now.timestamp() < action_until,
                fits=reduce_by is not None and round(reduce_by, 2) <= 0,
            )
            level = "critical" if r.critical else "high" if r.high else None
            estimate = r.estimate
            if level == "critical" or (level == "high" and quarters[q].get("level") != "critical"):
                quarters[q]["level"] = level
            quarters[q].setdefault("alerts", []).extend(announced)
        start_kws = quarter_kws
        # The meter counts what it takes from the grid: export does not
        # bring the quarter down. A cycle that runs past the quarter's end
        # counts there only up to it; the rest is the next quarter's.
        in_quarter = min(dt, max(DEMAND_QUARTER_SECONDS - done, 0.0))
        past = min(dt - in_quarter, DEMAND_QUARTER_SECONDS)
        quarter_kws += max(meter_w, 0.0) / 1000.0 * in_quarter
        carry_kws = max(meter_w, 0.0) / 1000.0 * past
        quarters[q]["kws"] = quarter_kws
        quarters[q]["seconds"] = min(done + dt, DEMAND_QUARTER_SECONDS)
        if power < 0:
            quarters[q]["discharged_kwh"] += -power * dt / 3.6e6
        if c.solar_w:
            quarters[q]["solar_kwh"] += c.solar_w * dt / 3.6e6
        # What the appliances (the car) drew.
        app_amps = [actual_amps(a) if a.entity_on else 0.0 for a in apps]
        for a, amps in zip(apps, app_amps):
            charged = quarters[q]["charged_kwh"]
            charged[a.name] = charged.get(a.name, 0.0) + amps * c.voltage * dt / 3.6e6
        # Charging on what the appliances after it drew in the recording:
        # with the battery they would have had that much less.
        if power > 0 and after_w > 0:
            taken_ws += min(power, after_w) * dt

        # What a real battery did, when the recording has one (not while the
        # house is held: that is no longer what happened).
        recorded = None
        rb = None if c.held else c.record.get("battery")
        if rb and rb.get("meter_w") is not None:
            inp = rb.get("input") or {}
            recorded = dict(
                meter_w=round(rb["meter_w"], 1),
                battery_w=round((inp.get("charge_w") or 0.0) - (inp.get("discharge_w") or 0.0), 1),
                soc=inp.get("soc"),
                reason=(rb.get("result") or {}).get("reason"),
            )
            quarters[q]["real_kws"] += max(rb["meter_w"], 0.0) / 1000.0 * in_quarter
            carry_real_kws = max(rb["meter_w"], 0.0) / 1000.0 * past
        else:
            quarters[q]["real_all"] = False
            carry_real_kws = 0.0
        decisions = c.record.get("result", {}).get("decisions", {})
        demand = dict(level=level, alerts=announced,
                      estimate_kw=None if estimate is None else round(estimate, 3))
        point = dict(
            t=c.now.isoformat(), kind=c.kind, grid_w=round(c.grid_w, 1),
            solar_w=None if c.solar_w is None else round(c.solar_w, 1),
            demand=demand,
            recorded=recorded,
            grid_known=c.grid_known, held=c.held, meter_w=round(meter_w, 1),
            quarter=q, quarter_done=round(done, 1),
            # The quarter so far, as the meter counts it (energy over the
            # whole quarter's length), at this cycle and at the next.
            avg_start_kw=round(start_kws / DEMAND_QUARTER_SECONDS, 3),
            avg_kw=round(quarter_kws / DEMAND_QUARTER_SECONDS, 3),
            high_kw=None if high_kw is None else round(high_kw, 3),
            appliances=[
                dict(
                    uid=a.uid, name=a.name, amps=round(amps, 2),
                    power_w=round(amps * c.voltage, 1),
                    on=a.entity_on, setpoint=a.fixed_amps_value, soc=a.soc,
                    reason=(decisions.get(a.uid) or {}).get("reason"),
                )
                for a, amps in zip(apps, app_amps)
            ],
        )
        if opts is not None:
            soc += power * dt / 3.6e6 / opts.capacity_kwh * 100.0
            soc = min(max(soc, 0.0), 100.0)
            stored = opts.capacity_kwh * soc / 100.0
            point.update(
                battery_w=round(power, 1), soc=round(soc, 2), need_w=round(need, 1),
                battery_reason=decision.reason if decision else None,
                # What is left, in all and above the floor (what a peak can
                # still draw on).
                stored_kwh=round(stored, 3),
                usable_kwh=round(max(stored - opts.capacity_kwh * opts.floor_soc / 100.0, 0.0), 3),
            )
            quarters[q]["stored_kwh"] = stored
        series.append(point)

    quarter_list = []
    for q, d in sorted(quarters.items()):
        quarter_list.append(dict(
            quarter=q,
            start=datetime.fromtimestamp(d["start"], timezone.utc).isoformat(),
            end=datetime.fromtimestamp(d["start"] + DEMAND_QUARTER_SECONDS,
                                       timezone.utc).isoformat(),
            avg_kw=round(d["kws"] / DEMAND_QUARTER_SECONDS, 3),
            complete=d["seconds"] >= DEMAND_QUARTER_SECONDS - 15 and not d["partial_start"],
            covered_seconds=round(d["seconds"]),
            high_kw=None if d["high_kw"] is None else round(d["high_kw"], 3),
            discharged_kwh=round(d["discharged_kwh"], 3),
            charged_kwh={k: round(v, 3) for k, v in d["charged_kwh"].items()},
            solar_kwh=round(d["solar_kwh"], 3),
            level=d.get("level"), alerts=d.get("alerts", []),
            stored_kwh=None if d.get("stored_kwh") is None else round(d["stored_kwh"], 3),
            real_avg_kw=(
                round(d["real_kws"] / DEMAND_QUARTER_SECONDS, 3)
                if d["real_all"] and not d["partial_start"] and d["seconds"] >= DEMAND_QUARTER_SECONDS - 15
                else None
            ),
        ))
    return dict(offset=offset, series=series, quarters=quarter_list,
                taken_from_appliances_kwh=round(taken_ws / 3.6e6, 3))


def replay_scenario(name: str, opts: BatteryOptions | None, *,
                    hold_after_critical: bool = False,
                    offset: float | None = None,
                    critical_margin_kw: float = 0.1) -> dict:
    """The scenario without a battery and, with ``opts``, with one."""
    records = load(name)
    if offset is None:
        offset, source = quarter_offset(name, records)
    else:
        source = "given"
    out = dict(
        name=name, cycles=len(records), offset=offset, offset_source=source,
        hold_after_critical=hold_after_critical,
        without=run(records, None, hold_after_critical=hold_after_critical, offset=offset,
                    critical_margin_kw=critical_margin_kw),
    )
    if opts is not None:
        out["with"] = run(records, opts, hold_after_critical=hold_after_critical,
                          offset=offset, critical_margin_kw=critical_margin_kw)
        out["battery"] = opts.__dict__
    return out
