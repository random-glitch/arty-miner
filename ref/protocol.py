"""arty-miner UART framing (docs/protocol.md), one source of truth.

The checksum covers the OPCODE and PAYLOAD only - the 0xA5 sync byte is not
summed, so `op + payload + cks == 0 (mod 256)`.  The RTL's RX state machine
starts its running sum at the opcode (rtl/miner_top.v, sum_q <= byte_rx in the
opcode state); a host that sums the sync byte too is off by 0xA5 and every
frame is dropped as a bad checksum.
"""

SYNC = 0xA5
OP_JOB, OP_HALT, OP_STATREQ = 0x01, 0x03, 0x04
OP_ACK, OP_HIT, OP_STAT = 0x83, 0x81, 0x82

PAYLOAD_LEN = {OP_JOB: 80, OP_HALT: 0, OP_STATREQ: 0,
               OP_ACK: 4, OP_HIT: 40, OP_STAT: 7}


def frame(op: int, payload: bytes = b"") -> bytes:
    """0xA5 | op | payload | cks, with cks over op+payload (not the 0xA5)."""
    if len(payload) != PAYLOAD_LEN[op]:
        raise ValueError(f"op {op:#04x} takes {PAYLOAD_LEN[op]} payload bytes, "
                         f"got {len(payload)}")
    body = bytes([op]) + payload
    return bytes([SYNC]) + body + bytes([(-sum(body)) & 0xFF])


def check(frame_bytes: bytes) -> bool:
    """True if the frame's opcode+payload+cks sum to zero (sync excluded)."""
    return len(frame_bytes) >= 3 and (sum(frame_bytes[1:]) & 0xFF) == 0
