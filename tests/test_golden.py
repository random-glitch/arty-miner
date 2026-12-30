"""Phase-1 done condition: the golden model reproduces the genesis hash and
agrees with hashlib on every header, and the saved vectors are self-consistent.

Run with:  python3 -m unittest discover -s tests   (stdlib only, no pytest)
"""

from __future__ import annotations

import hashlib
import json
import os
import struct
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "ref"))

import sha256d as m  # noqa: E402

# Bitcoin/BCH genesis block header; nonce 2083236893 = 0x7c2bac1d, little-endian
# on the wire as bytes 76..79 = 1d ac 2b 7c.
GENESIS = bytes.fromhex(
    "01000000"
    + "00" * 32
    + "3ba3edfd7a7b12b27ac72c3e67768f617fc81bc3888a51323a9fb8aa4b1e5e4a"
    + "29ab5f49"
    + "ffff001d"
    + "1dac2b7c"
)
GENESIS_HASH = 0x000000000019D6689C085AE165831E934FF763AE46A2A6C172B3F1B60A8CE26F


class TestConstants(unittest.TestCase):
    def test_k_table(self):
        # SHA256("abc") fails immediately if any of the 64 round constants is
        # wrong or shifted, so this pins the table without restating it.
        digest = m.compress(m.IV, m.pad(b"abc", 24))
        self.assertEqual(
            struct.pack(">8I", *digest),
            hashlib.sha256(b"abc").digest(),
        )
        self.assertEqual(len(m.K), 64)

    def test_iv(self):
        self.assertEqual(m.IV, [0x6A09E667, 0xBB67AE85, 0x3C6EF372, 0xA54FF53A,
                                0x510E527F, 0x9B05688C, 0x1F83D9AB, 0x5BE0CD19])


class TestGolden(unittest.TestCase):
    def test_genesis(self):
        self.assertEqual(m.hash_number(m.hash_header(GENESIS)), GENESIS_HASH)

    def test_matches_hashlib(self):
        for _ in range(500):
            header = os.urandom(76) + struct.pack("<I", 0)
            self.assertEqual(
                m.hash_header(header),
                hashlib.sha256(hashlib.sha256(header).digest()).digest(),
            )

    def test_midstate_split(self):
        st, block2 = m.midstate(GENESIS)
        self.assertEqual(len(st), 8)
        self.assertEqual(len(block2), 64)
        self.assertEqual(block2[:16], GENESIS[64:80])
        self.assertEqual(block2[16], 0x80)
        self.assertEqual(block2[-8:], struct.pack(">Q", 640))
        self.assertEqual(m.inner_from_midstate(st, block2),
                         hashlib.sha256(GENESIS).digest())

    def test_nonce_is_little_endian_at_76(self):
        header = bytearray(GENESIS)
        header[76:80] = struct.pack("<I", 0xDEADBEEF)
        self.assertEqual(bytes(header[76:80]), b"\xef\xbe\xad\xde")
        self.assertEqual(m.check_nonce(bytes(header), 0xDEADBEEF),
                         m.hash_header(bytes(header)))

    def test_bits_to_target(self):
        self.assertEqual(m.bits_to_target(0x1D00FFFF),
                         0xFFFF << (8 * (0x1D - 3)))
        self.assertEqual(m.bits_to_target(0x03000001), 0x01)
        self.assertEqual(m.bits_to_target(0x207FFFFF),
                         0x7FFFFF << (8 * (0x20 - 3)))

    def test_finds_genesis_nonce(self):
        target = m.bits_to_target(0x1D00FFFF)
        hits = [n for n in range(2083236893 - 300, 2083236893 + 1)
                if m.meets_target(m.check_nonce(GENESIS, n), target)]
        self.assertEqual(hits, [2083236893])


class TestVectors(unittest.TestCase):
    def test_genesis_vector(self):
        with open(os.path.join(ROOT, "vectors", "genesis.json")) as f:
            v = json.load(f)
        header = bytes.fromhex(v["header"])
        self.assertEqual(m.hash_number(m.hash_header(header)), GENESIS_HASH)
        self.assertEqual(len(header), 80)

    def test_easy_jobs(self):
        path = os.path.join(ROOT, "vectors", "easy")
        names = sorted(n for n in os.listdir(path) if n.endswith(".json"))
        self.assertTrue(names, "no easy-target vectors generated")
        for name in names:
            with self.subTest(vector=name):
                with open(os.path.join(path, name)) as f:
                    v = json.load(f)
                header = bytearray.fromhex(v["header"])
                target = int(v["target"], 16)
                start = v["start_nonce"]
                expected = v["expected_nonce"]
                # exactly one hit in [start, expected], and it is expected
                hits = [n for n in range(start, expected + 1)
                        if m.meets_target(m.check_nonce(bytes(header), n), target)]
                self.assertEqual(hits, [expected])
                # the expected digest really meets the target
                digest = m.check_nonce(bytes(header), expected)
                self.assertTrue(m.meets_target(digest, target))
                self.assertEqual(digest.hex(), v["expected_digest"])
                # and the nonce before the window's start does not
                if start > 0:
                    self.assertFalse(m.meets_target(
                        m.check_nonce(bytes(header), start - 1), target))


if __name__ == "__main__":
    unittest.main()
