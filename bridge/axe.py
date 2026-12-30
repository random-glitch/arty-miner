"""ASIC miners (NerdQAxe / Bitaxe firmware): a row on the page, and the coin switch.

An Axe mines on its own pool connection, like a Jetson.  This thread reads
GET /api/system/info every POLL_S and fills one row in bridge.external.  The
row carries the coin the device is *really* on (from its stratum port), so one
left on another coin after a failed switch is shown but not counted in the
rig's total.

`repoint()` is the coin switch: PATCH /api/system with the new port and
address, then POST /api/system/restart.  The device keeps its pool host.
"""
from __future__ import annotations

import json
import os
import pathlib
import threading
import urllib.error
import urllib.request

from . import coins as coinsmod

POLL_S = 10
ENV = pathlib.Path(os.path.expanduser("~/.config/arty-miner/env"))


def from_env(path: pathlib.Path = ENV) -> list[tuple[str, str]]:
    """[(name, host)] from ASIC_MINERS=name:host,... in the bridge's env file."""
    if not path.is_file():
        return []
    for line in path.read_text().splitlines():
        k, _, v = line.partition("=")
        if k.strip() == "ASIC_MINERS":
            out = []
            for item in v.strip().strip("'\"").split(","):
                name, _, host = item.strip().partition(":")
                if name and host:
                    out.append((name, host))
            return out
    return []


def _req(host: str, path: str, method: str = "GET", body: dict | None = None,
         timeout: float = 8):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(f"http://{host}{path}", data=data, method=method,
                                 headers={"Content-Type": "application/json",
                                          "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    try:
        return json.loads(raw) if raw else {}
    except ValueError:
        return {"text": raw.decode(errors="replace")}


def summarise(info: dict) -> dict:
    """/api/system/info -> the row's numbers.

    hashRate* fields are GH/s.  The 10-minute average is the honest number, but
    it averages in the zeros from before a boot, so for the first 10 minutes
    (every coin switch reboots it) use the 1-minute one.
    """
    up = float(info.get("uptimeSeconds") or 0)
    key = ("hashRate_10m" if up >= 600 else
           "hashRate_1m" if up >= 60 else "hashRate")
    gh = float(info.get(key) or info.get("hashRate_1m")
               or info.get("hashRate") or 0.0)
    pools = (info.get("stratum") or {}).get("pools") or [{}]
    p0 = pools[0]
    port = int(info.get("stratumPort") or 0)
    url = str(info.get("stratumURL") or "")
    coin = None
    if "blockforge" in url:
        coin = next((c["sym"] for c in coinsmod.COINS if c["port"] == port), None)
    acc = int(info.get("sharesAccepted") or 0)
    rej = int(info.get("sharesRejected") or 0)
    temps = [t for t in (info.get("asicTemps") or []) if t]
    temp = max(temps) if temps else info.get("temp")
    return {
        "mh": gh * 1000.0,
        "shares": acc,
        "bad_digest": rej,                      # pool rejects, as for a Jetson
        "hits": acc + rej,
        "scanned": int(gh * 1e9 * float(info.get("uptimeSeconds") or 0)),
        "temp_c": round(temp) if temp else None,
        "coin": coin,
        "connected": bool(p0.get("connected", True)),
        "power_w": round(float(info.get("power") or 0), 1),
        "blocks": int(info.get("foundBlocks") or 0),
        "pool": f"{url}:{port}",
    }


def repoint(host: str, port: int, user: str) -> None:
    """Point one Axe at another of the pool's ports/addresses, then restart it."""
    _req(host, "/api/system", "PATCH", {"stratumPort": int(port),
                                        "stratumUser": user})
    info = _req(host, "/api/system/info")
    if int(info.get("stratumPort") or 0) != int(port) or info.get("stratumUser") != user:
        raise ValueError("settings did not stick")
    _req(host, "/api/system/restart", "POST", {})


class AxeWatcher(threading.Thread):
    def __init__(self, bridge, name: str, host: str, interval: float = POLL_S):
        super().__init__(name=f"axe-{name}", daemon=True)
        self.b, self.host, self.interval = bridge, host, interval
        self.state = {
            "name": name, "port": host, "serial": "asic",
            "mh": 0.0, "hits": 0, "shares": 0, "blocks": 0, "bad_digest": 0,
            "scanned": 0, "temp_c": None, "busy": False, "job_id": None,
            "nonce0": 0, "rolls": 0, "errors": 0, "duplicates": 0,
            "coin": None, "power_w": None,
        }
        with bridge.lock:
            bridge.external[name] = self.state

    def run(self):
        misses = 0
        while not self.b.stop.is_set():
            try:
                s = summarise(_req(self.host, "/api/system/info"))
                misses = 0
                with self.b.lock:
                    st = self.state
                    for k in ("mh", "shares", "bad_digest", "hits", "scanned",
                              "temp_c", "coin", "power_w", "blocks"):
                        st[k] = s[k]
                    st["busy"] = s["connected"]
                    st["job_id"] = s["pool"]
                    if not s["connected"]:
                        st["mh"] = 0.0
            except (OSError, ValueError, urllib.error.URLError) as exc:
                # a reboot (coin switch) takes ~20 s; only a run of misses is an error
                misses += 1
                with self.b.lock:
                    if misses == 3:
                        self.b.log(f"{self.state['name']}: Axe API: {exc}")
                        self.state["errors"] += 1
                    if misses >= 3:
                        self.state.update(mh=0.0, busy=False, temp_c=None)
            self.b.stop.wait(self.interval)
