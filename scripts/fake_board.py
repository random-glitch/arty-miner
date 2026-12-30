#!/usr/bin/env python3
"""A fake board on a pty: same wire protocol as miner_top, no hardware.

    python3 scripts/fake_board.py            # prints the slave path
    BOARDS=fake:/dev/pts/7 python3 -m bridge.server --fake-pool --once

It does what the RTL does per JOB: ACK, scan nonces out of a running counter,
STAT every second, and emit a HIT whose digest is computed through the
midstate path (so the host's hashlib re-check agrees bit for bit).  Useful for
testing the bridge when the boards are being reflashed.
"""
from __future__ import annotations

import argparse
import os
import pathlib
import select
import struct
import sys
import threading
import time
import tty

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ref"))
import protocol as P           # noqa: E402
import sha256d as M            # noqa: E402

IV = M.IV


class FakeBoard:
    def __init__(self, fd: int, rate: float = 50_000.0, log=print):
        self.fd = fd
        self.rate = rate
        self.log = log
        self.job = None
        self.scanned = 0
        self.hit = False
        self.busy = False
        self.gen = 0
        self.lock = threading.Lock()
        self._stop = threading.Event()
        self._frame = bytearray()

    # ------------------------------------------------------------------ io
    def send(self, op: int, payload: bytes):
        data = P.frame(op, payload)
        try:
            os.write(self.fd, data)
        except OSError:
            self._stop.set()

    def _parse(self):
        while True:
            i = self._frame.find(P.SYNC)
            if i < 0:
                if len(self._frame) > 256:
                    self._frame.clear()
                return
            del self._frame[:i]
            if len(self._frame) < 2:
                return
            op = self._frame[1]
            if op not in (P.OP_JOB, P.OP_HALT, P.OP_STATREQ):
                del self._frame[0]
                continue
            plen = P.PAYLOAD_LEN[op]
            total = 2 + plen + 1
            if len(self._frame) < total:
                return
            frame = bytes(self._frame[:total])
            del self._frame[:total]
            if P.check(frame):
                yield op, frame[2:-1]

    # -------------------------------------------------------------- protocol
    def run(self):
        while not self._stop.is_set():
            r, _, _ = select.select([self.fd], [], [], 0.05)
            if not r:
                continue
            try:
                chunk = os.read(self.fd, 256)
            except OSError:
                break
            if not chunk:
                break
            self._frame += chunk
            for op, pay in self._parse():
                if op == P.OP_JOB:
                    self._on_job(pay)
                elif op == P.OP_HALT:
                    self._halt()
                elif op == P.OP_STATREQ:
                    self._stat()

    def _on_job(self, pay: bytes):
        mid, tail = pay[0:32], pay[32:44]
        nonce0 = int.from_bytes(pay[44:48], "little")
        target = int.from_bytes(pay[48:80], "big")
        with self.lock:
            self.job = (mid, tail, nonce0, target)
            self.scanned = 0
            self.hit = False
            self.busy = True
            self.gen += 1
            gen = self.gen
        self.send(P.OP_ACK, pay[44:48])
        threading.Thread(target=self._scan, args=(nonce0, gen), daemon=True).start()

    def _halt(self):
        with self.lock:
            self.busy = False

    def _stat(self):
        with self.lock:
            status = (1 if self.busy else 0) | (2 if self.hit else 0)
            self.send(P.OP_STAT, bytes([status])
                      + self.scanned.to_bytes(4, "big") + (0).to_bytes(2, "big"))

    def _scan(self, start: int, gen: int):
        with self.lock:
            job = self.job
        if job is None:
            return
        mid, tail, nonce0, target = job
        st = list(struct.unpack(">8I", mid))
        nonce = start
        n = 0
        t0 = time.monotonic()
        while not self._stop.is_set():
            with self.lock:
                if not self.busy or self.gen != gen:
                    return                      # preempted by a newer job
            block2 = M.pad(tail + struct.pack("<I", nonce & 0xFFFFFFFF), 640)
            inner = M.inner_from_midstate(st, block2)
            digest = struct.pack(">8I", *M.compress(IV, M.pad(inner, 256)))
            with self.lock:
                self.scanned += 1
            n += 1
            if M.hash_number(digest) <= target:
                with self.lock:
                    self.hit = True
                    self.busy = False
                    scanned = self.scanned
                self.send(P.OP_HIT, (nonce & 0xFFFFFFFF).to_bytes(4, "little")
                          + digest + scanned.to_bytes(4, "big"))
                return
            nonce = (nonce + 1) & 0xFFFFFFFF
            if n % 32 == 0:                     # throttle to the requested rate
                want = n / self.rate
                spent = time.monotonic() - t0
                if spent < want:
                    time.sleep(want - spent)

    def stats_loop(self):
        while not self._stop.is_set():
            time.sleep(1.0)
            self._stat()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rate", type=float, default=50_000.0, help="hashes/s")
    a = ap.parse_args()
    master, slave = os.openpty()
    tty.setraw(slave)
    path = os.ttyname(slave)
    print(path, flush=True)
    brd = FakeBoard(master, rate=a.rate)
    threading.Thread(target=brd.stats_loop, daemon=True).start()
    try:
        brd.run()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
