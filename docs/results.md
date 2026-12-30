# arty-miner measured results

All measurements taken on physical **Digilent Arty A7-35T** and **Basys3**
boards built with the open-source Xilinx 7-series toolchain (`yosys` 0.71 +
`nextpnr-himbaechel/xilinx` + `prjxray` bitgen — no Vivado).

## Multi-lane core (current, 44.44 MHz, `--placer static`)

| board | lanes | LUTX | fmax post-route | measured |
|---|---|---|---|---|
| Arty A7-35T | 6 | 16,654 | 52.07 MHz (PASS @ 44.44) | **2.020 MH/s** |
| Basys3 | 8 | 21,300 | 45.47 MHz (PASS @ 44.44) | **2.694 MH/s** |
| **total** | | | | **4.714 MH/s** |

Throughput = `LANES * f / 131` (64 inner + 64 outer rounds + 3 clocks). The
serial core below needed 19 clocks at 12.5 MHz = 0.625 MH/s, so the multi-lane
core delivers 3.2x (Arty) and 4.3x (Basys3) per board, or 7.5x across the pair.

Margins: the 6-lane Arty has 17% timing headroom; the 8-lane Basys3 has 2.3%,
and an 8-lane netlist on the Arty has only 0.3% (44.58 vs 44.44 MHz). If a
board ever reports a bad digest, rebuild at `CLKOUT0_DIV=20` (40 MHz) for ~9%
less throughput and 6x the timing margin.

Three root causes unlocked this speedup:
- `nextpnr --placer static` (default in `scripts/arty_build.sh`): the HeAP
  placer stalled at 16–30k overused wires on every lane count, whereas `static`
  routes 4 lanes in 17 iterations and 8 lanes in 33–45. The apparent "9.4k LUTX
  wall" was the placer, not the fabric.
- Parameterised `CLKOUT0_DIV` (core = `800 MHz / div`) with `UART_DIV` and
  `STAT_CYC` rescaled automatically; at the old 12.5 MHz clock, the lane core
  measured only 0.19 MH/s.
- Fixed a 25-bit `STAT_CYC` counter overflow above ~33.5 MHz where the 1 s STAT
  tick stopped firing (causing the board to hash while reporting `scanned=0`).

## Serial core (previous implementation, U=8, 12.5 MHz)

| metric | value |
|---|---|
| fmax, post-placement | 14.44 MHz |
| fmax, post-route | **12.09 MHz (FAIL at 12.50)** |
| SLICE_LUTX | 9,409 (~23% of the 35T fabric; nextpnr reports 14% against its substituted `xc7a50t` die) |
| SLICE_FFX | 5,298 |
| CARRY4 | 421 |
| clocks/nonce | `2 * (64/8) + 3 = 19` |
| **measured hashrate** | **0.625 MH/s** (0.658 theoretical) |

## Correctness on silicon

| test | result |
|---|---|
| `fpga_probe.py` genesis job | PASS — nonce `0x7c2bac1d`, scanned 301, digest verified with `hashlib` |
| bridge + local fake pool (diff 1e-8) | 926 hits, 926 accepted, 0 rejected, 0 bad digests |
| UART framing | 0 checksum errors, 0 unknown opcodes across all runs |
| live Stratum v1 pool (diff 0.01) | 8 shares submitted, **8 accepted, 0 rejected** (6-min verification run) |

### Stratum byte-order bug caught on live pool

The first live share was rejected as `low difficulty share`: `version`, `ntime`,
and `nbits` arrive in `mining.notify` as big-endian hex numbers, whereas the
80-byte block header stores them little-endian — and `mining.submit` expects
nonce as a big-endian hex string rather than raw header byte order. Fixed and
pinned by a golden regression test captured from a live `(notify, chain tip)`
pair in `tests/test_bridge.py` (a self-consistent fake pool cannot catch a
symmetric byte-order bug).
