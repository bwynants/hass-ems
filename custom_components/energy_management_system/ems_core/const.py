"""Domain constants and numeric defaults for the EMS decision core.

Pure values only — no Home Assistant imports and no config-key strings (those
stay in the integration's ``const.py``). The HA ``const.py`` re-exports these so
existing imports keep working.
"""
from __future__ import annotations

# Runtime modes. "unmanaged" means EMS ignores the appliance entirely (it
# neither switches it on/off nor adjusts it) — the replacement for the old
# per-appliance enable switch.
MODE_FORCED = "forced"
MODE_PARTIAL_SOLAR = "partial_solar"
MODE_FULL_SOLAR = "full_solar"
MODE_OFF_PEAK = "off_peak"
MODE_UNMANAGED = "unmanaged"
MODES = [MODE_UNMANAGED, MODE_OFF_PEAK, MODE_PARTIAL_SOLAR, MODE_FULL_SOLAR, MODE_FORCED]
DEFAULT_MODE = MODE_PARTIAL_SOLAR

# Appliance / control defaults.
DEFAULT_VOLTAGE = 230
DEFAULT_HYSTERESIS = 120
DEFAULT_MIN_AMPS = 6
DEFAULT_PRIORITY = 100
DEFAULT_MAX_AMPS = 16
DEFAULT_FIXED_AMPS_HYSTERESIS_SECONDS = 120
DEFAULT_AVERAGING = 180
DEFAULT_AUTO_SWITCHING = True
# Minimum averaged excess, in AMPS, required to run in partial_solar mode (per
# appliance). Compared directly against the averaged surplus amps; the start
# side carries ON_OFF_HYSTERESIS_AMPS on top.
DEFAULT_PARTIAL_MIN_EXCESS_AMPS = 4.0

# Consecutive cycles the peak gate must see a RUNNING appliance's budget below
# its min_amps before it is shed (3 cycles ≈ 30 s at the 10 s interval). The
# appliance's own draw is added back into the budget from its power sensor,
# which polls slower than the grid meter: for a cycle after a charger starts
# the meter already shows the full import while the sensor still reports the
# ramp, so the budget momentarily reads as "no room for the appliance" — and a
# single-cycle gate shed it 10 s after every start. During the grace cycles
# the appliance is throttled to min_amps, so a real overload is still curbed
# at once; only the switch-off waits. A 30 s overshoot cannot move a
# quarter-hour average meaningfully. Starting is never debounced: an OFF
# appliance stays off the moment the budget is short.
PEAK_GATE_SHED_CYCLES = 3

# Solar production (W) at or below which it is treated as "sundown" (no solar to
# follow). An off_peak-mode appliance, during off-peak hours at sundown, then
# scales up on cheap grid like a forced appliance (additive budget, up to the
# peak limit) instead of dribbling at min_amps. With the appliance's
# ``off_peak_full_by_day`` it does so by day as well.
SUNDOWN_SOLAR_W = 100.0

# EV charger: below this car SoC (%) a plugged-in car is charged as if the
# appliance were in `forced` mode. 0 disables the override (nothing is < 0).
DEFAULT_FORCE_CHARGE_BELOW_SOC = 0

# "Should be consuming but isn't" diagnostic. An appliance EMS has switched on
# that draws less than NOT_CONSUMING_AMPS for NOT_CONSUMING_GRACE_SECONDS is
# flagged — the grace covers a charger's start-up delay. A car at or above
# SOC_FULL_PERCENT is exempt: tapering off near full is normal, not a fault.
NOT_CONSUMING_AMPS = 0.5
NOT_CONSUMING_GRACE_SECONDS = 300
SOC_FULL_PERCENT = 95

# How the grid connection is wired. EMS counts in amps of one 230 V phase: the
# factor is how many of those the connection carries per amp of its fuse.
CONNECTION_SINGLE = "single"            # 1 x 230 V
CONNECTION_THREE_400 = "three_400"      # 3 x 400 V + N: 230 V on each phase
CONNECTION_THREE_230 = "three_230"      # 3 x 230 V, no neutral
CONNECTION_FACTORS = {
    CONNECTION_SINGLE: 1.0, CONNECTION_THREE_400: 3.0, CONNECTION_THREE_230: 3 ** 0.5,
}

# Off-peak breakeven default tariff rates (€/kWh). Not exposed in the UI, so the
# breakeven gate always uses these unless a config override is supplied.
DEFAULT_COST_PEAK = 0.40
DEFAULT_COST_OFFPEAK = 0.20
DEFAULT_GAIN_PEAK = 0.10
DEFAULT_GAIN_OFFPEAK = 0.10

# How long after startup the controller may wait for its source sensors before
# it commands anything. Our config entry is set up before the inverter/meter
# integrations have populated, and deciding from those blank readings switches a
# running appliance off (and back on once they arrive). Bounded: past the grace
# the controller starts anyway, so a permanently removed sensor can't freeze it.
STARTUP_GRACE_SECONDS = 180

# Decision reasons: why an appliance is on or off this cycle. Stable codes —
# they are the states of the per-appliance status sensor (translated in the
# shell) and the vocabulary of the decision log.
REASON_UNMANAGED = "unmanaged"                  # mode unmanaged: left alone
REASON_WARMING_UP = "warming_up"                # shell: waiting for the sources
REASON_AUTO_OFF = "auto_switching_off"          # shell: master switch off
REASON_NOT_CONNECTED = "not_connected"          # connected sensor off
REASON_FORCED = "forced"                        # on: mode forced
REASON_SOC_FORCED = "soc_forced"                # on: car SoC below the threshold
REASON_CHARGE_ONCE = "charge_once"              # on: a one-off charge is running
REASON_OFF_PEAK_TARIFF = "off_peak_tariff"      # on: cheap tariff period
REASON_SOLAR = "solar"                          # on: the surplus covers it
REASON_PARTIAL_SOLAR = "partial_solar"          # on: averaged surplus over the threshold
REASON_BREAKEVEN = "breakeven"                  # on: off_peak mode, surplus over breakeven
REASON_NO_SURPLUS = "no_surplus"                # off: not enough surplus
REASON_SOLAR_SPIKE = "solar_spike"              # off: surplus not sustained yet
REASON_BELOW_BREAKEVEN = "below_breakeven"      # off: off_peak mode, peak hours
REASON_START_DELAYED = "start_delayed"          # off: wants on, inside the hysteresis
REASON_STOP_DELAYED = "stop_delayed"            # on: wants off, inside the hysteresis
REASON_PEAK_LIMITED = "peak_limited"            # on: setpoint held down by the peak limit
REASON_PEAK_KEEP = "peak_keep"                  # on: over the High limit, quarter has room
REASON_PEAK_THROTTLE = "peak_throttle"          # on: cut to min before any shed
REASON_PEAK_SHED_DEFERRED = "peak_shed_deferred"  # on: shed waits, house alone still fits
REASON_PEAK_SHED_PENDING = "peak_shed_pending"  # on: shed debounce running
REASON_PEAK_BLOCKED = "peak_blocked"            # off: no room under the peak limit to start
REASON_PEAK_SHED = "peak_shed"                  # off: shed for the peak this cycle
REASON_PEAK_LOCKOUT = "peak_lockout"            # off: shed earlier this quarter
REASON_MEASUREMENT_LOST = "measurement_lost"    # grid reading lost: held at min / not started
REASON_CRITICAL_THROTTLE = "critical_throttle"  # on: demand critical, cut to min
REASON_IDLE_KEPT = "idle_kept"                  # on: demand critical, but it draws nothing
REASON_CRITICAL_OFF = "critical_off"            # off: demand critical
DECISION_REASONS = [
    REASON_UNMANAGED, REASON_WARMING_UP, REASON_AUTO_OFF, REASON_NOT_CONNECTED,
    REASON_FORCED, REASON_SOC_FORCED, REASON_CHARGE_ONCE, REASON_OFF_PEAK_TARIFF, REASON_SOLAR,
    REASON_PARTIAL_SOLAR, REASON_BREAKEVEN,
    REASON_NO_SURPLUS, REASON_SOLAR_SPIKE, REASON_BELOW_BREAKEVEN,
    REASON_START_DELAYED, REASON_STOP_DELAYED,
    REASON_PEAK_LIMITED, REASON_PEAK_KEEP, REASON_PEAK_THROTTLE,
    REASON_PEAK_SHED_DEFERRED, REASON_PEAK_SHED_PENDING,
    REASON_PEAK_BLOCKED, REASON_PEAK_SHED, REASON_PEAK_LOCKOUT,
    REASON_MEASUREMENT_LOST,
    REASON_CRITICAL_THROTTLE, REASON_IDLE_KEPT, REASON_CRITICAL_OFF,
]
# Entries the decision log keeps (one per change of an appliance's on/off
# state, reason or setpoint — not one per cycle).
DECISION_LOG_MAXLEN = 300

# Lost grid measurement. Once the configured grid sensor has been unavailable
# for this long, the controller stops trusting its budget (the solar − house
# fallback knows nothing of the base load): running appliances are held at
# min_amps and nothing is started, until the reading is back. Not switched
# off: a meter that is silent does not show an overload. Shorter than the
# start-up grace on purpose — an appliance at full current on a blind budget
# can fill a quarter in minutes.
GRID_LOST_SECONDS = 60

# Tariff sensor gone. A configured peak-tariff sensor that turns unavailable
# keeps its last known value for this long before the controller falls back
# to "peak hours" (the conservative direction). Without the hold a sensor
# dropping out during off-peak hours reads as peak at once and an `off_peak`
# charger is switched off in the middle of its night charge. One quarter:
# long enough for a restart or an integration reload, short enough that a
# sensor that is really dead does not leave the cheap tariff "on" into the day.
TARIFF_HOLD_SECONDS = 900

# Command verification. An entity (the appliance's switch or setpoint) that
# still does not read what EMS commanded this long after the command is a
# mismatch; ISSUE_WRITE_FAILURES of them in a row raise a repairs issue. The
# time covers an integration that updates its entity on its next poll.
COMMAND_VERIFY_SECONDS = 30

# Repairs issues. A source entity (after the warm-up, or one that drops out
# later) is reported once it has been unavailable for this long — the same
# patience the start-up gate has. A command to an appliance (its switch or its
# setpoint) is reported once this many in a row have failed.
ISSUE_SOURCE_UNAVAILABLE_SECONDS = STARTUP_GRACE_SECONDS
ISSUE_WRITE_FAILURES = 3

# A grid feed with no report from either direction for this long is treated as
# frozen: the optimizer then holds appliance setpoints (no ramp-up), so a stale
# grid reading can't feed a surplus-add-back runaway for appliances with no power
# sensor.
#
# Generous on purpose. Meter integrations commonly publish only on *change* (an
# ESPHome P1 reader with a delta filter, MQTT, a template chain off either), so a
# genuinely flat house load leaves every grid source quiet while the feed is
# perfectly healthy — measured quiet gaps of ~7 min overnight. Below ~10 min this
# threshold mostly reports flat load, not a fault. A feed that really dies goes
# `unavailable`, which the read fallback and the start-up gate already cover.
GRID_STALE_SECONDS = 600

# Main coordinator cycle interval (s) and the fixed_amps setpoint quantisation.
# The setpoint is quantised to FIXED_AMPS_STEP-amp increments, rounded DOWN with
# the deadband margin: run at step N only once N + margin is available (e.g. with
# a 0.5 A step and 0.25 A deadband, 6.8 -> 6.5, and it steps up to 7.0 only at
# 7.25). The margin also acts as a deadband against flicker. A finer step suits
# chargers with sub-amp (mA) current regulation, e.g. Peblar — which is why
# these are only the FALLBACKS: an appliance's "ampere to use" entity publishes
# its own ``step``, and that is what its setpoint is quantised to (with the
# deadband at half of it, the same ratio as the two defaults below).
CONTROLLER_UPDATE_INTERVAL = 10
FIXED_AMPS_DEADBAND = 0.25
FIXED_AMPS_STEP = 0.5

# On/off hysteresis (deadband) in amps, independent of the setpoint step above.
# An appliance that is OFF starts only once min_amps + this margin is available;
# once ON it stays on down to min_amps. Fixed rather than derived from the
# entity's step: a 0.1 A charger would otherwise start and stop on 0.1 A of
# noise around its minimum, damped only by the time-based hysteresis window.
ON_OFF_HYSTERESIS_AMPS = 0.5

# How much wall-clock history to keep per appliance for excess averaging, and
# the resulting sample count (one sample per cycle). Derived from the cycle
# interval so the retained duration stays fixed (1 hour) regardless of the poll
# rate — this is also the longest averaging window that can be honoured in full.
APPLIANCE_HISTORY_SECONDS = 3600
APPLIANCE_HISTORY_MAXLEN = APPLIANCE_HISTORY_SECONDS // CONTROLLER_UPDATE_INTERVAL

# Quarterly demand defaults (kW). Thresholds entered as plain numbers in config.
DEFAULT_MINIMAL_PEAK_WARNING = 4.0
DEFAULT_PEAK_HIGH_SAFETY = 0.4
DEFAULT_PEAK_CRITICAL_SAFETY = 0.2

# Quarterly demand constants.
DEMAND_QUARTER_SECONDS = 900
DEMAND_MAX_POWER_CAP_KW = 40.0
DEMAND_HYSTERESIS_KW = 0.2
# Minute in the quarter from which the High / Critical flags may LATCH (the
# binary sensors and the critical backstop shed). Earlier the projection
# rests on too little of the quarter to be trusted.
DEMAND_HIGH_GATE_MINUTES = 6
DEMAND_CRITICAL_GATE_MINUTES = 8
# Shedding as late as possible. A RUNNING appliance is not shed for peak as
# long as running it this many seconds more and switching it off then still
# ends the quarter under the shed limit with the rest of the house drawing
# what it draws now (see optimizer.optimize). A shed costs the rest of the
# quarter because of the lockout, and a load peak is often over within
# minutes, so the switch-off waits until the house alone is about to fill the
# quarter. The guard covers what lies between the decision and the meter
# seeing it: the shed debounce (PEAK_GATE_SHED_CYCLES cycles), the switch
# itself and the lag of the power sensors.
PEAK_SHED_GUARD_SECONDS = 60
# Minute in the quarter from which High / Critical may be ANNOUNCED (the
# event entity). Later than the latch on purpose: the sensors may show the
# situation early, but a spoken warning two minutes later is still in time
# and skips the projections that settle on their own.
DEMAND_HIGH_ALERT_MINUTES = 8
DEMAND_CRITICAL_ALERT_MINUTES = 10
# Consecutive demand cycles (~10 s each) the flag must stay latched before it
# is announced. The projection reacts to a single sample of the instantaneous
# draw, so a 15 s burst (a kettle, a one-cycle setpoint glitch) crossed the
# limit and was announced as a peak risk the next cycle had already undone.
DEMAND_HIGH_ALERT_SUSTAIN_CYCLES = 3
DEMAND_CRITICAL_ALERT_SUSTAIN_CYCLES = 2
# While the controller is throttling or shedding for peak, hold the
# announcement for this long after its last action: warn only if the
# situation is still there once the shed has had its effect on the meter.
PEAK_ACTION_HOLD_SECONDS = 60

# How long Critical (and High with it) may be held back while a managed
# appliance is still running and the estimate is over the Critical limit.
# Normally the optimizer has shed the appliance long before; if it has not
# after this long, its view of the grid disagrees with the demand side (a
# frozen or wrong grid sensor), and the hold-back lapses so the Critical
# backstop sheds regardless.
CRITICAL_HOLD_BACK_SECONDS = 60

# The demand side is stepped once per control cycle. A control cycle that
# comes this soon (s) after the last step (a refresh between two cycles: a
# tariff entity changed, a mode was chosen) decides on that step's reading
# and judges nothing: the announcements and the stale check count cycles.
DEMAND_MIN_STEP_SECONDS = 8

# How long a load EMS has just switched off still counts as load it is
# taking off the meter. The meter shows it for a cycle longer, and an
# estimate made on that reading says the quarter is lost when the shed has
# just saved it. Two cycles: the one of the shed, and one for the meter.
SHED_SETTLE_SECONDS = 20
# A meter can be later than that, and the appliance's own power sensor
# tells: for as long as it still reads the load EMS switched off, the meter
# is taken to read it too, and for one cycle after. Not past this long
# after the shed: a sensor that never drops (an appliance that did not
# switch off) must not hold High back.
SHED_SETTLE_MAX_SECONDS = 60

# Proactive peak control. The optimizer projects the quarter: the grid draw
# that would end the quarter at (High limit − this margin) becomes the
# ceiling for the rest of the quarter, whenever it is lower than the
# instantaneous High ceiling. Setpoints are lowered against it first; the
# shed is the last resort. The margin is PEAK_AIM_SAFETY, further down: one
# fixed margin under the High limit for on/off appliances and setpoints
# alike. (Up to 0.17 it was a setting of its own, 0.3 kW by default; how
# careful EMS is, is now set with the High safety margin alone.)
# The projection is skipped this long into a quarter: the current-average
# source resets a few seconds after the boundary, and a stale value with
# ~900 s remaining projects a ceiling that is nonsense in either direction.
DEMAND_PROJECTION_SKIP_SECONDS = 60
# Setpoint anti-flap. An upward write may raise the setpoint by at most this
# many amps per write (ramp-down is never limited); and after a reduction that
# was grid-ceiling driven (a base-load step, a quarter tightening) no upward
# write happens for PEAK_CUT_HOLD_SECONDS — the load that pushed us down is
# usually still there, and sawing the setpoint up and down is what makes the
# meter and the projection chase each other.
FIXED_AMPS_MAX_STEP_UP = 2.0
PEAK_CUT_HOLD_SECONDS = 60
# A setpoint REDUCTION the quarter-hour peak asks for does not wait for the
# appliance's write window (fixed_amps_hold_seconds, 120 s by default): that
# window is there to stop the setpoint sawing after the sun, and two minutes
# at the old current is exactly what the peak cannot afford. Only this short
# settle time after the previous write is kept: the appliance's own power
# sensor lags the grid meter by a cycle, so right after a start or a ramp-up
# the budget reads short for a moment without anything being wrong.
PEAK_CUT_SETTLE_SECONDS = 20
# Ramping UP on grid power (forced mode, off-peak at night) does not wait for
# the full write window either. That window damps a setpoint following the
# sun; a grid budget is no noisy signal, and at FIXED_AMPS_MAX_STEP_UP per
# write a 120 s window took ten minutes from 6 to 16 A — most of a quarter.
# The post-cut hold (PEAK_CUT_HOLD_SECONDS) stays the brake after a cut.
FIXED_AMPS_RAMP_UP_SECONDS = 30
# A setpoint goes UP on the lower of the current budget and its average over
# this many seconds, and DOWN on the current budget alone: room has to last a
# few cycles before the setpoint follows it (an airco cycling, a passing gap
# in the clouds), while a shortage is answered at once.
SETPOINT_UP_AVERAGING_SECONDS = 30
# Using the quarter's budget. Late in a quarter that started quietly the
# projected ceiling allows far more than the High limit; a RUNNING appliance
# on grid power may then ramp up past the High limit, to what the quarter
# still has room for. That room is energy, and the projection turns it into
# power by dividing by the time left, so it grows without bound toward the
# end of the quarter. Past the High limit it is therefore spread over at
# least this many seconds: with less than that left, the leftover is counted
# as if this much time remained. The appliance's own maximum is the other
# bound, and the connection's limit where one is configured.
PEAK_BUDGET_MIN_HORIZON_SECONDS = 180
# Where a running appliance WITH A SETPOINT steers the quarter: this many kW
# under the High limit (the aim limit). Such an appliance is its own reserve
# — as long as it runs above its minimum, a peak elsewhere in the house is
# answered by lowering it — so it does not need the shed margin as well.
# Stacked, the margins cost about a fifth of the charging power. The margin
# that is left covers what the setpoint cannot see coming: the lag between
# a write and the meter, and a quarter that ends a few hundredths of a kW
# over where it was aimed. Whether such an appliance may stay on is judged
# on the High limit itself; an on/off appliance keeps the shed limit.
# Not a setting: what it covers is the lag between a write and the meter,
# which is EMS's own and not the house's. (It was one up to 0.17.) It is
# the shed margin as well: what an on/off appliance is kept on against,
# and what a start is judged on.
PEAK_AIM_SAFETY = 0.1
# The setpoint gap. A charger draws less than the current it is allowed (at
# a 12.5 A limit it may draw 11.3 A). With the setpoint at the budget itself
# the appliance runs that much under it for the whole quarter; the unused
# budget piles up in the projection and the setpoint creeps after it, to a
# sprint in the last minute and a drop at the boundary. So the gap between
# setpoint and measured draw is learned (smoothed over the cycles in which
# the setpoint has been standing for SETPOINT_GAP_SETTLE_SECONDS) and added
# to the wanted draw. Capped: a car that takes less than it is offered (its
# own limit, a nearly full battery) is not the charger's gap, and must not
# wind the setpoint up.
SETPOINT_GAP_MAX_AMPS = 2.0
# That cap bounds how far the setpoint sits above the budget, not the budget
# itself: a car that takes less leaves the quarter under-used, the room for
# the rest of it grows, and the setpoint was raised after it (13 A to 25 A
# in ten minutes, 19 writes, while a car tapered off from 9 A to nothing).
# So the setpoint is not raised while the appliance has drawn this far under
# it for SETPOINT_HOLD_BACK_SECONDS: the gap cap, or this share of the
# setpoint when that is more (an appliance that always runs a fixed share
# under its setpoint is not holding back). It may still come down.
SETPOINT_HOLD_BACK_SHARE = 0.25
SETPOINT_HOLD_BACK_SECONDS = 60
# Planning the setpoint of a running appliance on grid power. Worked out
# from the surplus of one cycle, every shortage is answered at once and in
# full: a kettle takes a charger down by amps, with a minute of hold and
# several writes to get back, in a quarter that has room to spare. Taking
# the whole dip out of the setpoint assumes the kettle stays on to the end
# of the quarter.
#
# So the setpoint is planned on the MEDIAN surplus of the last
# PLAN_BASE_SECONDS: what the house usually draws. A burst shorter than half
# the window does not move it; the energy the burst really cost comes back
# through the quarter's projection, spread over the time that is left. A
# load that stays moves the median once, after half the window.
#
# That is safe for exactly as long as the appliance itself is the reserve:
# the plan is used only while running on for one more guard period
# (PEAK_SHED_GUARD_SECONDS) and acting then would still end the quarter
# under the limit the appliance is kept on against (see
# optimizer._Ceilings.cut_can_wait). Past that point the current cycle
# decides, at once.
PLAN_BASE_SECONDS = 180
# While it is planned the setpoint is left alone inside a band: it goes up
# only for at least PLAN_RAISE_MIN_AMPS and down only for at least
# PLAN_LOWER_MIN_AMPS. Nothing is lost in the band — what is not drawn (or
# drawn too much) shows up in the projection, and the difference grows until
# it is worth a write. Wider upwards: standing a little under the plan costs
# a few watts, standing over it ends the quarter over the aim.
PLAN_RAISE_MIN_AMPS = 0.5
PLAN_LOWER_MIN_AMPS = 0.2
# A raise must also be worth it over the quarter: at least this many amps as
# a quarter average, so the later in the quarter the more it takes (0.5 A
# with six minutes left, 1 A with three, 3 A with one). The projection is
# worked out from the meter's running average, which can be a cycle
# behind what the house draws, and that
# error grows with 1/seconds_left like the projection itself: with a minute
# to go it can read more than an amp of room that is not there, and the
# raise is cut back seconds later. A real shortfall of that size late in a
# quarter is worth a few watts.
PLAN_RAISE_WORTH_AMPS = 0.2
# No raise past the High limit this close to the end of the quarter. What is
# left of the budget then is small in energy but large in amps (it has to be
# used in seconds), and the setpoint it sprints to is cut again at the
# boundary.
# Up to the High limit a raise stays possible: an appliance throttled to its
# minimum a moment ago must be able to come back.
PLAN_NO_SPRINT_SECONDS = 60

# Sharing the grid room: what is set aside for a lower-priority appliance on
# top of its minimum, so the appliance ahead of it does not steer to the amp
# and leave its gate on the edge (a charger's draw wanders a few tenths of
# an amp around its setpoint). An appliance with a setpoint simply uses it.
RESERVE_MARGIN_AMPS = 0.5

# A lowering must be worth its write too: what it takes off the quarter is
# the step times the share of the quarter that is left. Under this many amps
# of quarter average (0.05 A is about 12 W) the setpoint is left alone. That
# is 0.75 A with a minute to go and 4.5 A with ten seconds: the aim ceiling
# swings by amps there for a few watts of house load, and such a cut is
# undone a minute into the next quarter. Not for a cut the peak gate asks for.
PLAN_LOWER_WORTH_AMPS = 0.05

# A change of the tariff period must be read this long before it is believed.
# A tariff sensor (often a template) can flip for a cycle while Home
# Assistant stops or its sources reload, as a perfectly valid value: an
# `off_peak` charger would be switched off mid-charge on one such reading.
# A real change of period comes 30 s late, which costs nothing.
TARIFF_CONFIRM_SECONDS = 30

# The meter's quarter. Its running average resets some seconds after the
# clock's :00/:15/:30/:45. Steered on the clock, a quarter ends over the aim
# by the energy of those seconds. The offset is learned from the moment the
# average drops back; a reset further than this from a boundary is not one
# (a sensor restart), and each new one moves the estimate by this share.
QUARTER_OFFSET_MAX_SECONDS = 120
QUARTER_OFFSET_SMOOTHING = 0.3
SETPOINT_GAP_SETTLE_SECONDS = 20
SETPOINT_GAP_SMOOTHING = 0.3
DEMAND_UPDATE_INTERVAL_SECONDS = 10
# How long held (last-known) demand readings may bridge a source dropout
# before the feature reports itself unavailable instead of acting on stale
# data (frozen estimates re-latching Critical every quarter, frozen headroom).
DEMAND_STALE_SECONDS = 300
