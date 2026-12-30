"""Generate the phase-1 test vectors the RTL testbench reads.

    python3 tools/gen_vectors.py

Writes:
  vectors/genesis.json        the genesis header, its nonce and hash
  vectors/easy/job-NN.json    low-difficulty jobs with exactly one hit in a
                              known nonce window, so a simulation can find the
                              answer in a few hundred clocks instead of 2^32

Every vector is re-checked with hashlib before it is written.
"""

from __future__ import annotations

import hashlib
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "ref"))

import sha256d as m  # noqa: E402

GENESIS = bytes.fromhex(
    "01000000"
    + "00" * 32
    + "3ba3edfd7a7b12b27ac72c3e67768f617fc81bc3888a51323a9fb8aa4b1e5e4a"
    + "29ab5f49"
    + "ffff001d"
    + "1dac2b7c"
)

# 16 leading zero bits: target = 2^240 - 1, so a hit every ~65 536 nonces and
# a short nonce window contains exactly one.
EASY_TARGET = (1 << 240) - 1
WINDOW_BACK = 500


def genesis_vector() -> dict:
    assert m.hash_header(GENESIS) == m.dsha256(GENESIS)
    return {
        "name": "genesis",
        "note": "Bitcoin/BCH genesis block; nonce 2083236893 = 0x7c2bac1d LE at bytes 76..79",
        "header": GENESIS.hex(),
        "midstate": [f"{w:08x}" for w in m.midstate(GENESIS)[0]],
        "block2": m.midstate(GENESIS)[1].hex(),
        "target": f"{m.bits_to_target(0x1D00FFFF):064x}",
        "start_nonce": 2083236893 - 300,
        "expected_nonce": 2083236893,
        "expected_digest": m.hash_header(GENESIS).hex(),
        "expected_hash_number": f"{m.hash_number(m.hash_header(GENESIS)):064x}",
    }


def make_header(i: int, nbits: int) -> bytes:
    """Deterministic 80-byte header for easy job i (nonce field left zero)."""
    seed = hashlib.sha256(b"arty-miner/easy/%d" % i).digest()
    body = bytearray(seed)  # 32 bytes: version + prevhash
    while len(body) < 76:
        seed = hashlib.sha256(seed).digest()
        body += seed
    body = bytearray(body[:76])
    body[68:72] = struct.pack("<I", 1700000000 + i)   # ntime
    body[72:76] = struct.pack("<I", nbits)            # nbits (cosmetic here)
    return bytes(body) + b"\x00\x00\x00\x00"


def easy_vector(i: int) -> dict:
    header = make_header(i, 0x1D00FFFF)
    nonce, digest = 0, None
    while True:
        header = header[:76] + struct.pack("<I", nonce)
        digest = m.check_nonce(header, nonce)
        if m.meets_target(digest, EASY_TARGET):
            break
        nonce += 1
    assert digest == m.dsha256(header)
    st, block2 = m.midstate(header)
    return {
        "name": f"easy-{i:02d}",
        "note": "synthetic easy-target job; exactly one hit in the window",
        "header": header.hex(),
        "midstate": [f"{w:08x}" for w in st],
        "block2": block2.hex(),
        "target": f"{EASY_TARGET:064x}",
        "start_nonce": max(0, nonce - WINDOW_BACK),
        "expected_nonce": nonce,
        "expected_digest": digest.hex(),
        "expected_hash_number": f"{m.hash_number(digest):064x}",
    }


def main() -> None:
    vec = os.path.join(ROOT, "vectors")
    easy = os.path.join(vec, "easy")
    os.makedirs(easy, exist_ok=True)

    g = genesis_vector()
    with open(os.path.join(vec, "genesis.json"), "w") as f:
        json.dump(g, f, indent=2)
        f.write("\n")
    print("wrote vectors/genesis.json")

    for i in range(1, 4):
        v = easy_vector(i)
        with open(os.path.join(easy, f"job-{i:02d}.json"), "w") as f:
            json.dump(v, f, indent=2)
            f.write("\n")
        print(f"wrote vectors/easy/job-{i:02d}.json  nonce={v['expected_nonce']}")


if __name__ == "__main__":
    main()
