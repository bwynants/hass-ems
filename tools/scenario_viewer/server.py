"""Scenario viewer: replay a recorded scenario, with or without a battery.

    python3 tools/scenario_viewer/server.py [--port 8765]

then open http://localhost:8765. Standard library only; the replay runs the
integration's own ``ems_core`` (see ``sim.py``), so a change to the battery
logic shows on the next reload.
"""
from __future__ import annotations

import argparse
import importlib
import json
import pathlib
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

_HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))

import sim  # noqa: E402

_LOCK = threading.Lock()


def _fresh_sim():
    """Import the core afresh: an edit to it shows on the next replay."""
    global sim
    for module in [m for m in sys.modules if m == "ems_core" or m.startswith("ems_core.")]:
        del sys.modules[module]
    sys.modules.pop("sim", None)
    sim = importlib.import_module("sim")


def _modes() -> list[str]:
    return list(sim.battery.modes_for(True, 0.0))


def _number(q: dict, key: str, default: float | None) -> float | None:
    raw = (q.get(key) or [""])[0].strip()
    if raw == "":
        return default
    return float(raw)


def replay(query: dict) -> dict:
    name = (query.get("name") or [""])[0]
    opts = None
    if (query.get("battery") or ["0"])[0] == "1":
        mode = (query.get("mode") or [sim.MODE_OFF_PEAK])[0]
        if mode not in _modes():
            raise ValueError(f"unknown mode {mode}")
        power_w = _number(query, "power_kw", 3.5) * 1000.0
        opts = sim.BatteryOptions(
            max_charge_w=power_w, max_discharge_w=power_w,
            capacity_kwh=_number(query, "capacity_kwh", 5.0),
            soc=_number(query, "soc", 100.0),
            mode=mode,
            priority=int(_number(query, "priority", 50)),
            offpeak_discharge=(
                (query.get("offpeak") or ["always"])[0]
                if (query.get("offpeak") or ["always"])[0] in ("never", "off") else "always"
            ),
            reserve_soc=_number(query, "reserve", sim.battery.DEFAULT_RESERVE_SOC),
            floor_soc=_number(query, "floor", sim.battery.DEFAULT_FLOOR_SOC),
            dual_tariff=(query.get("dual_tariff") or ["1"])[0] == "1",
        )
    return sim.replay_scenario(
        name, opts,
        hold_after_critical=(query.get("hold") or ["0"])[0] == "1",
        offset=_number(query, "offset", None),
    )


_TRANSLATIONS = sim._INTEGRATION / "translations"


def reason_names() -> dict:
    """The integration's own names for the reasons and modes, per language."""
    out = {}
    for path in sorted(_TRANSLATIONS.glob("*.json")):
        entity = json.loads(path.read_text()).get("entity", {})
        sensors, selects = entity.get("sensor", {}), entity.get("select", {})
        out[path.stem] = {
            kind: (sensors.get(f"{kind}_status") or {}).get("state", {})
            for kind in ("appliance", "battery")
        }
        out[path.stem]["battery_mode"] = (selects.get("battery_mode") or {}).get("state", {})
    return out


def scenarios() -> list[dict]:
    out = []
    for name in sim.scenario_names():
        records = sim.load(name)
        out.append(dict(
            name=name, cycles=len(records),
            start=records[0]["now"], end=records[-1]["now"],
            critical=any(r["kind"] == "critical" for r in records),
        ))
    return out


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: bytes, kind: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, data) -> None:
        self._send(status, json.dumps(data).encode(), "application/json")

    def do_GET(self):  # noqa: N802
        url = urlparse(self.path)
        try:
            if url.path in ("/", "/index.html"):
                self._send(200, (_HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
            elif url.path == "/api/scenarios":
                self._json(200, dict(scenarios=scenarios(), modes=_modes(), reasons=reason_names()))
            elif url.path == "/api/replay":
                with _LOCK:
                    _fresh_sim()
                    data = replay(parse_qs(url.query))
                self._json(200, data)
            else:
                self._json(404, dict(error="not found"))
        except FileNotFoundError as err:
            self._json(404, dict(error=f"no scenario {err}"))
        except ValueError as err:
            self._json(400, dict(error=str(err)))
        except Exception:  # noqa: BLE001 - shown in the page
            self._json(500, dict(error=traceback.format_exc()))

    def log_message(self, fmt, *args):  # quieter
        if "/api/replay" not in (args[0] if args else ""):
            super().log_message(fmt, *args)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"scenario viewer on http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
