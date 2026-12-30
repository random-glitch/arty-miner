"""Shows a rented Braiins Hashpower bid on the status page.  Read-only.

The rented hash mines on its own pool connection (BlockForge's rental port), so
the bridge never touches it: this thread only *reads* the bid from the Braiins
v2 API (GET /accounts, GET /spot/accounts/{id}/bids) and keeps the latest copy
for the page.  The API key lives in a mode-600 file, never in the repo or the
config env, and a missing file just means the card does not appear.
"""
from __future__ import annotations

import json
import math
import os
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime

API = "https://hashpower.braiins.com/v2"
SAT = 1e8
POLL_S = 30


def _ts(text: str) -> float:
    """RFC 3339 with nanoseconds -> epoch seconds (datetime wants microseconds)."""
    head, _, tail = text.partition(".")
    frac = "".join(ch for ch in tail if ch.isdigit())[:6]
    stamp = f"{head}.{frac or '0'}+00:00"
    return datetime.fromisoformat(stamp).timestamp()


def summarise(bid: dict, net_ph: float | None, now: float | None = None) -> dict:
    """One bid -> the few numbers the page shows.

    chance is P(at least one block) from the hash delivered so far:
    PH/s * seconds is petahashes; a block needs net_ph * 600 of them on average.
    The bid's own avg_speed_ph is the delivered average, so it is exact enough.
    """
    now = time.time() if now is None else now
    total = int(bid.get("amount_sat", 0))
    left = int(bid.get("amount_remaining_sat", total))
    started = _ts(bid["create_time"]) if bid.get("create_time") else now
    ph_s = float(bid.get("avg_speed_ph") or 0.0)
    worked = max(0.0, now - started)
    chance = None
    if net_ph and net_ph > 0:
        chance = 1.0 - math.exp(-(ph_s * worked) / (net_ph * 600.0))
    return {
        "bid_id": bid.get("bid_id", ""),
        "state": str(bid.get("state", "")).replace("BID_STATE_", "").lower(),
        "pause_reason": bid.get("pause_reason", ""),
        "worker": bid.get("destination", {}).get("worker", ""),
        "pool": bid.get("destination", {}).get("pool_url", ""),
        "price_btc_eh_day": int(bid.get("price_sat", 0)) / SAT,
        "speed_limit_ph": bid.get("speed_limit_ph"),
        "avg_speed_ph": round(ph_s, 4),
        "budget_btc": total / SAT,
        "spent_btc": (total - left) / SAT,
        "remaining_btc": left / SAT,
        "progress_pct": round(float(bid.get("progress_pct") or 0.0), 3),
        "running_s": round(worked),
        "chance_pct": None if chance is None else round(chance * 100, 3),
    }


def rented_ph(rental: dict | None) -> float:
    """PH/s being delivered right now by active bids (0 when none)."""
    if not rental:
        return 0.0
    return sum(b["avg_speed_ph"] for b in rental.get("bids", [])
               if b.get("state") == "active")


def bid_ends_s(b: dict) -> float | None:
    """Seconds until one active bid has no budget left, or None.

    Braiins charges the going rate, usually well under the price cap, so once
    enough has been spent to measure the burn rate we use that.  Before then
    (first minutes, spend still a handful of sats) fall back to the cap, which
    is the earliest the money could possibly run out.
    """
    if b.get("state") != "active" or b["avg_speed_ph"] <= 0:
        return None
    if b["spent_btc"] >= 1e-6 and b["running_s"] >= 300:
        per_s = b["spent_btc"] / b["running_s"]
    else:
        per_s = (b["avg_speed_ph"] / 1000.0) * b["price_btc_eh_day"] / 86400
    return b["remaining_btc"] / per_s if per_s > 0 else None


def rental_ends_s(rental: dict | None) -> float | None:
    """When the last active bid runs dry (None when nothing is active)."""
    if not rental:
        return None
    ends = [e for e in map(bid_ends_s, rental.get("bids", [])) if e is not None]
    return max(ends) if ends else None


class BraiinsWatcher(threading.Thread):
    def __init__(self, bridge, key_file: str, interval: float = POLL_S):
        super().__init__(name="braiins", daemon=True)
        self.b = bridge
        self.key_file = os.path.expanduser(key_file)
        self.interval = interval
        self.account = None
        with bridge.lock:
            bridge.rental = {"ok": False, "error": "starting", "bids": [],
                             "updated": 0}

    def _key(self) -> str:
        with open(self.key_file) as fh:
            return fh.readline().strip()

    def _get(self, path: str):
        req = urllib.request.Request(
            API + path, headers={"Authorization": f"Bearer {self._key()}",
                                 "Accept": "application/json",
                                 # the gateway 403s urllib's default agent
                                 "User-Agent": "curl/8.5.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.load(r)

    def _poll(self) -> list[dict]:
        if self.account is None:
            accts = self._get("/accounts").get("accounts", [])
            if not accts:
                raise ValueError("Braiins key reaches no account")
            self.account = accts[0]["account_id"]
        bids = self._get(f"/spot/accounts/{self.account}/bids"
                         "?current_only=false&page_size=5").get("bids", [])
        net_ph = None
        d = self.b.status().get("network_difficulty")
        if d:                                  # diff * 2^32 / 600 s, in PH/s
            net_ph = d * 2 ** 32 / 600.0 / 1e15
        return [summarise(x, net_ph) for x in bids]

    def run(self):
        while not self.b.stop.is_set():
            try:
                bids = self._poll()
                state = {"ok": True, "error": "", "bids": bids,
                         "updated": time.time()}
            except FileNotFoundError:
                state = {"ok": False, "error": "no key file", "bids": [],
                         "updated": time.time()}
            except (OSError, ValueError, urllib.error.URLError) as exc:
                # keep the last good bids on screen; only the error changes
                with self.b.lock:
                    prev = dict(self.b.rental)
                state = {**prev, "ok": False, "error": str(exc)[:120],
                         "updated": prev.get("updated", 0)}
            with self.b.lock:
                self.b.rental = state
            self.b.stop.wait(self.interval)
