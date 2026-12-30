"""UART link to one miner board (docs/protocol.md v1).

Framing comes from ref/protocol.py so the checksum rule cannot drift: the
checksum covers opcode+payload and NOT the 0xA5 sync byte.
"""
from __future__ import annotations

import os
import pathlib
import struct
import sys
import time

import serial

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "ref"))
import protocol as P  # noqa: E402

BAUD = 115200


class LinkError(RuntimeError):
    pass


class FpgaLink:
    def __init__(self, port: str, log=print, baud: int = BAUD):
        self.port = port
        self.log = log
        self.baud = baud
        self.ser: serial.Serial | None = None
        self._buf = bytearray()
        self.stats = {"cks_bad": 0, "unknown": 0, "resync": 0}

    # ---------------------------------------------------------------- port
    def open(self, settle: float = 0.15):
        self.close()
        self.ser = serial.Serial(self.port, self.baud, timeout=0.05)
        time.sleep(settle)                    # board re-enumerates on load
        self.ser.reset_input_buffer()
        self._buf.clear()
        return self

    def close(self):
        if self.ser is not None:
            try:
                self.ser.close()
            finally:
                self.ser = None

    @property
    def is_open(self) -> bool:
        return self.ser is not None and self.ser.is_open

    def _write(self, data: bytes):
        if not self.is_open:
            raise LinkError(f"{self.port}: not open")
        try:
            self.ser.write(data)
            self.ser.flush()
        except (serial.SerialException, OSError) as exc:
            raise LinkError(f"{self.port}: write failed: {exc}") from exc

    # ------------------------------------------------------------- commands
    def send_job(self, mid: bytes, tail: bytes, nonce0: int, target: int):
        if len(mid) != 32 or len(tail) != 12:
            raise ValueError("mid must be 32 bytes, tail 12")
        payload = (mid + tail + struct.pack("<I", nonce0 & 0xFFFFFFFF)
                   + int(target).to_bytes(32, "big"))
        self._write(P.frame(P.OP_JOB, payload))

    def send_halt(self):
        self._write(P.frame(P.OP_HALT, b""))

    def send_statreq(self):
        self._write(P.frame(P.OP_STATREQ, b""))

    # ---------------------------------------------------------------- reads
    def poll(self, deadline: float):
        """Yield (op, payload) frames until `deadline` (time.monotonic)."""
        while True:
            frames = list(self._parse())
            for f in frames:
                yield f
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            if self.ser is None:
                raise LinkError(f"{self.port}: not open")
            try:
                chunk = self.ser.read(max(1, min(64, self.ser.in_waiting or 1)))
            except (serial.SerialException, OSError) as exc:
                raise LinkError(f"{self.port}: read failed: {exc}") from exc
            if chunk:
                self._buf += chunk

    def _parse(self):
        """Pull every complete frame out of the buffer; resync on garbage."""
        lens = {P.OP_ACK: P.PAYLOAD_LEN[P.OP_ACK], P.OP_HIT: P.PAYLOAD_LEN[P.OP_HIT],
                P.OP_STAT: P.PAYLOAD_LEN[P.OP_STAT]}
        while True:
            i = self._buf.find(P.SYNC)
            if i < 0:
                if len(self._buf) > 512:
                    self._buf.clear()
                return
            if i:
                self.stats["resync"] += len(self._buf[:i])
                del self._buf[:i]
            if len(self._buf) < 3:
                return
            op = self._buf[1]
            if op not in lens:
                self.stats["unknown"] += 1
                del self._buf[0]
                continue
            total = 2 + lens[op] + 1
            if len(self._buf) < total:
                return
            frame = bytes(self._buf[:total])
            del self._buf[:total]
            if not P.check(frame):
                self.stats["cks_bad"] += 1
                continue
            yield op, frame[2:-1]

    def wait_ack(self, nonce0: int, timeout: float = 0.5) -> bool:
        """Wait for the ACK that echoes this job; True if it arrived."""
        deadline = time.monotonic() + timeout
        for op, pay in self.poll(deadline):
            if op == P.OP_ACK and struct.unpack("<I", pay)[0] == (nonce0 & 0xFFFFFFFF):
                return True
        return False


def decode_hit(pay: bytes):
    nonce = struct.unpack("<I", pay[0:4])[0]
    return nonce, pay[4:36], int.from_bytes(pay[36:40], "big")


def decode_stat(pay: bytes):
    status = pay[0]
    scanned = int.from_bytes(pay[1:5], "big")
    temp_raw = int.from_bytes(pay[5:7], "big")
    # HAS_XADC=0 ties the field to 0; report "no sensor" rather than -273 C
    temp_c = None if temp_raw == 0 else round(temp_raw * 503.975 / 8192 - 273.15, 1)
    return {"busy": bool(status & 1), "hit": bool(status & 2),
            "scanned": scanned, "temp_raw": temp_raw, "temp_c": temp_c}


def by_id_path(serial: str) -> str:
    """Where udev puts a Digilent board's UART, plugged in or not."""
    return f"/dev/serial/by-id/usb-Digilent_Digilent_USB_Device_{serial}-if01-port0"


def by_id_ports() -> dict[str, str]:
    """serial-by-id paths on this box, keyed by the FTDI serial string."""
    import re
    pat = re.compile(r"usb-Digilent_Digilent_USB_Device_(\w+)-if01-port0$")
    out = {}
    d = pathlib.Path("/dev/serial/by-id")
    if not d.is_dir():
        return out
    for p in sorted(d.iterdir()):
        m = pat.search(p.name)
        if m:
            out[m.group(1)] = str(p)
    return out
