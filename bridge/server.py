#!/usr/bin/env python3
"""arty-miner server: one stratum client, one worker per board.

    python3 -m bridge.server --config ~/.config/arty-miner/env
    python3 -m bridge.server --fake-pool          # self-test, no real pool

Each board gets its own extranonce2 value, so the two boards search disjoint
sets of headers even when they scan the same nonce range (different coinbase
=> different merkle root => different block-1 midstate).  That is what makes
two boards additive instead of duplicated.  If the pool offers no extranonce2
space, the fallback splits the nonce range in half instead.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import pathlib
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

from . import fpga, job as jobmod
from . import coins as coinsmod
from . import switchcoin
from .braiins import bid_ends_s, rented_ph, rental_ends_s
from .stratum import StratumClient

VERSION = "0.2.0"
# BCH block subsidy since the 2024 halving; next halving ~April 2028.
SUBSIDY_BCH = 3.125
POOL_FEE = 0.01                      # BlockForge solo fee


# --------------------------------------------------------------------- config
def load_config(path: str) -> dict:
    cfg = {}
    p = pathlib.Path(os.path.expanduser(path))
    if not p.is_file():
        return cfg
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        cfg[k.strip()] = v.strip().strip('"').strip("'")
    return cfg


def board_specs(cfg: dict) -> list[tuple[str, str]]:
    """[(name, serial-or-path)] from BOARDS, else every Digilent FTDI present."""
    raw = cfg.get("BOARDS", "").strip()
    if raw:
        out = []
        for item in raw.split(","):
            item = item.strip()
            if not item:
                continue
            name, _, where = item.partition(":")
            out.append((name.strip() or f"board{len(out)}", where.strip() or name.strip()))
        return out
    return [(f"board{i}", serial) for i, serial in enumerate(fpga.by_id_ports())]


def resolve_port(where: str) -> str:
    if "/" in where:
        return where
    ports = fpga.by_id_ports()
    if where in ports:
        return ports[where]
    # unplugged: keep the bridge (page, Jetsons, ASICs) up and let the worker
    # wait for the board on the path udev will give it when it comes back
    print(f"board {where!r} not plugged in (present: {sorted(ports)}); "
          f"waiting for it", file=sys.stderr)
    return fpga.by_id_path(where)


# --------------------------------------------------------------------- bridge
class Bridge:
    def __init__(self, cfg: dict, log=print):
        self.cfg = cfg
        self.log = log
        self.lock = threading.RLock()
        self.job: jobmod.Job | None = None
        self.job_seq = 0
        self.difficulty = None
        self.target = None
        self.connected_at = None
        self.started = time.time()
        self.stop = threading.Event()
        self.boards: dict[str, dict] = {}
        # miners that run their own stratum connection (a ccminer on a Jetson)
        # and are only *watched* here; kept apart from self.boards because the
        # FPGA extranonce2 striping counts len(self.boards)
        self.external: dict[str, dict] = {}
        # rented hash (Braiins bid) is shown on the page, never mined from here
        self.rental: dict | None = None
        self.client = StratumClient(
            host=cfg.get("POOL_HOST", "bch.solopool.org"),
            port=int(cfg.get("POOL_PORT", "3333")),
            user=cfg.get("POOL_USER", cfg.get("BCH_WALLET", "")),
            password=cfg.get("POOL_PASS", "x"),
            log=log,
            on_job=self.on_job,
            on_difficulty=self.on_difficulty,
            on_extranonce=self.on_extranonce,
            on_connected=self.on_connected,
            suggest_diff=cfg.get("SUGGEST_DIFF") or None,
        )
        self.submitted = collections.Counter()
        # (job, en2, nonce) already sent: a worker that reopens its port
        # restarts the job at nonce 0 with the same en2/ntime, so it can
        # re-find a nonce it already submitted.  The pool calls that a
        # duplicate; skip it here instead.
        self._sent = collections.OrderedDict()

    # ---- callbacks from the stratum thread
    def on_connected(self):
        self.connected_at = time.time()
        self.log("stratum: authorized")

    def on_difficulty(self, diff):
        with self.lock:
            self.difficulty = diff
            self.target = jobmod.target_from_diff(diff)

    def on_extranonce(self, en1, size):
        with self.lock:
            self.log(f"pool extranonce changed (size {size}); forcing new jobs")

    def on_job(self, job: jobmod.Job):
        with self.lock:
            self.job = job
            self.job_seq += 1
            if self.difficulty is None:      # pool may send notify first
                self.difficulty = self.cfg.get("DEFAULT_DIFF", 1)
                self.target = jobmod.target_from_diff(self.difficulty)

    # ---- recovery: a board that stops answering may have lost its bitstream
    # (SRAM config dies with the power).  Reload it rather than retrying forever.
    def reflash(self, name: str, serial: str) -> bool:
        board = {"arty": "arty", "basys3": "basys3"}.get(name.lower())
        bit = pathlib.Path(os.path.expanduser(
            self.cfg.get("BITSTREAM_DIR", "~/.local/share/arty-miner"))) / f"{name}.bit"
        if board is None or not bit.is_file():
            return False
        ofl = self.cfg.get("OPENFPGALOADER", "openFPGALoader")
        cmd = [ofl, f"-b{board}", "--usb-serial-num", serial, str(bit)]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.log(f"{name}: reflash failed to run: {exc}")
            return False
        ok = r.returncode == 0 and "done 1" in (r.stdout + r.stderr)
        self.log(f"{name}: reflashed {'OK' if ok else 'FAILED'} ({bit.name})")
        return ok

    # ---- shares
    def submit_share(self, board: dict, job: jobmod.Job, en2: bytes,
                     ntime: bytes, nonce: int, fpga_digest: bytes):
        header = job.header(en2, ntime, nonce)
        digest = jobmod.dsha(header)
        if digest != fpga_digest:
            self.log(f"ERROR {board['name']}: FPGA digest != host digest for "
                     f"nonce {nonce:#010x} job {job.job_id} - not submitting")
            board["bad_digest"] += 1
            return
        hashnum = int.from_bytes(digest[::-1], "big")
        if self.target is None or hashnum > self.target:
            board["bad_digest"] += 1
            self.log(f"{board['name']}: hit {nonce:#010x} is above the share "
                     f"target (difficulty changed?) - not submitting")
            return
        block = job.block_target()
        if hashnum <= block:
            self.log(f"*** BLOCK CANDIDATE from {board['name']}: nonce {nonce:#010x} "
                     f"hash {digest[::-1].hex()} ***")
            board["blocks"] += 1
        # achieved difficulty next to the one we think the pool wants: a share
        # rejected as "low difficulty" while comfortably above it means our
        # header, not our target, differs from the pool's
        achieved = jobmod.DIFF1 / hashnum if hashnum else float("inf")
        board["last_diff"] = achieved
        self.log(f"{board['name']}: share nonce={nonce:#010x} en2={en2.hex()} "
                 f"ntime={ntime:08x} achieved_diff={achieved:.5f} "
                 f"target_diff={self.difficulty}")
        key = (job.job_id, en2.hex(), int(nonce))
        if key in self._sent:
            self.log(f"{board['name']}: skipping duplicate (job {job.job_id} "
                     f"nonce {nonce:#010x} was already submitted)")
            board["duplicates"] += 1
            return
        self._sent[key] = True
        while len(self._sent) > 4096:          # bounded
            self._sent.popitem(last=False)
        params = job.share_params(self.client.user, en2, ntime, nonce)
        self.client.submit(params, job.job_id, nonce)
        board["shares"] += 1
        self.submitted[job.job_id] += 1

    # ---- status
    def status(self) -> dict:
        with self.lock:
            now = time.time()
            rig_coin = next((c["sym"] for c in coinsmod.COINS
                             if c["port"] == self.client.port), None)
            boards = []
            for b in list(self.boards.values()) + list(self.external.values()):
                # an ASIC reports the coin it is really on; one left on
                # another coin (a failed switch) is shown but not counted
                on = b.get("coin")
                boards.append({
                    "name": b["name"], "port": b["port"], "serial": b["serial"],
                    "mh": round(b["mh"], 3), "hits": b["hits"], "shares": b["shares"],
                    "blocks": b["blocks"], "bad_digest": b["bad_digest"],
                    "scanned": b["scanned"], "temp_c": b["temp_c"],
                    "duplicates": b["duplicates"],
                    "busy": b["busy"], "job": b["job_id"], "nonce": b["nonce0"],
                    "en2": b.get("en2", ""), "reflashes": b.get("reflashes", 0),
                    "rolls": b["rolls"], "errors": b["errors"],
                    "coin": on, "power_w": b.get("power_w"),
                    "counted": on is None or rig_coin is None or on == rig_coin,
                })
            total_mh = sum(b["mh"] for b in boards if b["counted"])
            # solo mining: shares pay nothing; only a block does.  Network
            # difficulty comes from the job's nbits, so the expected time to a
            # block is exact without asking anyone: diff*2^32 / hashrate.
            blocks = sum(b["blocks"] for b in boards)
            ndiff = eta = None
            if self.job is not None:
                tgt = self.job.block_target()
                if tgt:
                    ndiff = jobmod.DIFF1 / tgt
                    if total_mh > 0:
                        eta = ndiff * 2 ** 32 / (total_mh * 1e6)
            # solo mining: shares pay nothing, only a block does.  The payout
            # follows whichever coin we are actually connected to (its stratum
            # port is the ground truth), not merely the one selected on the page.
            saved = coinsmod.load()
            coin = (next((c for c in coinsmod.COINS
                          if c["port"] == self.client.port), None)
                    or coinsmod.BY_SYM.get(saved.get("active", ""), {}))
            sym = coin.get("sym", "BCH")
            subsidy = coin.get("reward") or SUBSIDY_BCH
            # rented hash points at BlockForge's BCH solo port, so it only
            # counts while the rig itself is mining BCH
            rent_ph = 0.0
            rent_end = None
            if sym == "BCH":
                rent_ph = rented_ph(self.rental)
                rent_end = rental_ends_s(self.rental)
            eta_with = None
            if ndiff is not None and (total_mh > 0 or rent_ph > 0):
                eta_with = ndiff * 2 ** 32 / (total_mh * 1e6 + rent_ph * 1e15)
            return {
                "version": VERSION, "uptime_s": round(now - self.started, 1),
                "network_difficulty": None if ndiff is None else round(ndiff),
                "expected_block_s": None if eta is None else round(eta),
                "rented_ph": round(rent_ph, 4),
                "rental_ends_s": None if rent_end is None else round(rent_end),
                "expected_block_with_rental_s":
                    None if eta_with is None else round(eta_with),
                "blocks": blocks,
                "subsidy_bch": subsidy, "coin": sym,
                "bch_earned": round(blocks * subsidy * (1 - POOL_FEE), 8),
                "pool": f"{self.client.host}:{self.client.port}",
                "connected": self.client.connected,
                "job": self.job.job_id if self.job else None,
                "difficulty": self.difficulty,
                "target": f"{self.target:064x}" if self.target else None,
                "extranonce1": self.client.extranonce1.hex(),
                "extranonce2_size": self.client.extranonce2_size,
                "pool_counters": dict(self.client.counters),
                "total_mh": round(total_mh, 3),
                "boards": boards,
                "rental": self.rental,
            }


class BoardWorker(threading.Thread):
    """Owns one serial port and keeps its board fed with the current job."""

    def __init__(self, bridge: Bridge, name: str, port: str, index: int,
                 serial: str = "", roll_seconds: float = 45.0):
        super().__init__(name=f"board-{name}", daemon=True)
        self.b = bridge
        self.port = port
        self.index = index
        self.roll_seconds = float(roll_seconds)
        self.link = fpga.FpgaLink(port, log=bridge.log)
        self.state = {
            "name": name, "port": port, "serial": serial,
            "mh": 0.0, "hits": 0, "shares": 0, "blocks": 0, "bad_digest": 0,
            "scanned": 0, "temp_c": None, "busy": False, "job_id": None,
            "nonce0": 0, "rolls": 0, "errors": 0, "duplicates": 0,
        }
        with bridge.lock:
            bridge.boards[name] = self.state
        self._job_seq = -1
        self._job = None
        self._en2 = b""
        self._ntime = 0                 # unix time, as a number
        self._nonce0 = 0
        self._roll_count = 0
        self._roll_at = 0.0
        self._await = None            # (nonce0, deadline)
        self._noack = 0              # consecutive ACK timeouts
        self._last_reflash = 0.0
        self._cum = 0                 # cumulative nonces scanned
        self._last_scanned = None
        self._hist = collections.deque()   # (t, cum) for MH/s

    # ------------------------------------------------------------------ run
    def run(self):
        self.b.log(f"{self.state['name']}: using {self.port}")
        missing = False
        while not self.b.stop.is_set():
            if not self.link.is_open and not os.path.exists(self.port):
                # unplugged: one log line, not a traceback a second
                if not missing:
                    self.b.log(f"{self.state['name']}: {self.port} is gone "
                               f"(unplugged?); waiting for it")
                    missing = True
                    with self.b.lock:
                        self.state.update(mh=0.0, busy=False)
                self.b.stop.wait(5)
                continue
            if missing:
                self.b.log(f"{self.state['name']}: {self.port} is back")
                missing = False
            try:
                if not self.link.is_open:
                    self.link.open()
                    self._job_seq = -1
                    self._await = None
                self._tick()
            except fpga.LinkError as exc:
                self.state["errors"] += 1
                self.b.log(f"{self.state['name']}: {exc} (reopening)")
                time.sleep(1.0)
                try:
                    self.link.open()
                except Exception as exc2:          # noqa: BLE001
                    self.b.log(f"{self.state['name']}: reopen failed: {exc2}")
                    time.sleep(3.0)
            except Exception as exc:               # noqa: BLE001 - keep the board alive
                self.state["errors"] += 1
                self.b.log(f"{self.state['name']}: unexpected {type(exc).__name__}: {exc}")
                import traceback
                self.b.log(traceback.format_exc().rstrip())
                time.sleep(1.0)

    # ----------------------------------------------------------------- tick
    def _tick(self):
        now = time.monotonic()
        with self.b.lock:
            job, target = self.b.job, self.b.target
            seq = self.b.job_seq
        if job is None or target is None:
            time.sleep(0.2)
            return

        # a new pool job, or our roll timer -> build a fresh scan
        if seq != self._job_seq:
            self._start_job(job, target, seq, reason="pool job")
        elif now >= self._roll_at:
            self._roll(job, target)

        # ACK watchdog
        if self._await is not None and now > self._await[1]:
            self.b.log(f"{self.state['name']}: no ACK for nonce {self._await[0]:#010x}")
            self._await = None
            self.state["errors"] += 1
            self._noack += 1
            # three silent jobs in a row = the FPGA is very likely unconfigured
            if self._noack >= 3 and time.monotonic() - self._last_reflash > 60:
                self._last_reflash = time.monotonic()
                if self.b.reflash(self.state["name"], self.state["serial"]):
                    self.state["reflashes"] = self.state.get("reflashes", 0) + 1
                    self._noack = 0
                    self.link.open()
            raise fpga.LinkError("ack timeout")

        for op, pay in self.link.poll(now + 0.2):
            if op == fpga.P.OP_ACK:
                n0 = int.from_bytes(pay[:4], "little")
                if self._await and n0 == self._await[0]:
                    self._await = None
                    self._noack = 0
            elif op == fpga.P.OP_STAT:
                self._on_stat(fpga.decode_stat(pay))
            elif op == fpga.P.OP_HIT:
                nonce, digest, scanned = fpga.decode_hit(pay)
                self._on_hit(job, target, nonce, digest, scanned)

    # ------------------------------------------------------------- job build
    def _en2_for(self, idx: int) -> bytes:
        size = self.b.client.extranonce2_size
        if size == 0:
            return b""
        value = (self.index + idx * max(1, len(self.b.boards))) & ((1 << (8 * size)) - 1)
        return value.to_bytes(size, "big")

    def _start_job(self, job, target, seq, reason=""):
        self._job = job
        self._job_seq = seq
        self._en2 = self._en2_for(self._roll_count)
        self._ntime = job.ntime
        # no extranonce2 space at all: split the nonce range instead, so the
        # boards still search disjoint headers
        self._nonce0 = (self.index << 31) if len(self._en2) == 0 else 0
        self._send(job, target, reason)

    def _roll(self, job, target):
        self._roll_count += 1
        self._en2 = self._en2_for(self._roll_count)
        self._ntime += 1                           # stay inside the pool's window
        self._nonce0 = (self.index << 31) if len(self._en2) == 0 else 0
        self.state["rolls"] += 1
        self._send(job, target, "roll")

    def _send(self, job, target, reason=""):
        mid, tail = job.midstate_tail(self._en2, self._ntime)
        self.link.send_job(mid, tail, self._nonce0, target)
        self._await = (self._nonce0, time.monotonic() + 0.5)
        self._roll_at = time.monotonic() + self.roll_seconds
        self.state.update(job_id=job.job_id, nonce0=self._nonce0, busy=True,
                          en2=self._en2.hex())
        # do NOT clear _last_scanned here: the first STAT after a new job sees
        # scanned < _last_scanned and folds the finished run into the
        # cumulative total.  Clearing it dropped that run and made the rate
        # read 0 after every hit and every roll.
        if reason != "roll":
            self.b.log(f"{self.state['name']}: job {job.job_id} en2={self._en2.hex()} "
                       f"ntime={self._ntime:08x} nonce0={self._nonce0:#010x} ({reason})")

    # -------------------------------------------------------------- replies
    def _on_stat(self, st):
        self.state["scanned"] = st["scanned"]
        self.state["temp_c"] = st["temp_c"]
        self.state["busy"] = st["busy"]
        # scanned restarts at every job, so fold the finished run into a
        # cumulative total before sampling (a board that hits often resets it
        # every few seconds, and the early-return version reported 0 MH/s)
        if self._last_scanned is not None and st["scanned"] < self._last_scanned:
            self._cum += self._last_scanned
        self._last_scanned = st["scanned"]
        now = time.monotonic()
        self._hist.append((now, self._cum + st["scanned"]))
        while self._hist and now - self._hist[0][0] > 10.0:
            self._hist.popleft()
        if len(self._hist) >= 2:
            t0, c0 = self._hist[0]
            t1, c1 = self._hist[-1]
            if t1 > t0:
                self.state["mh"] = max(0.0, (c1 - c0) / (t1 - t0) / 1e6)

    def _on_hit(self, job, target, nonce, digest, scanned):
        self.state["hits"] += 1
        self.b.log(f"{self.state['name']}: HIT nonce={nonce:#010x} "
                   f"scanned={scanned} job={job.job_id}")
        self.b.submit_share(self.state, job, self._en2, self._ntime, nonce, digest)
        # the FPGA stops on a hit: resume just past it, same job
        self._nonce0 = (nonce + 1) & 0xFFFFFFFF
        self._send(job, target, "hit+1")


class CcminerWatcher(threading.Thread):
    """Shows a ccminer (its own pool connection) as one more row.

    ccminer's API is a one-line text protocol on TCP 4068: send "summary" (or
    "threads"), read until '|'.  Fields are KEY=VALUE joined by ';'.  Hashrate
    is KHS (kilohash/s).  The miner mines on its own; nothing is sent to it.
    """

    def __init__(self, bridge: Bridge, name: str, host: str, port: int = 4068):
        super().__init__(name=f"ext-{name}", daemon=True)
        self.b, self.host, self.port = bridge, host, port
        self.state = {
            "name": name, "port": f"{host}:{port}", "serial": "gpu",
            "mh": 0.0, "hits": 0, "shares": 0, "blocks": 0, "bad_digest": 0,
            "scanned": 0, "temp_c": None, "busy": False, "job_id": None,
            "nonce0": 0, "rolls": 0, "errors": 0, "duplicates": 0,
        }
        with bridge.lock:
            bridge.external[name] = self.state

    @staticmethod
    def _reply(s, cmd: str) -> dict:
        s.sendall(cmd.encode())
        buf = b""
        while not buf.endswith(b"|") and not buf.endswith(b"\x00"):
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
        text = buf.decode(errors="replace").strip("\x00| \n")
        return dict(kv.split("=", 1) for kv in text.split(";") if "=" in kv)

    def _poll(self) -> tuple[dict, dict]:
        # both queries on ONE connection: ccminer's API takes a single client
        # at a time, so a second connect while it serves the first can hang
        import socket
        with socket.create_connection((self.host, self.port), timeout=6) as s:
            s.settimeout(6)
            return self._reply(s, "summary"), self._reply(s, "threads")

    def run(self):
        misses = 0
        while not self.b.stop.is_set():
            try:
                s, t = self._poll()
                misses = 0
                with self.b.lock:
                    st = self.state
                    st["mh"] = float(s.get("KHS", 0)) / 1000.0
                    st["shares"] = int(s.get("ACC", 0))
                    st["bad_digest"] = int(s.get("REJ", 0))   # pool rejects
                    st["hits"] = st["shares"] + st["bad_digest"]
                    st["scanned"] = int(float(s.get("KHS", 0)) * 1000
                                        * float(s.get("UPTIME", 0)))
                    temp = t.get("TEMP")
                    # Tegra has no NVML sensor: ccminer reports 0 there
                    st["temp_c"] = round(float(temp)) if temp and float(temp) > 0 else None
                    st["busy"] = True
                    st["job_id"] = s.get("ALGO", "sha256d")
                    # cpuminer-opt speaks the same API; label its row honestly
                    st["serial"] = "cpu" if s.get("NAME", "").startswith("cpuminer") else "gpu"
            except (OSError, ValueError) as exc:
                # one slow poll is normal (the API is single-threaded and the
                # miner may be busy); only a run of them is an error
                misses += 1
                with self.b.lock:
                    if misses == 3:
                        self.b.log(f"{self.state['name']}: ccminer API: {exc}")
                        self.state["errors"] += 1
                    if misses >= 3:
                        self.state.update(mh=0.0, busy=False, temp_c=None)
            self.b.stop.wait(5)


def _hm(text: str) -> int:
    """'10:00' -> 600 minutes.  Bad input -> 0."""
    try:
        h, m = text.split(":")[:2]
        return max(0, min(1439, int(h) * 60 + int(m)))
    except (ValueError, AttributeError):
        return 0


def in_window(now_min: int, start_min: int, end_min: int) -> bool:
    """Daily window; start > end means it wraps past midnight.  Equal = all day."""
    if start_min == end_min:
        return True
    if start_min < end_min:
        return start_min <= now_min < end_min
    return now_min >= start_min or now_min < end_min


class LocalGpuMiner(threading.Thread):
    """Runs ccminer on THIS desktop (RTX 4070 + 3060) inside a daily window.

    Two controls, both on the status page: a master on/off and a daily time
    window.  The miner runs only when the master is on AND the clock is inside
    the window, so flipping the switch outside the window shows "waiting" and
    does nothing until the window opens.
    """

    DEFAULTS = {"enabled": False, "start": "10:00", "end": "14:00",
                "devices": "0,1", "intensity": 25}

    def __init__(self, bridge: Bridge, settings: str, miner_cfg: str,
                 binary: str, log=print):
        super().__init__(name="local-gpu", daemon=True)
        self.b, self.log = bridge, log
        self.settings_path = pathlib.Path(os.path.expanduser(settings))
        self.miner_cfg = os.path.expanduser(miner_cfg)
        self.binary = os.path.expanduser(binary)
        self.logfile = pathlib.Path(os.path.expanduser(
            "~/.cache/arty-miner/gpu-ccminer.log"))
        self.cfg = dict(self.DEFAULTS)
        self.cfg.update(self._load())
        self.proc: subprocess.Popen | None = None
        self.reason = "off"

    # ---- settings
    def _load(self) -> dict:
        try:
            return json.loads(self.settings_path.read_text())
        except (OSError, ValueError):
            return {}

    def save(self, **changes) -> dict:
        for k, v in changes.items():
            if k in ("enabled",):
                self.cfg[k] = v in (True, "on", "true", "1", 1)
            elif k in ("start", "end"):
                self.cfg[k] = v
            elif k in ("devices",):
                self.cfg[k] = str(v)
        try:
            self.settings_path.parent.mkdir(parents=True, exist_ok=True)
            self.settings_path.write_text(json.dumps(self.cfg, indent=2))
        except OSError as exc:
            self.log(f"gpu: cannot save settings: {exc}")
        return self.cfg

    def state(self) -> dict:
        start, end = _hm(self.cfg["start"]), _hm(self.cfg["end"])
        now = time.localtime()
        win = in_window(now.tm_hour * 60 + now.tm_min, start, end)
        if self._alive():
            reason = "running"
        elif not self.cfg["enabled"]:
            reason = "off"
        elif not win:
            reason = f"waiting for {self.cfg['start']}"
        elif not (os.path.isfile(self.binary) and os.access(self.binary, os.X_OK)):
            reason = "ccminer not built"
        elif not os.path.isfile(self.miner_cfg):
            reason = "no pool config"
        else:
            reason = self.reason if self.reason not in ("off", "restarting") else "starting"
        return {
            "enabled": bool(self.cfg["enabled"]),
            "start": self.cfg["start"], "end": self.cfg["end"],
            "in_window": win,
            "running": self._alive(),
            "reason": reason,
            "settings": self.cfg,
        }

    # ---- process
    def _alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _start(self) -> bool:
        if not (os.path.isfile(self.binary) and os.access(self.binary, os.X_OK)):
            self.reason = "ccminer not built"
            return False
        if not os.path.isfile(self.miner_cfg):
            self.reason = "no pool config"
            return False
        self.logfile.parent.mkdir(parents=True, exist_ok=True)
        out = open(self.logfile, "ab")
        try:
            self.proc = subprocess.Popen(
                [self.binary, "-c", self.miner_cfg],
                cwd=os.path.dirname(self.binary) or "/",
                stdout=out, stderr=subprocess.STDOUT)
        except OSError as exc:
            out.close()
            self.reason = f"start failed: {exc}"
            self.log(f"gpu: {self.reason}")
            return False
        self.reason = "running"
        self.log(f"gpu: ccminer started (pid {self.proc.pid})")
        return True

    def _stop(self, why: str):
        if self.proc is None:
            return
        try:
            self.proc.terminate()
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        except OSError:
            pass
        self.proc = None
        self.reason = why
        self.log(f"gpu: ccminer stopped ({why})")

    def run(self):
        while not self.b.stop.is_set():
            st = self.state()
            if st["enabled"] and st["in_window"]:
                if not self._alive():
                    self._start()
            else:
                if self._alive():
                    self._stop("off" if not st["enabled"] else "outside window")
            if self.proc is not None and not self._alive():
                # crashed: ccminer has its own restart, so let the loop retry
                self.proc = None
                self.reason = "restarting"
            self.b.stop.wait(5)
        self._stop("shutting down")


# ---------------------------------------------------------------------- http
def fmt_eta(sec):
    """Expected time to a block, in the units that actually read."""
    if sec is None:
        return "-"
    if sec < 120:
        return f"{sec:.0f} s"
    if sec < 7200:
        return f"{sec/60:.1f} min"
    if sec < 172800:
        return f"{sec/3600:.1f} h"
    if sec < 365.25 * 86400:
        return f"{sec/86400:.1f} days"
    years = sec / (365.25 * 86400)
    if years < 1e6:
        return f"~{years:,.0f} years"
    return f"~{years:.2e} years"


def render_rental(r: dict | None) -> str:
    """Card for the rented Braiins bid; empty when no key file is configured."""
    if not r or (r.get("error") == "no key file"):
        return ""
    err = (f" &middot; <span class=warn>Braiins: {r['error']}</span>"
           if r.get("error") else "")
    if not r["bids"]:
        return (f"<div class=cardgpu><b>Rented hash</b> &middot; Braiins"
                f" &middot; no bids{err}</div>")
    out = ""
    for x in r["bids"]:
        live = x["state"] in ("active", "created", "paused")
        if x["state"] == "active":
            st = "<span class=ok>delivering</span>"
        elif live:
            st = f"<span class=warn>{x['state']} {x['pause_reason']}</span>"
        else:
            st = f"<span class=sub>{x['state']}</span>"
        chance = "-" if x["chance_pct"] is None else f"{x['chance_pct']:.2f} %"
        e = bid_ends_s(x)
        ends_txt = "" if e is None else f" &middot; BTC runs out in <b>{fmt_eta(e)}</b>"
        out += (f"<div class=cardgpu><b>Rented hash</b> &middot; Braiins"
                f" &rarr; {x['pool'].replace('stratum+tcp://', '')}"
                f" &middot; {st}{err}<br>"
                f"<span class=big>{x['avg_speed_ph']:.3f} PH/s</span>"
                f" <span class=sub>limit {x['speed_limit_ph']} PH/s"
                f" &middot; max {x['price_btc_eh_day']:.4f} BTC/EH/day</span><br>"
                f"spent {x['spent_btc']:.6f} of {x['budget_btc']:.6f} BTC"
                f" ({x['progress_pct']:.1f} %) &middot; "
                f"running {fmt_eta(x['running_s'])}"
                f"{ends_txt} &middot; "
                f"chance of a block so far <b>{chance}</b><br>"
                f"<span class=sub>worker {x['worker']} &middot; "
                f"bid {x['bid_id']}</span></div>")
    return out


def fmt_hs(mh: float) -> str:
    """MH/s in the unit that reads: an FPGA is 2 MH/s, an ASIC 6 TH/s."""
    for unit, div in (("TH/s", 1e6), ("GH/s", 1e3)):
        if mh >= div:
            return f"{mh/div:.2f} {unit}"
    return f"{mh:.3f} MH/s"


def render_html(d: dict) -> str:
    rows = ""
    for b in d["boards"]:
        temp = "-" if b["temp_c"] is None else f"{b['temp_c']} C"
        if b["serial"] == "asic":
            note = f"{b.get('coin') or '?'}"
            if b.get("power_w"):
                note += f" &middot; {b['power_w']:.0f} W"
            if not b.get("counted", True):
                note = f"<span class=bad>on {b.get('coin') or '?'}, not the rig's coin</span>"
            job = note
        else:
            job = b['job'] or '-'
        rows += (f"<tr><td>{b['name']}</td><td class='n'>{fmt_hs(b['mh'])}</td>"
                 f"<td class='n'>{b['scanned']:,}</td><td class='n'>{b['hits']}</td>"
                 f"<td class='n'>{b['shares']}</td><td class='n'>{b['bad_digest']}</td>"
                 f"<td class='n'>{temp}</td><td>{job}</td>"
                 f"<td class='n'>{b['errors']}</td></tr>")
    c = d["pool_counters"]
    up = int(d["uptime_s"])
    subs = d.get("subsidy_bch") or SUBSIDY_BCH
    subs_txt = f"{subs:,.0f}" if subs >= 1000 else f"{subs:g}"
    earned_txt = (f"{d['bch_earned']:,.2f}" if subs >= 1000
                  else f"{d['bch_earned']:,.4f}" if subs >= 10
                  else f"{d['bch_earned']:,.8f}")
    # each GPU miner submits on its own pool connection, so the bridge's
    # counters miss it; the pool's view of the rig is the sum
    gpus = [b for b in d["boards"] if b["serial"] in ("gpu", "cpu", "asic")]
    tot_acc = c["accepted"] + sum(b["shares"] for b in gpus)
    tot_rej = c["rejected"] + sum(b["bad_digest"] for b in gpus)
    g = d.get("gpu")
    if g:
        if g["running"]:
            gstate = "<span class=ok>mining</span>"
        elif not g["enabled"]:
            gstate = "<span class=bad>off</span>"
        elif not g["in_window"]:
            gstate = f"<span class=warn>waiting for {g['start']}</span>"
        else:
            gstate = f"<span class=warn>{g['reason']}</span>"
        panel = f"""
<div class=cardgpu>
 <b>Desktop GPUs</b> &middot; RTX 4070 + 3060 &middot; {gstate}
 <form method=post action=/gpu class=ctl>
  <input type=hidden name=toggle value=1>
  <button type=submit>{'Stop' if g['enabled'] else 'Start'} mine</button>
 </form>
 <form method=post action=/gpu class=ctl>
  <label><input type=checkbox name=enabled {'checked' if g['enabled'] else ''}>
   enabled</label>
  <label>from <input type=time name=start value="{g['start']}"></label>
  <label>to <input type=time name=end value="{g['end']}"></label>
  <button type=submit>Save window</button>
 </form>
</div>"""
    else:
        panel = ""
    rent_cell = ""
    if d.get("rented_ph"):
        rent_cell = (f"<td class='n'>"
                     f"{fmt_eta(d['expected_block_with_rental_s'])}</td>")
    return f"""<!doctype html><html><head><meta charset=utf-8>
<meta http-equiv=refresh content=5><title>arty-miner</title>
<style>
 body{{font:14px/1.45 system-ui,sans-serif;margin:2rem;background:#111;color:#eee}}
 h1{{font-size:1.15rem;margin:0 0 .2rem}} .sub{{color:#888;margin-bottom:1.2rem}}
 table{{border-collapse:collapse;margin:.4rem 0 1.2rem}}
 th,td{{padding:.35rem .7rem;border-bottom:1px solid #2a2a2a;text-align:left}}
 th{{color:#8ab4f8;font-weight:600;font-size:.8rem;text-transform:uppercase}}
 td.n{{text-align:right;font-variant-numeric:tabular-nums}}
 .big{{font-size:1.9rem;font-weight:600}}
 .ok{{color:#6ee7a8}} .bad{{color:#ff6b6b}} .warn{{color:#f3c969}}
 .cardgpu{{border:1px solid #2a2a2a;border-radius:6px;padding:.7rem .9rem;
   margin:.2rem 0 1.2rem;max-width:640px}}
 .cardgpu form.ctl{{display:inline-block;margin:.5rem .8rem 0 0}}
 .cardgpu input[type=time]{{background:#1b1b1b;color:#eee;border:1px solid #333;
   border-radius:4px;padding:.1rem .3rem}}
 .cardgpu button{{background:#1f6feb;color:#fff;border:0;border-radius:4px;
   padding:.25rem .7rem;cursor:pointer}}
</style></head><body>
<div class=sub><b>status</b> &middot; <a href=/config style=color:#8ab4f8>config</a></div>
<h1>arty-miner</h1>
<div class=sub>{d['pool']} &middot; up {up//3600}h{up%3600//60:02d}m &middot;
 {'<span class=ok>connected</span>' if d['connected'] else '<span class=bad>disconnected</span>'}
 &middot; difficulty {d['difficulty']} &middot; job {d['job'] or '-'}</div>
<div class=big>{fmt_hs(d['total_mh'])}</div>
<div class=sub>accepted by the pool <b class=ok>{tot_acc}</b> &middot;
 rejected <b class=bad>{tot_rej}</b> &middot; every miner counted</div>
<div class=sub>network difficulty {(f"{d['network_difficulty']:,}" if d['network_difficulty'] else '-')}
 &middot; a block pays {subs_txt} {d.get('coin','BCH')} less the pool fee
 &middot; shares pay nothing, only a block does</div>
{panel}
{render_rental(d.get('rental'))}
<table><tr><th>board</th><th>hashrate</th><th>scanned</th><th>hits</th><th>shares</th>
<th>bad</th><th>temp</th><th>job</th><th>errs</th></tr>{rows}</table>
<table><tr><th>{d.get('coin','BCH')} earned</th><th>blocks found</th><th>expected block</th>{'<th>with rented hash</th>' if d.get('rented_ph') else ''}</tr>
<tr><td class='n'>{earned_txt}</td><td class='n'>{d['blocks']}</td>
<td class='n'>{fmt_eta(d['expected_block_s'])}</td>{rent_cell}</tr></table>
<div class=sub>JSON: <a href=/status style=color:#8ab4f8>/status</a> &middot; refreshes every 5 s</div>
</body></html>"""


def render_config(d: dict) -> str:
    """Address entry per coin, ranked by chance of a block for this rig."""
    saved = coinsmod.load()
    g = d.get("gpu") or {}
    hs = d["total_mh"] * 1e6
    # the desktop GPUs are outside their window most of the day; rank against
    # what the rig does when they are on, not an unusually quiet moment
    if g and not g.get("running"):
        hs += 4400e6
    rows = coinsmod.ranking(hs, d.get("network_difficulty"), saved.get("active", ""))
    body = ""
    for i, c in enumerate(rows, 1):
        addr = saved["addresses"].get(c["sym"], "")
        eta = fmt_eta(c["eta_s"]) if c["eta_s"] else "unknown"
        usd = f"${c['usd_day']:.2e}" if c["usd_day"] else "-"
        diff = f"{c['diff']:,.4g}" if c["diff"] else "-"
        tag = " <span class=ok>(live)</span>" if c["live"] else ""
        if c["active"]:
            tag += " <span class=ok>&larr; mining now</span>"
        body += (f"<tr><td class='n'>{i}</td><td><b>{c['sym']}</b> {c['name']}{tag}"
                 f"<div class=sub style='margin:0'>{c.get('note') or ''}</div></td>"
                 f"<td class='n'>{eta}</td><td class='n'>{diff}</td>"
                 f"<td class='n'>{usd}</td>"
                 f"<td><input name=addr_{c['sym']} value='{addr}' size=44 "
                 f"placeholder='{c['prefix']}...'></td>"
                 f"<td><input type=radio name=use value='{c['sym']}' "
                 f"{'checked' if c['active'] else ''}></td></tr>")
    return f"""<!doctype html><html><head><meta charset=utf-8>
<title>arty-miner config</title>
<style>
 body{{font:14px/1.45 system-ui,sans-serif;margin:2rem;background:#111;color:#eee}}
 .sub{{color:#888}} table{{border-collapse:collapse;margin:1rem 0}}
 th,td{{padding:.4rem .7rem;border-bottom:1px solid #2a2a2a;text-align:left;
   vertical-align:top}}
 th{{color:#8ab4f8;font-size:.8rem;text-transform:uppercase}}
 td.n{{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}}
 input[type=text],input:not([type]){{background:#1b1b1b;color:#eee;
   border:1px solid #333;border-radius:4px;padding:.15rem .35rem;font:inherit}}
 button{{background:#1f6feb;color:#fff;border:0;border-radius:4px;
   padding:.35rem .9rem;margin-right:.6rem;cursor:pointer}}
 .ok{{color:#6ee7a8}} a{{color:#8ab4f8}}
</style></head><body>
<div class=sub><a href=/>status</a> &middot; <b>config</b></div>
<h1>Coins</h1>
<div class=sub>All eight are SHA-256, so the whole rig can move to any of them.
Ranked by <b>chance</b> of finding a block at {hs/1e6:,.0f} MH/s (the desktop
GPUs counted at their measured 4.4 GH/s even when they are outside their
window) &mdash; smaller time is better.  "live" is the difficulty from the
pool's own job; the rest are a snapshot, and the ones at the bottom could not
be verified, or have no market worth selling into.</div>
<form method=post action=/config>
<table>
<tr><th>#</th><th>coin</th><th>one block in</th><th>difficulty</th>
<th>$ / day</th><th>wallet address</th><th>use</th></tr>
{body}
</table>
<button name=action value=save>Save addresses</button>
<button name=action value=switch>Save and switch the rig</button>
</form>
<div class=sub>Switching rewrites the pool port and address for the FPGAs,
this desktop's GPUs, every Jetson listed in <code>hosts.json</code> and the
ASIC miners in <code>ASIC_MINERS</code>, then restarts them.  Mining the wrong-difficulty coin is harmless: the pool just
sees shares it does not accept.</div>
</body></html>"""


def make_status_server(bridge: Bridge, host: str, port: int, gpu=None):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code, ctype, body):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):                       # noqa: N802
            d = bridge.status()
            if gpu is not None:
                d["gpu"] = gpu.state()
            if self.path.startswith("/status"):
                self._send(200, "application/json",
                           json.dumps(d, indent=2).encode())
            elif self.path.startswith("/gpu"):
                self._send(200, "application/json",
                           json.dumps(gpu.state() if gpu else {}).encode())
            elif self.path.startswith("/config"):
                self._send(200, "text/html; charset=utf-8",
                           render_config(d).encode())
            else:
                self._send(200, "text/html; charset=utf-8",
                           render_html(d).encode())

        def do_POST(self):                      # noqa: N802
            if self.path.startswith("/config"):
                n = int(self.headers.get("Content-Length") or 0)
                form = parse_qs(self.rfile.read(n).decode())
                saved = coinsmod.load()
                for k, v in form.items():
                    if k.startswith("addr_") and v and v[0].strip():
                        saved["addresses"][k[5:]] = v[0].strip()
                if form.get("use"):
                    # only make a coin current once it has an address, or the
                    # page would claim to mine something the rig cannot
                    sym = form["use"][0]
                    if saved["addresses"].get(sym):
                        saved["active"] = sym
                coinsmod.save(saved)
                if (form.get("action") or [""])[0] == "switch":
                    sym = saved["active"]
                    addr = saved["addresses"].get(sym, "")
                    if addr:
                        self.log_message("switch to %s", sym)
                        switchcoin.apply(sym, addr)
                self.send_response(303)
                self.send_header("Location", "/config")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if gpu is None or not self.path.startswith("/gpu"):
                self._send(404, "text/plain", b"no")
                return
            n = int(self.headers.get("Content-Length") or 0)
            form = parse_qs(self.rfile.read(n).decode())
            if "toggle" in form:
                gpu.save(enabled=not gpu.cfg["enabled"])
            else:
                gpu.save(enabled="enabled" in form,
                         start=(form.get("start") or [gpu.cfg["start"]])[0],
                         end=(form.get("end") or [gpu.cfg["end"]])[0])
            self.send_response(303)
            self.send_header("Location", "/")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):              # keep the journal clean
            pass

    return ThreadingHTTPServer((host, port), Handler)


# ---------------------------------------------------------------------- main
def main(argv=None):
    ap = argparse.ArgumentParser(description="arty-miner stratum bridge")
    ap.add_argument("--config", default="~/.config/arty-miner/env")
    ap.add_argument("--fake-pool", action="store_true",
                    help="start a local fake pool and mine against it")
    ap.add_argument("--fake-port", type=int, default=3333)
    ap.add_argument("--fake-diff", default="0.001")
    ap.add_argument("--status-host", default=None)
    ap.add_argument("--status-port", type=int, default=None)
    ap.add_argument("--roll", type=float, default=None,
                    help="seconds between nonce-space rolls (default 45)")
    ap.add_argument("--once", action="store_true",
                    help="exit after the first accepted share (self-test)")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    log = lambda s: print(time.strftime("%H:%M:%S ") + s, flush=True)

    if args.fake_pool:
        from .fake_pool import FakePool
        cfg.setdefault("POOL_HOST", "127.0.0.1")
        cfg["POOL_HOST"] = "127.0.0.1"
        cfg["POOL_PORT"] = str(args.fake_port)
        cfg.setdefault("POOL_USER", "artyminer.test")
        cfg.setdefault("POOL_PASS", "x")
        pool = FakePool(host="127.0.0.1", port=args.fake_port,
                        difficulty=args.fake_diff, log=log)
        pool.start()
        log(f"fake pool on 127.0.0.1:{args.fake_port} diff {args.fake_diff}")

    if not cfg.get("POOL_HOST"):
        raise SystemExit(f"POOL_HOST missing from {args.config}")

    bridge = Bridge(cfg, log=log)
    roll = args.roll or float(cfg.get("ROLL_SECONDS", 45))
    specs = board_specs(cfg)
    if not specs:
        raise SystemExit("no boards found (BOARDS= in the config, or plug one in)")
    workers = []
    for i, (name, where) in enumerate(specs):
        port = resolve_port(where)
        w = BoardWorker(bridge, name, port, i, serial=where, roll_seconds=roll)
        workers.append(w)

    # this desktop's own GPUs: mined only inside a daily window, switched from
    # the page.  Its stats come from the same ccminer API as the Jetsons.
    local_gpu = None
    if cfg.get("LOCAL_GPU", "1") not in ("0", "", "no"):
        local_gpu = LocalGpuMiner(
            bridge,
            settings=cfg.get("GPU_SETTINGS", "~/.config/arty-miner/gpu.json"),
            miner_cfg=cfg.get("GPU_POOL", "~/.config/arty-miner/gpu-ccminer.json"),
            binary=cfg.get("CCMINER", "~/ccminer/ccminer"),
            log=log)
        CcminerWatcher(bridge, "desktop-gpu", "127.0.0.1", 4068).start()
        local_gpu.start()

    status_host = args.status_host or cfg.get("STATUS_HOST", "127.0.0.1")
    status_port = args.status_port or int(cfg.get("STATUS_PORT", 8088))
    srv = None
    if status_port:
        try:
            srv = make_status_server(bridge, status_host, status_port,
                                     gpu=local_gpu)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            log(f"status: http://{status_host}:{status_port}/")
        except OSError as exc:
            # a busy monitor port must never stop the mining
            srv = None
            log(f"status: cannot bind {status_host}:{status_port} ({exc}); "
                f"continuing without it")

    # GPU_MINERS=name:host[:port],...  ccminers to show next to the boards
    for item in cfg.get("GPU_MINERS", "").split(","):
        item = item.strip()
        if item:
            name, _, addr = item.partition(":")
            host, _, p = addr.partition(":")
            CcminerWatcher(bridge, name, host, int(p or 4068)).start()
            log(f"watching ccminer {name} at {host}:{p or 4068}")

    # ASIC_MINERS=name:host,...  NerdQAxe/Bitaxe miners: rows like the Jetsons,
    # and the coin switch repoints them over their HTTP API
    for item in cfg.get("ASIC_MINERS", "").split(","):
        name, _, host = item.strip().partition(":")
        if name and host:
            from .axe import AxeWatcher
            AxeWatcher(bridge, name, host).start()
            log(f"watching ASIC {name} at {host}")

    # rented hash: show the Braiins bid if a key file exists (read-only)
    braiins_key = os.path.expanduser(
        cfg.get("BRAIINS_KEY_FILE", "~/.config/braiins/api_key"))
    if os.path.isfile(braiins_key):
        from .braiins import BraiinsWatcher
        BraiinsWatcher(bridge, braiins_key).start()
        log("watching the Braiins bid (read-only)")

    threading.Thread(target=bridge.client.run, daemon=True).start()
    for w in workers:
        w.start()

    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *a: stop.set())
    signal.signal(signal.SIGTERM, lambda *a: stop.set())

    if args.once:
        deadline = time.time() + 180
        while time.time() < deadline and not stop.is_set():
            if bridge.client.counters["accepted"]:
                break
            time.sleep(1)
        ok = bridge.client.counters["accepted"] > 0
        log(f"self-test: {'PASS' if ok else 'FAIL'} "
            f"(accepted={bridge.client.counters['accepted']} "
            f"rejected={bridge.client.counters['rejected']})")
        bridge.stop.set()
        return 0 if ok else 1

    while not stop.wait(1.0):
        pass
    log("shutting down")
    bridge.stop.set()
    bridge.client.stop()
    for w in workers:
        w.link.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
