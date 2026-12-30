# arty-miner

Open-source Xilinx Artix-7 FPGA synthesis, timing-closure, and hardware/software co-verification project built around a multi-lane SHA-256d accelerator targeting **Digilent Arty A7-35T** and **Basys3** boards using **100% open-source FPGA tooling** (`yosys` + `nextpnr-himbaechel/xilinx` + `prjxray` + `openFPGALoader` — no Vivado).

Includes parameterised Verilog RTL (`rtl/`), Icarus Verilog testbenches (`sim/`), a deterministic binary UART framing protocol (`docs/protocol.md`), a Python golden reference model (`ref/`), and a multi-board Stratum v1 host bridge with in-process validating pool (`bridge/`).

*(This is an FPGA architecture, open-toolchain timing-closure, and verification engineering project — not an economic mining rig.)*

## Measured Silicon Results

Built with `yosys` 0.71, mainline `nextpnr-himbaechel` (`xilinx` uarch), and `prjxray` bitgen, running at **44.44 MHz** (`--placer static`):

| Board | Lanes | LUTX | Post-route Fmax | Measured throughput |
|---|---|---|---|---|
| Digilent Arty A7-35T (`xc7a35tcsg324-1`) | 6 | 16,654 | **52.07 MHz** (17% margin @ 44.44 MHz) | **2.020 MH/s** |
| Digilent Basys3 (`xc7a35tcpg236-1`) | 8 | 21,300 | **45.47 MHz** (2.3% margin @ 44.44 MHz) | **2.694 MH/s** |
| **Combined two-board rig** | 14 | — | PASS | **4.714 MH/s** (7.5x vs serial core) |

### Silicon & end-to-end verification
- **Genesis block probe (`scripts/fpga_probe.py`):** PASS on hardware — returned exact nonce `0x7c2bac1d` after 301 scanned nonces, digest verified against Python `hashlib`.
- **Bridge + local validating pool (`diff 1e-8`):** 926 / 926 hits accepted, 0 bad digests, 0 UART checksum or framing errors.
- **Live Stratum v1 pool (`diff 0.01`):** 8 / 8 shares accepted, 0 rejected over a 6-minute verification run.

## Architecture

```text
Stratum v1 Pool <──TCP──> bridge/server.py (midstate, extranonce2 split, hashlib re-verify)
                                │  Binary UART framing (0xA5 | op | payload | cks @ 115200)
                                ▼
                    Artix-7 FPGA (miner_top.v)
       ┌────────────────────────┼────────────────────────┐
       ▼                        ▼                        ▼
  MMCME2_BASE            uart_rx / uart_tx        sha256d_scan_lanes.v
 (100 -> 44.44 MHz)     (JOB / ACK / HIT / STAT)   (N parallel SHA-256d lanes)
```

- **Midstate offloading:** Block 1 (first 64 bytes of the 80-byte header) is constant per job; the host precomputes the raw 256-bit midstate and streams only midstate + 12-byte tail + start nonce + target over UART (`JOB` frame).
- **Multi-lane RTL (`rtl/sha256d_scan_lanes.v`):** Replaces the earlier unrolled serial core (`U=8`, 12.5 MHz, 0.625 MH/s) with N independent 1-round/clock lanes (`LANES * f / 131` hashes/s), improving throughput 3.2x on Arty and 4.3x on Basys3 while closing post-route timing cleanly.
- **Host-side verification & SRAM recovery:** Every hardware `HIT` is independently re-hashed with `hashlib` before submission, and `bridge/server.py` automatically re-loads volatile SRAM bitstreams via `openFPGALoader` if a board power-cycles.

## Engineering Root Causes Debugged

Four real hardware/toolchain bugs found and resolved during bring-up (see [docs/results.md](docs/results.md)):

1. **Open-flow placement wall (`nextpnr` HeAP vs `static`):** `nextpnr`'s default HeAP placer stalled at 16–30k overused wires on multi-lane netlists, making the fabric look capped near ~9.4k LUTs. Switching to `--placer static` routed 4 lanes in 17 iterations and 8 lanes in 33–45 iterations with clean timing closure.
2. **25-bit `STAT_CYC` counter overflow:** Above ~33.5 MHz, the 1-second telemetry counter wrapped past 25 bits and stopped emitting `STAT` frames — boards hashed normally while reporting 0 MH/s. Fixed by widening the counter and scaling `UART_DIV`/`STAT_CYC` from `CLKOUT0_DIV`.
3. **UART protocol state & framing bugs:** Caught in RTL simulation (`sim/tb_top.v`): a `JOB` arriving while busy was ACKed without starting, a `JOB` after a latched hit re-emitted a duplicate `HIT`, and the host checksum erroneously included the `0xA5` sync byte.
4. **Stratum endianness mismatch:** `version`, `ntime`, and `nbits` arrive in `mining.notify` as big-endian hex numbers while the 80-byte header packs them little-endian, and `mining.submit` expects big-endian hex nonce — invisible to a self-consistent fake pool and caught only against a live pool, then pinned by a captured live-job regression test in `tests/test_bridge.py`.

## Quick Start & Verification

### 1. Run Python golden-model & Stratum bridge tests (35 tests, no hardware needed)

```sh
python3 -m unittest discover -s tests -v
```

### 2. Run Verilog RTL simulations (Icarus Verilog)

```sh
# Serial scanner (U=8) against golden vectors
iverilog -g2012 -Irtl -o /tmp/tb_scan sim/tb_scan.v rtl/sha256_round.v rtl/sha256_compress.v rtl/sha256d_scan.v
vvp /tmp/tb_scan +CASES=sim/cases.tbl

# Multi-lane scanner (LANES=8) against golden vectors
iverilog -g2012 -Irtl -o /tmp/tb_lanes sim/tb_scan_lanes.v rtl/sha256_round.v rtl/sha256d_scan_lanes.v
vvp /tmp/tb_lanes +CASES=sim/cases.tbl

# Full miner_top UART protocol simulation (JOB -> ACK -> STAT -> genesis HIT + preemption)
iverilog -g2012 -DSIMULATION -Irtl -o /tmp/tb_top sim/tb_top.v rtl/miner_top.v rtl/sha256_round.v \
  rtl/sha256_compress.v rtl/sha256d_scan.v rtl/sha256d_scan_lanes.v rtl/uart_rx.v rtl/uart_tx.v rtl/xilinx_mmcm_sim.v
vvp /tmp/tb_top
```

### 3. Synthesize & SRAM-load with open-source 7-series flow

Requires `yosys`, `nextpnr-himbaechel` (built with `-DARCH=himbaechel -DHIMBAECHEL_UARCH=xilinx`), `prjxray`/`prjxray-db`, and `openFPGALoader`. See [docs/bridge.md](docs/bridge.md) and [docs/protocol.md](docs/protocol.md) for full build, probe, and bridge usage:

```sh
LANES=6 LOAD_BOARD=arty LOAD_SERIAL=<ARTY_SERIAL> \
  ./scripts/arty_build.sh miner_top constraints/arty_miner.xdc \
    rtl/miner_top.v rtl/sha256d_scan_lanes.v rtl/sha256_round.v \
    rtl/uart_rx.v rtl/uart_tx.v rtl/xilinx_prims.v --load

python3 scripts/fpga_probe.py /dev/ttyUSB1
```

## Known Limits

- Open-source `nextpnr-xilinx` timing closure (~45–52 MHz) sits below Vivado's Fmax; designs targeting higher throughput would move to a fully pipelined round-per-stage datapath.
- Bitstreams are volatile SRAM loads (power cycling clears the FPGA unless flashed to QSPI or auto-reloaded by `bridge/server.py`).
- No XADC thermal throttling is wired in the current RTL (power draw is ~3 W per board).

## License & Credits

- Original RTL, testbenches, protocol, and Python bridge: **MIT License** — see [LICENSE](LICENSE).
- Board master constraint templates (`constraints/*-Master.xdc`): Digilent Inc. (MIT License) — see [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).
