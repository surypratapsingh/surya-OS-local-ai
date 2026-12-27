#!/usr/bin/env bash
# K6-15: llama.cpp, and NovaCore using it, on Nucleus against the same on
# Linux. Builds what is missing, makes build/nova-llama.hdd, boots it, and has
# tools/check-k6-llama.py compare the runs. The model is a small one with random
# weights that tools/gen-tiny-gguf.py makes. Needs root for the comparison
# (chroot). Exit 0 as expected, 1 not, 2 could not run.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
K6="$ROOT/build/k6"
QEMU="${QEMU_BIN:-qemu-system-x86_64}"
command -v "$QEMU" >/dev/null 2>&1 || { echo "SKIP K6-15: $QEMU not installed"; exit 2; }
bash "$ROOT/scripts/build-k6-python.sh"
bash "$ROOT/scripts/build-k6-llama.sh"
mkdir -p "$K6"
cp "$ROOT/build/k6-python/PYTHON.ELF" "$ROOT/build/k6-python/PYLIB.ZIP" "$ROOT/build/k6-llama/LLAMA.ELF" "$K6/"
python3 "$ROOT/tools/gen-k6-llama.py" "$K6"
(cd "$ROOT/kernel" && cargo build --quiet --release --features qemu-exit --target-dir target/selftest)
NOVA_TEST=llama bash "$ROOT/scripts/build-disk.sh" > "$ROOT/build/llama-disk.log" 2>&1 || { tail -5 "$ROOT/build/llama-disk.log"; exit 1; }

LOG="$ROOT/build/serial-llama.log"
rm -f "$LOG"
# RDRAND: see scripts/test-k6-python.sh.
RC=0
timeout "${NOVA_BOOT_TIMEOUT:-600}" "$QEMU" -M q35 -cpu qemu64,+rdrand -m 512M \
  -drive "file=$ROOT/build/nova-llama.hdd,format=raw,snapshot=on" -serial "file:$LOG" \
  -display none -no-reboot -device isa-debug-exit,iobase=0x501,iosize=0x02 || RC=$?
echo "llama image: QEMU exit=$RC (33 = clean)"
[ "$RC" -eq 33 ] || { tail -5 "$LOG"; exit 1; }
python3 "$ROOT/tools/check-k6-llama.py" "$K6" "$LOG"
