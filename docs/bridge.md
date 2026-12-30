# arty-miner host bridge (Stratum v1)

One Python process owns the Stratum v1 pool connection and manages one or more
FPGA boards over USB-UART. `bridge/server.py` is the entry point;
`bridge/fake_pool.py` is an in-process validating pool for offline end-to-end
testing.

## Run

```sh
python3 -m bridge.server --config ~/.config/arty-miner/env

# Self-test: local validating pool, exits 0 after first accepted share
python3 -m bridge.server --fake-pool --once
```

Status JSON is served at `http://127.0.0.1:8088/status` (configurable via
`STATUS_HOST` / `STATUS_PORT`).

## Configuration

Copy `deploy/env.example` to `~/.config/arty-miner/env` (`chmod 600`, never
commit real credentials):

```text
BCH_WALLET=bitcoincash:qr...
POOL_HOST=bch.solopool.org
POOL_PORT=3333
POOL_USER=<wallet or wallet.worker>
POOL_PASS=x
BOARDS=arty:<ARTY_SERIAL>,basys3:<BASYS3_SERIAL>
ROLL_SECONDS=45
STATUS_PORT=8088
```

`BOARDS` accepts `name:serial` (resolved via Linux udev `/dev/serial/by-id` to
distinguish identical FT2232H chips) or an explicit serial path.

## Multi-board work partitioning & job rolling

- Each board receives a distinct `extranonce2`, yielding distinct coinbase,
  merkle root, and block-1 midstate so boards never duplicate work (if a pool
  offers zero extranonce2 space, the bridge partitions the 32-bit nonce space).
- Every `ROLL_SECONDS`, each board rolls `ntime + 1` and rotates `extranonce2`
  so the 32-bit nonce counter never wraps. After a `HIT`, scanning resumes at
  `hit + 1` on the same job.
- Every `HIT` is independently re-hashed with Python `hashlib` before calling
  `mining.submit`, preventing malformed frames or stale jobs from ever reaching
  a pool.

## Automatic SRAM bitstream recovery

Because bitstreams are loaded to volatile SRAM, a power cycle leaves a board
blank. After three consecutive ACK timeouts (rate-limited to once per minute),
`bridge/server.py` reloads the board via `openFPGALoader`:

```sh
openFPGALoader -b<arty|basys3> --usb-serial-num <serial> ~/.local/share/arty-miner/<name>.bit
```

Override paths via `BITSTREAM_DIR` and `OPENFPGALOADER` in the config file.

## Bring-up from cold hardware

```sh
# 1. Build + SRAM-load (Arty A7-35T example; use DEVICE=xc7a35tcpg236-1 and
#    constraints/basys3_miner.xdc for Basys3)
LOAD_SERIAL=<ARTY_SERIAL> LOAD_BOARD=arty \
  ./scripts/arty_build.sh miner_top constraints/arty_miner.xdc \
    rtl/miner_top.v rtl/sha256d_scan_lanes.v rtl/sha256_round.v \
    rtl/uart_rx.v rtl/uart_tx.v rtl/xilinx_prims.v --load

# 2. Verify UART + RTL core against the genesis block (expect PASS, nonce 0x7c2bac1d)
python3 scripts/fpga_probe.py /dev/ttyUSB1

# 3. End-to-end verification against local fake pool
python3 -m bridge.server --fake-pool --once
```

## Stratum byte orders (regression-tested in `tests/test_bridge.py`)

- `prevhash`: each 4-byte word in `mining.notify` is byte-reversed into the
  header (`swap_words(prevhash)`), without reversing the full 32-byte field.
- `merkle`: coinbase hash is leaf 0; each branch hash appends on the right.
- `ntime` / `nonce`: `mining.submit` transmits hex strings matching the pool's
  endianness conventions rather than raw little-endian header bytes.
- `target`: the RTL compares byte-reversed digest against `diff1 / difficulty`.
