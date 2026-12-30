#!/usr/bin/env python3
"""Host UART probe: send the genesis JOB over the FPGA USB-UART and verify
the returned HIT against Python hashlib (docs/protocol.md).

Usage: scripts/fpga_probe.py <serial-port> [--timeout S]
Example: scripts/fpga_probe.py /dev/ttyUSB1
"""
import hashlib
import pathlib
import struct
import sys
import time

import serial

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "ref"))
import sha256d as m  # noqa: E402
import protocol as P  # noqa: E402  (framing lives in ref/protocol.py)

PORT_DEFAULT = "/dev/ttyUSB1"
BAUD = 115200

HEADER = bytes.fromhex(
    "0100000000000000000000000000000000000000000000000000000000000000"
    "000000003ba3edfd7a7b12b27ac72c3e67768f617fc81bc3888a51323a9fb8aa"
    "4b1e5e4a29ab5f49ffff001d1dac2b7c")
NONCE0 = 0x7C2BAAF1          # a few hundred nonces before the golden one
TARGET_BITS = 0x1d00ffff     # genesis compact target

FRAME_LEN = {0x83: 4, 0x81: 40, 0x82: 7}    # payload bytes per reply opcode


def frame(op: int, payload: bytes = b"") -> bytes:
    """0xA5 op payload cks - checksum excludes the sync byte (ref/protocol.py)."""
    return P.frame(op, payload)


def job_frame(midstate: bytes, tail: bytes, nonce0: int, target: int) -> bytes:
    return frame(0x01, midstate + tail + struct.pack("<I", nonce0)
                 + target.to_bytes(32, "big"))


class Reader:
    """Resyncing frame reader (0xA5 op payload cks, cks makes the byte-sum 0)."""

    def __init__(self, ser):
        self.ser = ser
        self.stats = {"stat": 0, "cks_bad": 0, "unknown": 0}

    def next_frame(self, deadline):
        while time.time() < deadline:
            b = self.ser.read(1)
            if not b or b[0] != 0xA5:
                continue
            op_b = self.ser.read(1)
            if not op_b:
                return None
            op = op_b[0]
            if op not in FRAME_LEN:
                self.stats["unknown"] += 1
                continue
            body = self.ser.read(FRAME_LEN[op] + 1)   # payload + cks
            if len(body) != FRAME_LEN[op] + 1:
                return None
            if (sum(bytes([op]) + body)) & 0xFF != 0:
                self.stats["cks_bad"] += 1
                continue
            return op, body[:-1]
        return None


def main():
    args = [a for a in sys.argv[1:]]
    timeout = 30.0
    if "--timeout" in args:
        i = args.index("--timeout")
        timeout = float(args[i + 1])
        del args[i:i + 2]
    port = args[0] if args else PORT_DEFAULT

    st, _ = m.midstate(HEADER)
    mid = struct.pack(">8I", *st)
    tail = HEADER[64:76]
    target = m.bits_to_target(TARGET_BITS)

    ser = serial.Serial(port, BAUD, timeout=1)
    time.sleep(0.1)
    ser.reset_input_buffer()
    print(f"opened {port} @ {BAUD}; JOB = {len(job_frame(mid, tail, NONCE0, target))} bytes")
    ser.write(job_frame(mid, tail, NONCE0, target))

    r = Reader(ser)
    deadline = time.time() + timeout
    want_hash = hashlib.sha256(hashlib.sha256(HEADER).digest()).digest()
    while time.time() < deadline:
        f = r.next_frame(deadline)
        if f is None:
            break
        op, pay = f
        if op == 0x83:
            print(f"ACK  nonce0={struct.unpack('<I', pay)[0]:#010x}")
        elif op == 0x82:
            r.stats["stat"] += 1
            if r.stats["stat"] % 5 == 1:
                sc = int.from_bytes(pay[1:5], "big")
                print(f"STAT status={pay[0]:#04x} scanned={sc}")
        elif op == 0x81:
            nonce = struct.unpack("<I", pay[0:4])[0]
            digest = pay[4:36]
            scanned = int.from_bytes(pay[36:40], "big")
            print(f"HIT  nonce={nonce:#010x} scanned={scanned}")
            print(f"     hash={digest.hex()}")
            ok = digest == want_hash and nonce == 0x7C2BAC1D
            print("PASS: hardware genesis match, hashlib-verified" if ok
                  else "FAIL: wrong hash/nonce")
            print(f"(stats {r.stats})")
            return 0 if ok else 1
    print(f"FAIL: no HIT before timeout (stats {r.stats})")
    return 1


def compact_target(bits):
    """Same rule the golden model uses (Bitcoin compact form)."""
    nbytes = bits >> 24
    mant = bits & 0x7FFFFF
    val = mant << (8 * (nbytes - 3))
    return val


if __name__ == "__main__":
    sys.exit(main())
