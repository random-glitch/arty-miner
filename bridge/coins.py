"""The pool's SHA-256 coins and the numbers the ranking needs.

Every coin on blockforgepool.com is SHA-256, so the whole rig can be pointed
at any of them; only the wallet address and the stratum port change.

`diff` is a snapshot of the network difficulty (2026-11-22) used for coins we
are not currently connected to.  For the active coin the bridge uses the live
difficulty it derives from the pool's own job, which is always current.

Prices/rewards only feed the $/day column; the ranking itself is by *chance*
of a block, which needs the difficulty alone.
"""
from __future__ import annotations

import json
import os
import pathlib

COINS = [
    dict(sym="XEC", name="eCash", port=3394, prefix="ecash:",
         reward=3.125e6, price=4.98e-6, diff=6.19e9, verified=True,
         note="cheapest network of the majors"),
    dict(sym="BCH", name="Bitcoin Cash", port=3345, prefix="bitcoincash:",
         reward=3.125, price=194.23, diff=4.876e11, verified=True),
    dict(sym="BTC", name="Bitcoin", port=3501, prefix="",
         reward=3.125, price=58732.0, diff=1.348e14, verified=True,
         note="no low-diff port: the lowest is 32,768"),
    dict(sym="DGB", name="DigiByte", port=3364, prefix="D",
         reward=250, price=0.00253848, diff=5.08e8, verified=True,
         note="SHA-256 lane only (~30 PH/s vs 3.5 EH/s on BCH); reward decays "
              "~1.1%/month with no halving, and the lane's difficulty swings "
              "448-508M"),
    dict(sym="PPC", name="Peercoin", port=3414, prefix="P",
         reward=35, price=0.290091, diff=7.0e9, verified=True,
         note="PoW/PoS hybrid, ~8-13 PH/s; a 12.6 figure floating around is "
              "not the PoW difficulty"),
    dict(sym="BCH2", name="Bitcoin Cash II", port=3374, prefix="",
         reward=50, price=0.02, diff=8.0e8, verified=True,
         note="fixed 50 BCH2, 10-min blocks; very thin market (~$10k/day)"),
    dict(sym="BC2", name="BitcoinII", port=3384, prefix="",
         reward=50, price=0.056, diff=2.4e9, verified=True,
         note="independent chain, 10-min blocks, first halving at 210,000; "
              "the only real market is NonKYC (thin, ~$100k/day)"),
    dict(sym="CHTA", name="CheetahCoin", port=3334, prefix="",
         reward=450, price=None, diff=4.0e6, verified=False,
         note="easiest network by far (~150 TH/s, 2-min blocks) but there is no "
              "exchange to sell it on and the chain looks moribund - kept out "
              "of the ranking"),
]

BY_SYM = {c["sym"]: c for c in COINS}


def settings_path() -> pathlib.Path:
    return pathlib.Path(os.path.expanduser(
        os.environ.get("COINS_CONFIG", "~/.config/arty-miner/coins.json")))


def load(path: pathlib.Path | None = None) -> dict:
    p = path or settings_path()
    try:
        d = json.loads(p.read_text())
    except (OSError, ValueError):
        d = {}
    d.setdefault("addresses", {})
    d.setdefault("active", "")
    return d


def save(d: dict, path: pathlib.Path | None = None) -> None:
    p = path or settings_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(d, indent=2))


def ranking(total_hs: float, live_diff: float | None, active: str) -> list[dict]:
    """Every coin with its expected time to a block, best chance first.

    chance = hashrate / (difficulty * 2^32) per second, so a block turns up
    every difficulty*2^32/hashrate seconds on average.
    """
    out = []
    for c in COINS:
        diff = c["diff"]
        live = c["sym"] == active and live_diff
        if live:
            diff = live_diff
        row = dict(c)
        row["active"] = c["sym"] == active
        row["live"] = bool(live)
        row["eta_s"] = (diff * 2 ** 32 / total_hs) if (diff and total_hs) else None
        row["usd_day"] = (total_hs * 86400 * c["reward"] * c["price"]
                          / (diff * 2 ** 32)
                          if (diff and c["reward"] and c["price"]) else None)
        out.append(row)
    # verified coins first (by chance), then the ones we cannot check
    out.sort(key=lambda r: (not r.get("verified"), r["eta_s"] is None,
                            r["eta_s"] or 0))
    return out
