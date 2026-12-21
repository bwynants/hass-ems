#!/usr/bin/env python3
"""How much does the morning say about the afternoon, on this roof?

EMS records, per clock hour, the solar forecast as it stood when the hour
began and what the panels then produced (``ems_core.solar_accuracy``). This
tool reads those hours and replays every recorded day: at each hour it takes
today's ratio (produced ÷ forecast over the last finished hours) and predicts
the rest of the day with it, for several window lengths and weights.

    predicted = forecast of the rest of the day × (typical + weight × (ratio − typical))

``typical`` is produced ÷ forecast over everything recorded, so weight 0 is
"the forecast as it usually turns out" and weight 1 is "the rest of today
goes like the last hours did". The table gives, per window and weight, how
far the predictions were off, as a share of what was produced.

    python3 tools/forecast_backtest.py <diagnostics download or .storage file>

The file is the integration's diagnostics download, or Home Assistant's
``.storage/energy_management_system_sun_<entry id>``.
"""
from __future__ import annotations

import json
import pathlib
import sys

sys.path.append(str(
    pathlib.Path(__file__).resolve().parents[1]
    / "custom_components" / "energy_management_system"
))

from ems_core.solar_accuracy import (  # noqa: E402
    RATIO_MIN_FORECAST_KWH, ForecastAccuracy, rest_of_day, window_ratio,
)

WINDOWS = (1, 2, 3, 4, 6)
WEIGHTS = (0.0, 0.25, 0.5, 0.75, 1.0)


def find_hourly(data):
    """The hourly records, wherever they are in a diagnostics download or a
    store file: the first ``forecast_hourly`` or ``hourly`` mapping found."""
    if isinstance(data, dict):
        for key in ("forecast_hourly", "hourly"):
            if isinstance(data.get(key), dict):
                return data[key]
        for value in data.values():
            found = find_hourly(value)
            if found is not None:
                return found
    elif isinstance(data, list):
        for value in data:
            found = find_hourly(value)
            if found is not None:
                return found
    return None


def typical_ratio(hourly: dict) -> float | None:
    """Produced ÷ forecast over every observed hour."""
    forecast_kwh, actual_kwh = 0.0, 0.0
    for hours in hourly.values():
        forecast, actual = rest_of_day(hours, 0)
        forecast_kwh += forecast
        actual_kwh += actual
    return actual_kwh / forecast_kwh if forecast_kwh > 0 else None


def backtest(hourly: dict, windows=WINDOWS, weights=WEIGHTS) -> dict:
    """Per (window, weight): the summed error of the predicted rest of the
    day as a share of what was produced, over every (day, hour) that had a
    ratio and a rest of the day worth predicting."""
    typical = typical_ratio(hourly)
    result = {"typical": typical, "days": len(hourly), "table": {}}
    if typical is None:
        return result
    for window in windows:
        samples = []
        for hours in hourly.values():
            for hour in range(24):
                ratio = window_ratio(hours, hour, window)
                forecast_kwh, actual_kwh = rest_of_day(hours, hour)
                if ratio is None or forecast_kwh < RATIO_MIN_FORECAST_KWH:
                    continue
                samples.append((ratio["ratio"], forecast_kwh, actual_kwh))
        produced = sum(actual for _, _, actual in samples)
        for weight in weights:
            off = sum(
                abs(forecast * (typical + weight * (ratio - typical)) - actual)
                for ratio, forecast, actual in samples
            )
            result["table"][(window, weight)] = {
                "samples": len(samples),
                "error": off / produced if produced > 0 else None,
            }
    return result


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    hourly = find_hourly(json.loads(pathlib.Path(argv[1]).read_text()))
    if hourly is None:
        print("No hourly forecast records in this file.")
        return 1
    hourly = ForecastAccuracy.from_dict({"hourly": hourly}).hourly
    result = backtest(hourly)
    if result["typical"] is None:
        print("Hours are recorded, but none was observed in full yet.")
        return 1
    print(f"{result['days']} days; produced ÷ forecast overall: {result['typical']:.2f}")
    print("Error of the predicted rest of the day, as a share of what was produced:")
    print("window   samples  " + "  ".join(f"w={weight:<4}" for weight in WEIGHTS))
    for window in WINDOWS:
        cells = [result["table"][(window, weight)] for weight in WEIGHTS]
        row = "  ".join(
            "   n/a" if cell["error"] is None else f"{cell['error']:6.1%}" for cell in cells
        )
        print(f"{window:>3} h   {cells[0]['samples']:>7}  {row}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
