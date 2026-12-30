"""Golden reference model for arty-miner: SHA256d over an 80-byte block header.

Pure-Python from first principles (the compression function is written out, not
pulled from hashlib) because the FPGA and this model must agree on the *midstate*
- the 8-word state after block 1 - which hashlib never exposes. hashlib is used
only in tests, to cross-check the final double-hash.

Byte order conventions
----------------------
* Headers and digests here are `bytes` in WIRE order (what goes on the network).
* A digest's "hash number" is the digest reversed and read big-endian: this is
  the number that must be <= target, i.e. leading zero BYTES in the familiar
  displayed form.
* Words inside SHA-256 are big-endian per FIPS 180-4; the midstate handed to
  the FPGA is 8 x u32, already in the order the RTL consumes them.

Midstate rule
-------------
80-byte header -> inner SHA-256 sees two blocks:
  block 1 = bytes 0..63   (version, prevhash, merkle[0:28])  -> midstate
  block 2 = bytes 64..79 + 0x80 + 0x00.. + len(0x0320)       (64 bytes)
The FPGA is given the midstate + the last 16 bytes of the header and re-does
block 2 for every nonce, then one full compression of
(digest || 0x80 || zeros || len(0x0100)) from the IV.
"""

from __future__ import annotations

import struct

K = [
    0x428A2F98, 0x71374491, 0xB5C0FBCF, 0xE9B5DBA5, 0x3956C25B, 0x59F111F1,
    0x923F82A4, 0xAB1C5ED5, 0xD807AA98, 0x12835B01, 0x243185BE, 0x550C7DC3,
    0x72BE5D74, 0x80DEB1FE, 0x9BDC06A7, 0xC19BF174, 0xE49B69C1,
    0xEFBE4786, 0x0FC19DC6, 0x240CA1CC, 0x2DE92C6F, 0x4A7484AA, 0x5CB0A9DC,
    0x76F988DA, 0x983E5152, 0xA831C66D, 0xB00327C8, 0xBF597FC7, 0xC6E00BF3,
    0xD5A79147, 0x06CA6351, 0x14292967, 0x27B70A85, 0x2E1B2138, 0x4D2C6DFC,
    0x53380D13, 0x650A7354, 0x766A0ABB, 0x81C2C92E, 0x92722C85, 0xA2BFE8A1,
    0xA81A664B, 0xC24B8B70, 0xC76C51A3, 0xD192E819, 0xD6990624, 0xF40E3585,
    0x106AA070, 0x19A4C116, 0x1E376C08, 0x2748774C, 0x34B0BCB5, 0x391C0CB3,
    0x4ED8AA4A, 0x5B9CCA4F, 0x682E6FF3, 0x748F82EE, 0x78A5636F, 0x84C87814,
    0x8CC70208, 0x90BEFFFA, 0xA4506CEB, 0xBEF9A3F7, 0xC67178F2,
]

IV = [
    0x6A09E667, 0xBB67AE85, 0x3C6EF372, 0xA54FF53A,
    0x510E527F, 0x9B05688C, 0x1F83D9AB, 0x5BE0CD19,
]

MASK = 0xFFFFFFFF


def _rotr(x: int, n: int) -> int:
    return ((x >> n) | (x << (32 - n))) & MASK


def compress(state: list[int], block: bytes) -> list[int]:
    """One SHA-256 compression. `state` is 8 words, `block` is exactly 64 bytes."""
    assert len(block) == 64
    w = list(struct.unpack(">16I", block))
    for i in range(16, 64):
        s0 = _rotr(w[i - 15], 7) ^ _rotr(w[i - 15], 18) ^ (w[i - 15] >> 3)
        s1 = _rotr(w[i - 2], 17) ^ _rotr(w[i - 2], 19) ^ (w[i - 2] >> 10)
        w.append((w[i - 16] + s0 + w[i - 7] + s1) & MASK)

    a, b, c, d, e, f, g, h = state
    for i in range(64):
        S1 = _rotr(e, 6) ^ _rotr(e, 11) ^ _rotr(e, 25)
        ch = (e & f) ^ (~e & MASK & g)
        t1 = (h + S1 + ch + K[i] + w[i]) & MASK
        S0 = _rotr(a, 2) ^ _rotr(a, 13) ^ _rotr(a, 22)
        maj = (a & b) ^ (a & c) ^ (b & c)
        t2 = (S0 + maj) & MASK
        h, g, f, e = g, f, e, (d + t1) & MASK
        d, c, b, a = c, b, a, (t1 + t2) & MASK

    return [(s + v) & MASK for s, v in zip(state, [a, b, c, d, e, f, g, h])]


def pad(msg: bytes, bitlen: int) -> bytes:
    """SHA-256 padding of `msg` whose length is `bitlen` bits (total length field)."""
    out = bytearray(msg)
    out.append(0x80)
    while len(out) % 64 != 56:
        out.append(0x00)
    out += struct.pack(">Q", bitlen)
    return bytes(out)


def midstate(header: bytes) -> tuple[list[int], bytes]:
    """Split an 80-byte header. Returns (state after block 1, padded block 2).

    Block 2 is what the FPGA recomputes per nonce: bytes 64..79 + 0x80 +
    zero padding + 640-bit length, already padded to exactly 64 bytes.
    """
    assert len(header) == 80
    st = compress(IV, header[0:64])
    block2 = pad(header[64:80], 640)
    assert len(block2) == 64
    return st, block2


def inner_from_midstate(st: list[int], block2: bytes) -> bytes:
    """Inner SHA-256 digest (32 bytes, wire/big-endian-word order) given midstate."""
    return struct.pack(">8I", *compress(st, block2))


def dsha256(msg: bytes) -> bytes:
    """Full double-SHA256, wire-order digest (what hashlib produces)."""
    import hashlib

    return hashlib.sha256(hashlib.sha256(msg).digest()).digest()


def hash_number(digest: bytes) -> int:
    """The 256-bit number a digest represents (digest reversed, big-endian)."""
    return int.from_bytes(digest[::-1], "big")


def bits_to_target(bits: int) -> int:
    """Compact 'nBits' n -> 256-bit target."""
    exponent = bits >> 24
    mantissa = bits & 0x7FFFFF
    if exponent <= 3:
        mantissa >>= 8 * (3 - exponent)
        return mantissa
    return mantissa << (8 * (exponent - 3))


def meets_target(digest: bytes, target: int) -> bool:
    return hash_number(digest) <= target


def hash_header(header: bytes) -> bytes:
    """SHA256d of an 80-byte header via the midstate path (same result as dsha256)."""
    st, block2 = midstate(header)
    inner = inner_from_midstate(st, block2)
    outer = compress(IV, pad(inner, 256))
    return struct.pack(">8I", *outer)


def check_nonce(header: bytes, nonce: int) -> bytes:
    """Patch `nonce` (u32) into bytes 76..79 and hash. FPGA-equivalent path."""
    return hash_header(header[:76] + struct.pack("<I", nonce))
