#!/usr/bin/env bash
# Open-source Artix-7 build flow:
#   yosys -> nextpnr-himbaechel (xilinx uarch) -> prjxray bitgen
#
# Configure tool paths via environment variables if not on PATH:
#   FPGA_TOOLS   root of nextpnr + prjxray + prjxray-db + fpgavenv (default: ~/fpga-tools)
#   OSS_CAD_SUITE  optional OSS CAD Suite prefix providing yosys and openFPGALoader
#
# Usage: scripts/arty_build.sh <top> <xdc> <verilog...> [--load]
#   --load    SRAM-load the bitstream over FT2232H JTAG after a clean build
set -euo pipefail

FT="${FPGA_TOOLS:-$HOME/fpga-tools}"
OSS="${OSS_CAD_SUITE:-}"
YOSYS="${YOSYS:-${OSS:+$OSS/bin/}yosys}"
if [ -z "${NEXTPNR:-}" ]; then
  NEXTPNR=$(find "$FT/src/nextpnr/build" -maxdepth 1 -type f -name 'nextpnr*' 2>/dev/null | head -1 || true)
  NEXTPNR=${NEXTPNR:-nextpnr-himbaechel}
fi
BITGEN="${BITGEN:-$FT/src/nextpnr/himbaechel/uarch/xilinx/examples/bitgen_xray.sh}"
PRJXRAY="${PRJXRAY:-$FT/src/prjxray}"
PRJXRAY_DB="${PRJXRAY_DB:-$FT/src/prjxray-db}"
VENV="${FPGAVENV:-$FT/fpgavenv}"
OFL="${OPENFPGALOADER:-${OSS:+$OSS/bin/}openFPGALoader}"
DEVICE=${DEVICE:-xc7a35tcsg324-1}
if [ -d "$FT/prefix/usr/lib/x86_64-linux-gnu" ]; then
  export LD_LIBRARY_PATH="$FT/prefix/usr/lib/x86_64-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
fi

TOP=$1; shift
XDC=$1; shift
SRCS=()
LOAD=0
for a in "$@"; do
  [ "$a" = --load ] && LOAD=1 || SRCS+=("$a")
done
[ "${#SRCS[@]}" -gt 0 ] || { echo "usage: $0 <top> <xdc> <verilog...> [--load]" >&2; exit 2; }

OUT=build/$TOP
mkdir -p "$OUT"
for t in "$YOSYS" "$NEXTPNR" "$BITGEN" "$OFL"; do
  command -v "$t" >/dev/null 2>&1 || [ -x "$t" ] || { echo "missing tool: $t" >&2; exit 3; }
done

echo ">> [1/3] yosys: synth top=$TOP device=$DEVICE"
CP=
[ -n "${LANES:-}" ] && CP="chparam -set LANES $LANES $TOP sha256d_scan_lanes; "
[ -n "${PARAMS:-}" ] && CP="${CP}chparam ${PARAMS} $TOP; "
"$YOSYS" -p "read_verilog -sv -Irtl ${SRCS[*]}; ${CP}synth_xilinx -flatten -abc9 -arch xc7 -top $TOP; write_json $OUT/design.json" > "$OUT/yosys.log" 2>&1
grep -E 'Number of cells|SB_CARRY|ERROR' "$OUT/yosys.log" | tail -5 || true

echo ">> [2/3] nextpnr: place & route"
rc=0
"$NEXTPNR" --device "$DEVICE" -o "xdc=$XDC" --json "$OUT/design.json" \
  -o "fasm=$OUT/design.fasm" --router router2 --seed ${SEED:-1} --placer ${PLACER:-static} ${ROUTER_EXTRA:-} \
  > "$OUT/nextpnr.log" 2>&1 || rc=$?
grep -E 'Max frequency|LUT[0-9]?|SLICE' "$OUT/nextpnr.log" | tail -6 || true
# --placer static is the default: HeAP stalls at 16-30k overused wires on multi-lane
# nets while static routes 4-8 lanes cleanly in 17-45 iterations.
if [ "$rc" != 0 ]; then
  if [ -f "$OUT/design.fasm" ] \
     && [ "$(grep -c '^ERROR' "$OUT/nextpnr.log")" = 1 ] \
     && grep -q '^ERROR: Max frequency' "$OUT/nextpnr.log"; then
    echo "WARN: timing not met - bitstream will still run slower than target" >&2
  else
    echo "nextpnr failed (see $OUT/nextpnr.log)" >&2
    exit 4
  fi
fi

echo ">> [3/3] fasm -> bit"
export PRJXRAY PRJXRAY_DB PYTHONPATH="$PRJXRAY:$PRJXRAY/third_party/fasm"
if [ -f "$VENV/bin/activate" ]; then
  source "$VENV/bin/activate"
fi
"$BITGEN" "$DEVICE" "$OUT/design.fasm" "$OUT/$TOP.bit"
if [ -n "${VIRTUAL_ENV:-}" ]; then
  deactivate
fi
ls -lh "$OUT/$TOP.bit"

if [ "$LOAD" = 1 ]; then
  echo ">> SRAM-load via JTAG"
  # When multiple Digilent FT2232H boards share VID:PID 0403:6010, pin LOAD_SERIAL.
  LOAD_ARGS=(-b"${LOAD_BOARD:-arty}")
  [ -n "${LOAD_SERIAL:-}" ] && LOAD_ARGS+=(--usb-serial-num "$LOAD_SERIAL")
  "$OFL" "${LOAD_ARGS[@]}" "$OUT/$TOP.bit"
fi
