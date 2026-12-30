# arty-miner UART protocol v1

Host <-> FPGA over the Arty FT2232H USB-UART (`ttyUSB1`). All logic lives in the
core-clock domain (MMCM output, default 12.5 MHz); the baud divider is derived
from that clock, so the UART stays exactly on-baud whenever the core does.

- **Line:** 115200 baud, 8N1, idle high. UART_DIV parameter = 109 at a 12.5 MHz
  core clock (114 678 bd, -0.45 %). If phase 6 re-picks the core clock, change
  UART_DIV, not the host.
- **Direction:** host sends *commands* (opcode bit7 = 0), FPGA sends *replies*
  (opcode bit7 = 1). Simple half-duplex courtesy: the host waits for the reply
  it needs (ACK for a job, everything is async otherwise) - the link cannot
  collide (FTDI has separate TX/RX buffers).

## Frame

    0xA5  opcode  payload...  cks

- Fixed length per opcode; no escaping, no COBS.
- `cks` = two's complement of the sum of all preceding bytes, i.e. an unsigned
  8-bit sum over `opcode + payload + cks` equals 0.
- **Endianness:** multi-byte fields use the same order as the block header /
  hashlib: midstate and hash are 32 bytes = digest words a..h, each MSB first
  (a HIT `hash` compares byte-equal to `hashlib...digest()`); `nonce` is a
  little-endian uint32 exactly as serialized in a block header; `target` and
  `scanned` are big-endian.
- **Resync (RX):** discard bytes until 0xA5; unknown opcode -> resync (back to
  hunting for 0xA5); bad checksum -> drop and resync; 30 character times of
  line idle mid-frame -> discard the partial frame. Power-on junk is the only
  expected resync cause (FTDI USB-serial itself does not corrupt).

## Commands (host -> FPGA)

| op | name | payload | frame len |
|---|---|---|---|
| 0x01 | JOB | mid[32] tail[12] nonce0[4 LE] target[32 BE] | 83 |
| 0x03 | HALT | - | 3 |
| 0x04 | STATREQ | - | 3 |

- **JOB** latches the whole payload on its last byte and starts a scan of
  nonces `nonce0, nonce0+1, ...` (nonce0 must be the *header-order* first nonce
  to try). `mid` = midstate of header bytes 0..63; `tail` = header bytes
  64..75 in header order (last 4 B of merkle root, ntime, nbits); `target` =
  hash-number form, the BE integer the byte-reversed digest is checked against
  (`int.from_bytes(hashlib_digest[::-1], 'big') <= target`).
  A JOB while busy preempts: the old scan dies, the new one starts at its
  own nonce0 (no partial-result carry).
- **HALT** stops the scan; busy clears; a latched HIT remains readable in
  status until the next JOB.
- **STATREQ** emits one STAT immediately (the 1 s auto-report keeps running
  regardless).

## Replies (FPGA -> host)

| op | name | payload | frame len |
|---|---|---|---|
| 0x83 | ACK | nonce0[4 LE] (echo) | 7 |
| 0x81 | HIT | nonce[4 LE] hash[32] scanned[4 BE] | 43 |
| 0x82 | STAT | status[1] scanned[4 BE] temp_raw[2 BE] | 10 |

- **ACK** follows every accepted JOB (after the last payload byte). The host
  treats a missing ACK within ~50 ms as a link/board fault.
- **HIT** is sent per hit; the scan then *stops* (the host decides: re-job with
  nonce0 = hit+1 to keep mining, typical for solo "one block at a time").
  `hash` is the final double-SHA256 digest in hashlib byte order; the host
  must re-verify it with hashlib before submitting anything.
- **STAT** every 1 s (and on STATREQ). `status`: bit0 = busy (scanning),
  bit1 = hit latched. `scanned` = nonces tried since the JOB started (wraps at
  2^32). `temp_raw` = raw XADC on-die sensor, 13-bit value left-aligned in 16
  bits; degC = raw * 503.975/8192 - 273.15.

## Reference host framing (Python)

The checksum covers the opcode and payload only — **not** the 0xA5 sync byte,
so `op + payload + cks == 0 (mod 256)`. This is `ref/protocol.py`; use it
rather than re-deriving it (a host that sums the sync byte is off by 0xA5 and
every frame is dropped):

    def frame(op, payload=b""):
        body = bytes([op]) + payload
        return bytes([0xA5]) + body + bytes([(-sum(body)) & 0xFF])

    JOB  = frame(0x01, mid + tail + struct.pack("<I", n0) + target.to_bytes(32, "big"))
    HIT  -> nonce, digest, scanned = struct.unpack("<I", p[0:4]), p[4:36], struct.unpack(">I", p[36:40])
    STAT -> busy, hit = p[0] & 1, (p[0] >> 1) & 1; scanned, temp = ...
