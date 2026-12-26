#!/usr/bin/env bash
# K6-12: Python on Nucleus against the same Python on Linux. Builds what is
# missing, makes build/nova-python.hdd, boots it, and has
# tools/check-k6-python.py compare the runs. Needs root for the comparison
# (chroot). Exit 0 equal, 1 different, 2 could not run.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
QEMU="${QEMU_BIN:-qemu-system-x86_64}"
command -v "$QEMU" >/dev/null 2>&1 || { echo "SKIP K6-12: $QEMU not installed"; exit 2; }
bash "$ROOT/scripts/build-k6-python.sh"
(cd "$ROOT/kernel" && cargo build --quiet --release --features qemu-exit --target-dir target/selftest)
NOVA_TEST=python bash "$ROOT/scripts/build-disk.sh" > "$ROOT/build/python-disk.log" 2>&1 || { tail -5 "$ROOT/build/python-disk.log"; exit 1; }

LOG="$ROOT/build/serial-python.log"
rm -f "$LOG"
# getrandom without RDRAND is -EAGAIN on Nucleus, and Python will not start
# without random numbers; QEMU's default CPU has no RDRAND, PCs since 2015 do.
RC=0
timeout "${NOVA_BOOT_TIMEOUT:-120}" "$QEMU" -M q35 -cpu qemu64,+rdrand -m 512M \
  -drive "file=$ROOT/build/nova-python.hdd,format=raw,snapshot=on" -serial "file:$LOG" \
  -display none -no-reboot -device isa-debug-exit,iobase=0x501,iosize=0x02 || RC=$?
echo "python image: QEMU exit=$RC (33 = clean)"
[ "$RC" -eq 33 ] || { tail -5 "$LOG"; exit 1; }
python3 "$ROOT/tools/check-k6-python.py" "$ROOT/build/k6" "$LOG"
