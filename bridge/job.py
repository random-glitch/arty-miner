"""Stratum job -> FPGA job for BCH (SHA256d, no segwit).

Field encoding, verified against live pools and the chain (see the tests):

  version, ntime, nbits
      mining.notify carries each as a hex *number* in big-endian order:
      version 0x20000000 arrives as "20000000", ntime 1795257796 as
      "6b0175c4".  The 80-byte header stores them LITTLE-endian, so every one
      of them is reversed on the way in.  (Writing the notify bytes verbatim
      was a real bug: three header fields byte-swapped => every hash wrong.)

  prevhash
      the same rule applied per 32-bit word: header_prev = swap_words(prevhash)
      (self-inverse).  Confirmed twice against the live chain tip.

  merkle
      the coinbase is leaf 0, so every branch hash is appended on the right:
      root = dsha(root || branch[i]).

  nonce / submit
      the header stores the nonce little-endian; mining.submit carries the
      number as 8 hex digits (the same form the pool uses for ntime).

Target: the FPGA compares the byte-reversed digest (the "hash number") against
the share target, which is the standard Bitcoin test, so
share_target = diff1 / pool_difficulty.
"""
from __future__ import annotations

import hashlib
import pathlib
import struct
import sys
import time
from dataclasses import dataclass, field
from fractions import Fraction

# the pure-python compression function: hashlib cannot expose the midstate
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "ref"))
import sha256d as _ref  # noqa: E402

DIFF1 = 0xFFFF << 208           # difficulty-1 target (0x00000000FFFF0000..)


def dsha(b: bytes) -> bytes:
    return hashlib.sha256(hashlib.sha256(b).digest()).digest()


def swap_words(b: bytes) -> bytes:
    """Reverse the bytes inside each 4-byte word (stratum's 'swap_256')."""
    return b"".join(b[i:i + 4][::-1] for i in range(0, len(b) - 3, 4))


def prevhash_to_header(ph: bytes) -> bytes:
    """notify prevhash -> block-header previous-hash field (self-inverse).

    Verified against live jobs: a viabtc notify carried 5a7e3301..0000 for tip
    0197871c..e3301, and swap_words(prevhash) is exactly reverse(tip display).
    A full 32-byte reversal is NOT correct.
    """
    if len(ph) != 32:
        raise ValueError("prevhash must be 32 bytes")
    return swap_words(ph)


def target_from_diff(diff) -> int:
    """Biggest hash number that counts as a share at this pool difficulty."""
    d = Fraction(str(diff))
    if d <= 0:
        raise ValueError("difficulty must be positive")
    return int(Fraction(DIFF1) / d)


@dataclass
class Job:
    job_id: str
    prevhash: bytes          # as sent by the pool (notify form)
    coinb1: bytes
    coinb2: bytes
    merkle_branch: list[bytes]
    version: int             # the number, not the bytes
    nbits: int
    ntime: int
    clean: bool
    extranonce1: bytes
    extranonce2_size: int
    received_at: float = field(default_factory=time.time)

    @classmethod
    def from_notify(cls, params, extranonce1: bytes, extranonce2_size: int) -> "Job":
        if len(params) < 9:
            raise ValueError(f"bad mining.notify params: {params!r}")
        (job_id, prevhash, coinb1, coinb2, branch, version, nbits, ntime,
         clean) = params[:9]
        if not isinstance(branch, list):
            raise ValueError("merkle_branch must be a list")
        return cls(
            job_id=job_id,
            prevhash=bytes.fromhex(prevhash),
            coinb1=bytes.fromhex(coinb1),
            coinb2=bytes.fromhex(coinb2),
            merkle_branch=[bytes.fromhex(h) for h in branch],
            version=int(version, 16),
            nbits=int(nbits, 16),
            ntime=int(ntime, 16),
            clean=bool(clean),
            extranonce1=bytes(extranonce1),
            extranonce2_size=int(extranonce2_size),
        )

    # ------------------------------------------------------------------ work
    def coinbase(self, en2: bytes) -> bytes:
        if len(en2) != self.extranonce2_size:
            raise ValueError(f"extranonce2 must be {self.extranonce2_size} bytes")
        return self.coinb1 + self.extranonce1 + en2 + self.coinb2

    def merkle_root(self, en2: bytes) -> bytes:
        root = dsha(self.coinbase(en2))
        for h in self.merkle_branch:
            root = dsha(root + h)          # append on the right: coinbase is leaf 0
        return root

    def header(self, en2: bytes, ntime: int, nonce: int) -> bytes:
        """The 80-byte header the FPGA hashes (all numeric fields LE)."""
        return (int(self.version).to_bytes(4, "little")
                + prevhash_to_header(self.prevhash)
                + self.merkle_root(en2)
                + (int(ntime) & 0xFFFFFFFF).to_bytes(4, "little")
                + int(self.nbits).to_bytes(4, "little")
                + (nonce & 0xFFFFFFFF).to_bytes(4, "little"))

    def midstate_tail(self, en2: bytes, ntime: int):
        """The two pieces the FPGA wants: midstate of bytes 0..63, tail 64..75.

        The midstate is the RAW state after compressing block 1, not
        hashlib.sha256(hdr[:64]) - that is the finished hash of a 64-byte
        message (it has already absorbed a padding block and the length).
        The RTL continues from this state with block 2 and its own padding.
        """
        hdr = self.header(en2, ntime, 0)
        state = _ref.compress(_ref.IV, hdr[:64])
        return struct.pack(">8I", *state), hdr[64:76]

    def block_target(self) -> int:
        nbytes = (self.nbits >> 24) & 0xFF
        mant = self.nbits & 0x7FFFFF
        if nbytes < 3:
            return mant >> (8 * (3 - nbytes))
        return mant << (8 * (nbytes - 3))

    def share_params(self, user: str, en2: bytes, ntime: int, nonce: int):
        """mining.submit params: numbers as hex, never raw little-endian bytes."""
        return [user, self.job_id, en2.hex(),
                f"{int(ntime) & 0xFFFFFFFF:08x}",
                f"{nonce & 0xFFFFFFFF:08x}"]
