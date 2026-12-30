"""Local fake pool for testing the bridge without touching a real pool.

It speaks just enough stratum v1 to exercise the whole path: subscribe,
authorize, set_difficulty, notify, and — the point — mining.submit validation.
Every submitted share is rebuilt from scratch (coinbase -> merkle root ->
header -> double SHA-256) and checked against the share target, so a byte-order
mistake anywhere in the bridge shows up as a rejected share rather than a silent
wrong answer.

    python3 -m bridge.fake_pool --port 3333 --difficulty 0.001
"""
from __future__ import annotations

import argparse
import json
import os
import random
import socket
import threading
import time

from .job import DIFF1, dsha, prevhash_to_header, target_from_diff


def _coinbase_parts(height: int, wallet_hash: bytes, en1: bytes, en2_size: int):
    """Minimal BCH coinbase split around extranonce1 + extranonce2.

    stratum convention: coinb1 ends where extranonce1 begins, coinb2 begins
    where extranonce2 ends, so the miner's tx is
        coinb1 + extranonce1 + extranonce2 + coinb2
    """
    prefix = b"\x03" + (height & 0xFFFFFF).to_bytes(3, "little") + b"\x08artyminr"
    script_sig_len = len(prefix) + len(en1) + en2_size
    head = (b"\x02\x00\x00\x00"                      # version 2
            + b"\x01"                                # 1 input
            + b"\x00" * 32 + b"\xff\xff\xff\xff"     # null prevout
            + bytes([script_sig_len]) + prefix)
    outs = (b"\x01"                                  # 1 output
            + (50_0000_0000).to_bytes(8, "little")   # 50 BCH
            + b"\x19" + b"\x76\xa9\x14" + wallet_hash + b"\x88\xac")
    tail = b"\xff\xff\xff\xff" + outs + b"\x00\x00\x00\x00"
    return head, tail, script_sig_len


class FakePool(threading.Thread):
    def __init__(self, host="127.0.0.1", port=3333, difficulty="0.001",
                 branch=2, height=900_000, log=print):
        super().__init__(name="fake-pool", daemon=True)
        self.host, self.port = host, port
        self.difficulty = difficulty
        self.target = target_from_diff(difficulty)
        self.branch = branch
        self.height = height
        self.log = log
        self.en1 = b"\xde\xad\xbe\xef"
        self.en2_size = 4
        self.wallet_hash = bytes.fromhex(
            os.environ.get("FAKE_WALLET_HASH", "00" * 20))
        self.counters = {"conns": 0, "submits": 0, "accepted": 0, "rejected": 0}
        self.jobs: dict[str, dict] = {}
        self._srv = None
        self._stop = threading.Event()

    # ------------------------------------------------------------------ run
    def run(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((self.host, self.port))
        srv.listen(4)
        srv.settimeout(0.5)
        self._srv = srv
        self.log(f"fake pool listening on {self.host}:{self.port}")
        while not self._stop.is_set():
            try:
                conn, addr = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self.counters["conns"] += 1
            threading.Thread(target=self._client, args=(conn, addr),
                             daemon=True).start()
        try:
            srv.close()
        except OSError:
            pass

    def stop(self):
        self._stop.set()
        try:
            if self._srv:
                self._srv.close()
        except OSError:
            pass

    # --------------------------------------------------------------- client
    def _client(self, conn, addr):
        f = conn.makefile("rwb")
        client = {"en1": self.en1, "en2_size": self.en2_size}

        def send(obj):
            f.write((json.dumps(obj) + "\n").encode())
            f.flush()

        try:
            while not self._stop.is_set():
                line = f.readline()
                if not line:
                    break
                msg = json.loads(line)
                mid, method = msg.get("id"), msg.get("method")
                params = msg.get("params") or []
                if method == "mining.subscribe":
                    send({"id": mid, "result": [
                        [["mining.set_difficulty", 1], ["mining.notify", 1]],
                        client["en1"].hex(), client["en2_size"]], "error": None})
                    send({"id": None, "method": "mining.set_difficulty",
                          "params": [float(self.difficulty)]})
                    self._notify(send)
                elif method == "mining.authorize":
                    send({"id": mid, "result": True, "error": None})
                elif method == "mining.submit":
                    ok, why = self._check_submit(params, client)
                    if ok:
                        self.counters["accepted"] += 1
                        self.log(f"fake pool: ACCEPT {params[2]} {params[3]} {params[4]}")
                    else:
                        self.counters["rejected"] += 1
                        self.log(f"fake pool: REJECT {why} params={params}")
                    send({"id": mid, "result": ok, "error": None if ok else [20, why, None]})
                else:
                    if mid is not None:
                        send({"id": mid, "result": None, "error": None})
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            self.log(f"fake pool: client {addr} dropped: {exc}")
        finally:
            try:
                f.close()
                conn.close()
            except OSError:
                pass

    # -------------------------------------------------------------- notify
    def _notify(self, send):
        # numbers in big-endian hex, exactly like a real pool
        version, nbits, ntime = 0x20000000, 0x1d00ffff, int(time.time())
        coinb1, coinb2, _ = _coinbase_parts(self.height, self.wallet_hash,
                                            self.en1, self.en2_size)
        branch = [random.randbytes(32) for _ in range(self.branch)]
        job_id = f"{int(time.time()) & 0xffffff:06x}"
        prevhash = random.randbytes(32)
        self.jobs[job_id] = dict(version=version, nbits=nbits,
                                 coinb1=coinb1, coinb2=coinb2, branch=branch,
                                 prevhash=prevhash)
        send({"id": None, "method": "mining.notify", "params": [
            job_id, prevhash.hex(), coinb1.hex(), coinb2.hex(),
            [h.hex() for h in branch], f"{version:08x}", f"{nbits:08x}",
            f"{ntime:08x}", True]})
        self.log(f"fake pool: job {job_id} (branch {len(branch)}, diff {self.difficulty})")

    # -------------------------------------------------------------- submit
    def _check_submit(self, params, client):
        self.counters["submits"] += 1
        if len(params) < 5:
            return False, "short submit"
        _user, job_id, en2_hex, ntime_hex, nonce_hex = params[:5]
        job = self.jobs.get(job_id)
        if job is None:
            return False, f"unknown job {job_id}"
        try:
            en2 = bytes.fromhex(en2_hex)
            ntime = bytes.fromhex(ntime_hex)
            nonce = bytes.fromhex(nonce_hex)
        except ValueError:
            return False, "bad hex"
        if len(en2) != client["en2_size"] or len(ntime) != 4 or len(nonce) != 4:
            return False, "wrong field length"
        # independent of bridge.job on purpose: numbers in, little-endian out
        root = dsha(job["coinb1"] + client["en1"] + en2 + job["coinb2"])
        for h in job["branch"]:
            root = dsha(root + h)
        header = (job["version"].to_bytes(4, "little")
                  + prevhash_to_header(job["prevhash"]) + root
                  + int.from_bytes(ntime, "big").to_bytes(4, "little")
                  + job["nbits"].to_bytes(4, "little")
                  + int.from_bytes(nonce, "big").to_bytes(4, "little"))
        hashnum = int.from_bytes(dsha(header)[::-1], "big")
        if hashnum > self.target:
            return False, f"low difficulty ({hashnum / DIFF1:.6g} < {self.difficulty})"
        return True, ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=3333)
    ap.add_argument("--difficulty", default="0.001")
    ap.add_argument("--branch", type=int, default=2)
    a = ap.parse_args()
    pool = FakePool(a.host, a.port, a.difficulty, a.branch,
                    log=lambda s: print(time.strftime("%H:%M:%S ") + s, flush=True))
    pool.start()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pool.stop()


if __name__ == "__main__":
    main()
