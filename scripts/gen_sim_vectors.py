#!/usr/bin/env python3
"""Emit RTL-testbench case tables (whitespace: mid tail nonce0 tgt expnonce
exp_hash_number) from the golden vectors, plus a fuzz table of N random
headers with an all-ones target (immediate hit, digest checked exactly).

Run:  python3 scripts/gen_sim_vectors.py [N]   (default N=1000)
"""
import json
import pathlib
import random
import struct
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ref"))
import sha256d as m  # noqa: E402

OUT = ROOT / "sim"
OUT.mkdir(exist_ok=True)


def hx(v, width):
    """Accept an int or an already-hex string, emit fixed-width lowercase hex."""
    return v if isinstance(v, str) else f"{v:0{width}x}"


def row(mid, tail_hex, nonce0, tgt, expn, expd):
    words = "".join(w for w in mid)  # 8 x u32 hex, word order as packed
    return (f"{words} {tail_hex} {hx(nonce0, 8)} {hx(tgt, 64)} "
            f"{hx(expn, 8)} {hx(expd, 64)}\n")


def from_json(path):
    v = json.load(open(path))
    header = bytes.fromhex(v["header"])
    block2 = bytes.fromhex(v["block2"])
    tail = block2[:12].hex()
    # vectors pin nonce into the header; the scan job starts at start_nonce
    tgt = int(v["target"], 16)
    return row(v["midstate"], tail, v["start_nonce"], tgt,
               v["expected_nonce"], v["expected_hash_number"])


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 1000
    cases = []
    cases.append(from_json(ROOT / "vectors" / "genesis.json"))
    for p in sorted((ROOT / "vectors" / "easy").glob("job-*.json")):
        cases.append(from_json(p))
    (OUT / "cases.tbl").write_text("".join(cases))

    rng = random.Random(4242)
    lines = []
    for _ in range(n):
        hdr = bytes(rng.getrandbits(8) for _ in range(80))
        st, b2 = m.midstate(hdr)
        mid = [f"{w:08x}" for w in st]
        digest = m.hash_header(hdr)
        lines.append(row(mid, b2[:12].hex(),
                         int.from_bytes(hdr[76:80], "little"),
                         (1 << 256) - 1,
                         int.from_bytes(hdr[76:80], "little"),
                         f"{m.hash_number(digest):064x}"))
    (OUT / "fuzz.tbl").write_text("".join(lines))
    print(f"wrote {len(cases)} cases + {n} fuzz rows to {OUT}/")


if __name__ == "__main__":
    main()
