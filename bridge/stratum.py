"""Minimal stratum v1 client (BCH/BTC sha256d).

One connection, shared by every board.  Handles subscribe/authorize, notify,
set_difficulty, set_extranonce, ping, and submit with reconnect + backoff.
"""
from __future__ import annotations

import json
import socket
import threading
import time

from .job import Job


class StratumClient:
    def __init__(self, host: str, port: int, user: str, password: str,
                 log=print, on_job=None, on_difficulty=None,
                 on_extranonce=None, on_connected=None, suggest_diff=None):
        self.host, self.port = host, int(port)
        self.user, self.password = user, password
        self.suggest_diff = suggest_diff
        self.log = log
        self.on_job = on_job
        self.on_difficulty = on_difficulty
        self.on_extranonce = on_extranonce
        self.on_connected = on_connected

        self.extranonce1 = b""
        self.extranonce2_size = 0
        self.difficulty = None
        self._sock = None
        self._send_lock = threading.Lock()
        self._id = 0
        self._submit_ids: dict[int, tuple[str, int]] = {}
        self._stop = threading.Event()
        self.counters = {"accepted": 0, "rejected": 0, "sent": 0, "errors": 0}
        self.connected = False
        self.last_error = None

    # ------------------------------------------------------------------ run
    def run(self):
        backoff = 2
        while not self._stop.is_set():
            try:
                self._connect()
                backoff = 2
                self._loop()
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                self.last_error = str(exc)
                self.log(f"stratum: {exc}; reconnecting in {backoff}s")
            finally:
                self.connected = False
                self._close()
            self._stop.wait(backoff)
            backoff = min(backoff * 2, 60)

    def stop(self):
        self._stop.set()
        self._close()

    def _connect(self):
        self.log(f"stratum: connecting to {self.host}:{self.port}")
        self._sock = socket.create_connection((self.host, self.port), timeout=30)
        self._sock.settimeout(300)          # pools idle up to a few minutes
        self._rfile = self._sock.makefile("rb")
        self._send({"id": self._next_id(), "method": "mining.subscribe",
                    "params": ["artyminer/1.0"]})
        if self.suggest_diff:
            # a 0.66 MH/s board cannot meet a pool's default difficulty in any
            # useful time; ask for something it can actually hit.  Pools may
            # ignore this, in which case vardiff wins.
            self._send({"id": self._next_id(), "method": "mining.suggest_difficulty",
                        "params": [float(self.suggest_diff)]})
        self._send({"id": self._next_id(), "method": "mining.authorize",
                    "params": [self.user, self.password]})
        self.log("stratum: subscribe + authorize sent")

    def _loop(self):
        while not self._stop.is_set():
            line = self._rfile.readline()
            if not line:
                raise ConnectionError("pool closed the connection")
            line = line.strip()
            if not line:
                continue
            msg = json.loads(line)
            self._handle(msg)

    def _close(self):
        for obj in ("_rfile", "_sock"):
            s = getattr(self, obj, None)
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass
                setattr(self, obj, None)

    # --------------------------------------------------------------- output
    def _next_id(self) -> int:
        self._id += 1
        return self._id

    def _send(self, obj):
        line = (json.dumps(obj) + "\n").encode()
        with self._send_lock:
            if self._sock is None:
                raise ConnectionError("not connected")
            self._sock.sendall(line)

    def submit(self, params, job_id: str, nonce: int):
        if not self.connected:
            self.log(f"submit dropped (not connected): job {job_id} nonce {nonce:#010x}")
            self.counters["rejected"] += 1
            return
        mid = self._next_id()
        self._submit_ids[mid] = (job_id, nonce)
        self.counters["sent"] += 1
        self._send({"id": mid, "method": "mining.submit", "params": params})
        self.log(f"submit job={job_id} nonce={nonce:#010x} en2={params[2]} ntime={params[3]}")

    # ---------------------------------------------------------------- input
    def _handle(self, msg):
        method = msg.get("method")
        if method is not None:
            return self._handle_server_request(method, msg)
        # a reply to one of ours
        mid = msg.get("id")
        res, err = msg.get("result"), msg.get("error")
        if err:
            self.counters["errors"] += 1
            what = self._submit_ids.pop(mid, None)
            if what:
                self.counters["rejected"] += 1
                self.log(f"REJECT job={what[0]} nonce={what[1]:#010x}: {err}")
            else:
                self.log(f"pool error: {err}")
            return
        if mid in self._submit_ids:
            job_id, nonce = self._submit_ids.pop(mid)
            if res is True:
                self.counters["accepted"] += 1
                self.log(f"ACCEPT job={job_id} nonce={nonce:#010x}")
            else:
                self.counters["rejected"] += 1
                self.log(f"REJECT job={job_id} nonce={nonce:#010x}: result={res!r}")
            return
        # subscription result
        if isinstance(res, list) and len(res) >= 3 and isinstance(res[1], str):
            self.extranonce1 = bytes.fromhex(res[1])
            self.extranonce2_size = int(res[2])
            self.log(f"subscribed: extranonce1={res[1]} extranonce2_size={res[2]}")
            if not self.connected:
                self.connected = True
                if self.on_connected:
                    self.on_connected()

    def _handle_server_request(self, method, msg):
        if method == "mining.notify":
            self._on_notify(msg.get("params") or [])
        elif method == "mining.set_difficulty":
            params = msg.get("params") or []
            if params:
                self.difficulty = params[0]
                self.log(f"difficulty -> {self.difficulty}")
                if self.on_difficulty:
                    self.on_difficulty(self.difficulty)
        elif method == "mining.set_extranonce":
            params = msg.get("params") or []
            if len(params) >= 2:
                self.extranonce1 = bytes.fromhex(params[0])
                self.extranonce2_size = int(params[1])
                self.log(f"extranonce -> {params[0]} size {params[1]}")
                if self.on_extranonce:
                    self.on_extranonce(self.extranonce1, self.extranonce2_size)
        elif method == "mining.ping":
            self._send({"id": None, "result": "pong", "error": None})
        elif method in ("client.get_version", "mining.get_transactions",
                        "mining.extranonce.subscribe", "mining.capabilities"):
            if msg.get("id") is not None:
                self._send({"id": msg["id"], "result": True, "error": None})
        else:
            self.log(f"ignoring server method {method}")

    def _on_notify(self, params):
        try:
            job = Job.from_notify(params, self.extranonce1, self.extranonce2_size)
        except (ValueError, TypeError) as exc:
            self.log(f"bad notify: {exc}")
            return
        self.log(f"job {job.job_id} clean={job.clean} nbits={job.nbits:08x} "
                 f"branch={len(job.merkle_branch)}")
        if self.on_job:
            self.on_job(job)
