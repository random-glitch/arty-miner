"""Host-side tests that need no hardware: byte orders, framing, share maths."""
import hashlib
import json
import pathlib
import random
import struct
import sys
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ref"))
sys.path.insert(0, str(ROOT))

import protocol as P                                  # noqa: E402
import sha256d as M                                   # noqa: E402
from bridge import fake_pool, job as J                # noqa: E402


class TestByteOrder(unittest.TestCase):
    # Observed 2026-11-21 from bch.viabtc.com:3333 and the live BCH chain.
    # This is a real (notify, tip) pair, so it pins the wire convention
    # against reality instead of against our own reading of some source.
    REAL_PREVHASH = bytes.fromhex(
        "5a7e3301e08c29cb9f88892479704937a993c0390197871c0000000000000000")
    REAL_TIP_DISPLAY = (
        "00000000000000000197871ca993c039797049379f888924e08c29cb5a7e3301")

    def test_prevhash_matches_a_live_pool_job(self):
        header_prev = J.prevhash_to_header(self.REAL_PREVHASH)
        self.assertEqual(header_prev, bytes.fromhex(self.REAL_TIP_DISPLAY)[::-1])
        # and it is self-inverse (the pool and the miner use the same swap)
        self.assertEqual(J.prevhash_to_header(header_prev), self.REAL_PREVHASH)

    def test_prevhash_is_not_reversed(self):
        """Regression: an earlier version also reversed the 32 bytes, which
        would have made every share from a real pool invalid."""
        self.assertNotEqual(J.prevhash_to_header(self.REAL_PREVHASH),
                            J.swap_words(self.REAL_PREVHASH[::-1]))

    def test_merkle_branch_appends_on_the_right(self):
        b0, b1 = random.randbytes(32), random.randbytes(32)
        j = J.Job(job_id="t", prevhash=b"\0" * 32, coinb1=b"coinbase",
                  coinb2=b"", merkle_branch=[b0, b1],
                  version=0x20000000, nbits=0x1d00ffff,
                  ntime=int(time.time()), clean=True,
                  extranonce1=b"", extranonce2_size=0)
        want = J.dsha(J.dsha(J.dsha(b"coinbase") + b0) + b1)
        self.assertEqual(j.merkle_root(b""), want)

    # Captured from blockforgepool.com:3345 on 2026-11-21 together with the
    # chain tip it was built on.  version 0x20000000 arrives as "20000000" and
    # ntime 1795257796 as "6b0175c4": numbers in big-endian hex, while the
    # header stores every numeric field little-endian.
    NOTIFY_PREV = "7d4464485c249eb646b801ce0f77ca610e49781100f5410b0000000000000000"
    TIP = "000000000000000000f5410b0e4978110f77ca6146b801ce5c249eb67d446448"
    VERSION, NBITS, NTIME = "20000000", "18025436", "6b0175c4"

    def _real_job(self):
        return J.Job(job_id="j", prevhash=bytes.fromhex(self.NOTIFY_PREV),
                     coinb1=b"", coinb2=b"", merkle_branch=[],
                     version=int(self.VERSION, 16), nbits=int(self.NBITS, 16),
                     ntime=int(self.NTIME, 16), clean=True,
                     extranonce1=b"", extranonce2_size=0)

    def test_header_numeric_fields_are_little_endian(self):
        j = self._real_job()
        hdr = j.header(b"", j.ntime, 0)
        self.assertEqual(j.version, 0x20000000)
        self.assertEqual(j.ntime, 1795257796)
        self.assertEqual(hdr[0:4], bytes.fromhex(self.VERSION)[::-1])
        self.assertEqual(hdr[68:72], bytes.fromhex(self.NTIME)[::-1])
        self.assertEqual(hdr[72:76], bytes.fromhex(self.NBITS)[::-1])

    def test_prevhash_is_the_live_chain_tip(self):
        self.assertEqual(J.prevhash_to_header(bytes.fromhex(self.NOTIFY_PREV)),
                         bytes.fromhex(self.TIP)[::-1])

    def test_submit_carries_numbers_not_little_endian_bytes(self):
        """Regression: submitting nonce bytes as `ce fb 4b 00` made every real
        share hash differently on the pool's side -> 'low difficulty share'."""
        j = self._real_job()
        params = j.share_params("worker", b"", j.ntime, 0x004BFBCE)
        self.assertEqual(params[3], self.NTIME)
        self.assertEqual(params[4], "004bfbce")


class TestTargets(unittest.TestCase):
    def test_diff_one_is_the_standard_target(self):
        self.assertEqual(J.target_from_diff(1), 0xFFFF << 208)
        self.assertEqual(J.target_from_diff("1"), J.DIFF1)

    def test_fractional_and_large(self):
        self.assertEqual(J.target_from_diff("0.001"), J.DIFF1 * 1000)
        self.assertEqual(J.target_from_diff(2), J.DIFF1 // 2)


class TestFraming(unittest.TestCase):
    def test_checksum_excludes_sync_byte(self):
        payload = random.randbytes(80)
        f = P.frame(P.OP_JOB, payload)
        self.assertEqual(f[0], 0xA5)
        self.assertEqual(sum(f[1:]) & 0xFF, 0)
        # the A5-included variant (the bug this replaced) is a different frame
        with_a5 = (-sum(f[:-1])) & 0xFF
        self.assertNotEqual(f[-1], with_a5)
        self.assertTrue(P.check(f))

    def test_wrong_length_rejected(self):
        with self.assertRaises(ValueError):
            P.frame(P.OP_JOB, b"\0" * 79)


class TestStratumPath(unittest.TestCase):
    """coinbase -> merkle -> header -> share, through the fake pool's checker."""

    def _pool_and_job(self, target_bits=250):
        pool = fake_pool.FakePool(difficulty="1", log=lambda s: None)
        pool.target = 1 << target_bits
        en1, en2_size = pool.en1, pool.en2_size
        cb1, cb2, script_sig_len = fake_pool._coinbase_parts(
            pool.height, pool.wallet_hash, en1, en2_size)
        branch = [random.randbytes(32) for _ in range(2)]
        prevhash = random.randbytes(32)
        ntime = int(time.time())
        version, nbits = 0x20000000, 0x1d00ffff
        j = J.Job.from_notify(
            ["job1", prevhash.hex(), cb1.hex(), cb2.hex(),
             [h.hex() for h in branch], f"{version:08x}", f"{nbits:08x}",
             f"{ntime:08x}", True], en1, en2_size)
        pool.jobs["job1"] = dict(version=version, nbits=nbits, coinb1=cb1,
                                 coinb2=cb2, branch=branch, prevhash=prevhash)
        return pool, j

    def test_fpga_path_reproduces_hashlib(self):
        """midstate + block-2 tail, hashed the way the RTL (and the fake board)
        does, must equal the host's dsha of the full header.

        Regression: midstate_tail() used to return hashlib's digest of the
        first 64 bytes, which is a *finished* hash, not the state after block
        1 - so every midstate handed to the FPGA was wrong.
        """
        pool, j = self._pool_and_job()
        en2 = b"\0\0\0\1"
        nonce = 0x1234
        mid, tail = j.midstate_tail(en2, j.ntime)
        st = list(struct.unpack(">8I", mid))
        block2 = M.pad(tail + nonce.to_bytes(4, "little"), 640)
        inner = M.inner_from_midstate(st, block2)
        digest = struct.pack(">8I", *M.compress(M.IV, M.pad(inner, 256)))
        self.assertEqual(digest, J.dsha(j.header(en2, j.ntime, nonce)))
        # and the tail really is the header's bytes 64..75
        self.assertEqual(tail, j.header(en2, j.ntime, nonce)[64:76])

    def test_found_share_is_accepted_by_the_pool(self):
        pool, j = self._pool_and_job()
        en2 = b"\0\0\0\1"
        nonce = 0
        while True:
            digest = J.dsha(j.header(en2, j.ntime, nonce))
            if int.from_bytes(digest[::-1], "big") <= pool.target:
                break
            nonce += 1
            self.assertLess(nonce, 5000)
        params = j.share_params("worker", en2, j.ntime, nonce)
        ok, why = pool._check_submit(params, {"en1": pool.en1,
                                              "en2_size": pool.en2_size})
        self.assertTrue(ok, why)
        self.assertEqual(pool.counters["accepted"], 0)   # _check_submit only counts submits


class TestCcminerWatcher(unittest.TestCase):
    """A ccminer shows up as a row and its hashrate joins the total."""

    def test_row_and_total(self):
        import socket
        import threading
        from bridge import server as S

        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(4)
        replies = {
            b"summary": b"NAME=ccminer;ALGO=sha256d;KHS=52000.5;ACC=7;REJ=1;UPTIME=100|",
            b"threads": b"GPU=0;TEMP=41.0;KHS=52000.5|",
        }

        def serve():
            while True:
                try:
                    c, _ = srv.accept()
                except OSError:
                    return
                # both queries arrive on one connection
                for _ in range(2):
                    cmd = c.recv(64)
                    if not cmd:
                        break
                    c.sendall(replies[cmd])
                c.close()
        threading.Thread(target=serve, daemon=True).start()

        b = S.Bridge({"POOL_HOST": "127.0.0.1", "POOL_PORT": "1"}, log=lambda s: None)
        w = S.CcminerWatcher(b, "nano2g-1", "127.0.0.1", srv.getsockname()[1])
        w.start()
        for _ in range(50):
            if b.status()["total_mh"] > 0:
                break
            time.sleep(0.1)
        b.stop.set()
        srv.close()
        st = b.status()
        row = st["boards"][0]
        self.assertEqual(row["name"], "nano2g-1")
        self.assertAlmostEqual(st["total_mh"], 52.0, delta=0.01)
        self.assertEqual((row["shares"], row["bad_digest"], row["temp_c"]), (7, 1, 41))
        self.assertNotIn("nano2g-1", b.boards)    # never joins the FPGA striping


class TestGpuWindow(unittest.TestCase):
    """The daily window: same day, past midnight, and all day."""

    def test_windows(self):
        from bridge.server import _hm, in_window
        self.assertEqual(_hm("10:00"), 600)
        self.assertTrue(in_window(600, 600, 840))     # at the start
        self.assertFalse(in_window(840, 600, 840))    # at the end: off
        self.assertTrue(in_window(839, 600, 840))
        self.assertFalse(in_window(599, 600, 840))
        # 22:00 -> 02:00 wraps past midnight
        self.assertTrue(in_window(23 * 60, 1320, 120))
        self.assertTrue(in_window(30, 1320, 120))
        self.assertFalse(in_window(12 * 60, 1320, 120))
        self.assertTrue(in_window(0, 600, 600))       # equal = all day

    def test_save_toggles(self):
        import tempfile
        from bridge import server as S
        d = tempfile.mkdtemp()
        b = S.Bridge({"POOL_HOST": "127.0.0.1", "POOL_PORT": "1"},
                     log=lambda s: None)
        g = S.LocalGpuMiner(b, f"{d}/gpu.json", f"{d}/pool.json",
                            f"{d}/ccminer", log=lambda s: None)
        self.assertFalse(g.state()["enabled"])        # default is off
        g.save(enabled=True)
        self.assertTrue(g.state()["enabled"])
        g.save(start="22:00", end="02:00")
        self.assertEqual((g.cfg["start"], g.cfg["end"]), ("22:00", "02:00"))
        # persisted
        g2 = S.LocalGpuMiner(b, f"{d}/gpu.json", f"{d}/pool.json",
                             f"{d}/ccminer", log=lambda s: None)
        self.assertTrue(g2.cfg["enabled"])
        self.assertEqual(g2.cfg["end"], "02:00")


class TestCoinRanking(unittest.TestCase):
    """The config tab's ordering: verified coins by chance, then the rest."""

    def test_order_and_live_difficulty(self):
        from bridge import coins as C
        rows = C.ranking(4.6e9, 4.876e11, "BCH")
        syms = [r["sym"] for r in rows]
        self.assertEqual(syms[:3], ["DGB", "BCH2", "BC2"])   # by chance
        self.assertTrue(rows[0]["eta_s"] < rows[1]["eta_s"] < rows[2]["eta_s"])
        bch = next(r for r in rows if r["sym"] == "BCH")
        self.assertTrue(bch["live"])
        self.assertAlmostEqual(bch["diff"], 4.876e11)
        # unverified coins never outrank a verified one, however easy they look
        self.assertIn("PPC", syms[3:])

    def test_eta_units(self):
        from bridge.server import fmt_eta
        self.assertEqual(fmt_eta(30), "30 s")
        self.assertTrue(fmt_eta(600).endswith("min"))
        self.assertTrue(fmt_eta(4 * 3600).endswith("h"))
        self.assertIn("years", fmt_eta(365.25 * 86400 * 182))

class TestBraiinsRental(unittest.TestCase):
    """The rented bid becomes a card; the numbers come from the bid itself."""

    BID = {"bid_id": "B1", "state": "BID_STATE_ACTIVE",
           "destination": {"pool_url": "stratum+tcp://blockforgepool.com:3348",
                           "worker": "addr.rental"},
           "price_sat": "50000000", "amount_sat": "108158",
           "speed_limit_ph": 1, "amount_remaining_sat": "54079",
           "progress_pct": 50.0, "avg_speed_ph": 1.0, "pause_reason": "",
           "create_time": "2026-11-25T08:37:41.291031579Z"}

    def test_summary_and_chance(self):
        from bridge import braiins as B
        t0 = B._ts(self.BID["create_time"])
        s = B.summarise(self.BID, net_ph=3600.0, now=t0 + 86400)
        self.assertEqual(s["state"], "active")
        self.assertAlmostEqual(s["spent_btc"], 0.00054079)
        self.assertAlmostEqual(s["price_btc_eh_day"], 0.5)
        # 1 PH/s for a day against 3600 PH/s: 86400/(3600*600) = 4 %
        self.assertAlmostEqual(s["chance_pct"], 3.92, places=1)

    def test_rented_hash_joins_the_expected_block(self):
        from bridge import braiins as B
        t0 = B._ts(self.BID["create_time"])
        r = {"bids": [B.summarise(self.BID, 3600.0, now=t0 + 3600)]}
        self.assertEqual(B.rented_ph(r), 1.0)
        self.assertEqual(B.rented_ph(None), 0.0)
        # measured burn: 0.00054079 BTC spent in 1 h, same again left -> 1 h
        self.assertAlmostEqual(B.rental_ends_s(r), 3600, delta=2)
        # too early to measure: 0.00054079 BTC left at the 0.5 BTC/EH/day cap
        # and 1 PH/s = 0.0005 BTC/day
        early = {"bids": [B.summarise(self.BID, 3600.0, now=t0 + 60)]}
        self.assertAlmostEqual(B.rental_ends_s(early) / 86400, 1.08158, places=3)
        ended = {"bids": [dict(r["bids"][0], state="canceled")]}
        self.assertEqual(B.rented_ph(ended), 0.0)
        self.assertIsNone(B.rental_ends_s(ended))

    def test_card_renders_and_hides_without_a_key(self):
        from bridge import braiins as B
        from bridge.server import render_rental
        t0 = B._ts(self.BID["create_time"])
        card = render_rental({"ok": True, "error": "", "updated": 0, "bids": [
            B.summarise(self.BID, 3600.0, now=t0 + 3600)]})
        self.assertIn("delivering", card)
        self.assertIn("blockforgepool.com:3348", card)
        self.assertEqual(render_rental(None), "")
        self.assertEqual(render_rental({"error": "no key file", "bids": []}), "")


class TestAxe(unittest.TestCase):
    """A NerdQAxe (/api/system/info captured 2026-12-04) is a row and switches coin."""

    INFO = json.loads((ROOT / "tests/data/nerdqaxe_info.json").read_text())

    def test_row_units_and_coin(self):
        from bridge import axe as A
        s = A.summarise(self.INFO)
        # hashRate fields are GH/s: a NerdQAxe++ does single-digit TH/s
        self.assertTrue(1e6 < s["mh"] < 12e6, s["mh"])
        self.assertEqual(s["coin"], "BCH")            # BlockForge :3345
        self.assertEqual(s["shares"], self.INFO["sharesAccepted"])
        self.assertEqual(s["bad_digest"], self.INFO["sharesRejected"])
        # just rebooted (a coin switch): the 10-min average is still ramping
        fresh = dict(self.INFO, uptimeSeconds=120, hashRate_10m=90.0,
                     hashRate_1m=6400.0)
        self.assertEqual(A.summarise(fresh)["mh"], 6.4e6)

    def test_hashrate_reads_in_its_unit(self):
        from bridge.server import fmt_hs
        self.assertEqual(fmt_hs(6_670_000), "6.67 TH/s")
        self.assertEqual(fmt_hs(4400), "4.40 GH/s")
        self.assertEqual(fmt_hs(2.02), "2.020 MH/s")

    def test_env_list(self):
        import tempfile
        from bridge import axe as A
        with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False) as fh:
            fh.write("POOL_PORT=3364\nASIC_MINERS=nerdqaxe:192.0.2.36, b:h2\n")
        self.assertEqual(A.from_env(pathlib.Path(fh.name)),
                         [("nerdqaxe", "192.0.2.36"), ("b", "h2")])
        self.assertEqual(A.from_env(pathlib.Path("/nonexistent")), [])

    def test_off_coin_row_is_not_counted(self):
        from bridge.server import Bridge
        b = Bridge({"POOL_HOST": "127.0.0.1", "POOL_PORT": "3364"}, log=lambda *a: None)
        row = {"name": "nerdqaxe", "port": "h", "serial": "asic", "mh": 6e6,
               "hits": 0, "shares": 0, "blocks": 0, "bad_digest": 0, "scanned": 0,
               "temp_c": None, "busy": True, "job_id": None, "nonce0": 0,
               "rolls": 0, "errors": 0, "duplicates": 0, "coin": "BCH"}
        b.external["nerdqaxe"] = row
        self.assertEqual(b.status()["total_mh"], 0)          # rig on DGB :3364
        row["coin"] = "DGB"
        self.assertEqual(b.status()["total_mh"], 6e6)

    def test_repoint_patches_then_restarts(self):
        import http.server
        import threading
        from bridge import axe as A
        seen, dev = [], {"stratumPort": 3345, "stratumUser": "old"}

        class H(http.server.BaseHTTPRequestHandler):
            def _ok(self, body=b"{}"):
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self._ok(json.dumps(dev).encode())

            def do_PATCH(self):
                n = int(self.headers["Content-Length"])
                dev.update(json.loads(self.rfile.read(n)))
                seen.append("PATCH")
                self._ok(b"")

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                seen.append(self.path)
                self._ok(b"System will restart shortly.")

            def log_message(self, *a):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            A.repoint(f"127.0.0.1:{srv.server_port}", 3364, "Daddr.nerdqaxe")
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertEqual(dev["stratumPort"], 3364)
        self.assertEqual(dev["stratumUser"], "Daddr.nerdqaxe")
        self.assertEqual(seen, ["PATCH", "/api/system/restart"])


if __name__ == "__main__":
    unittest.main()
