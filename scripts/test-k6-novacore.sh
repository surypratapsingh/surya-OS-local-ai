#!/usr/bin/env bash
# K6-13: NovaCore's own test files on Nucleus. Builds what is missing, splits
# the test files over LANES images, boots them side by side, and has
# tools/check-k6-novacore.py compare every test's verdict with Linux. Needs
# root for the comparison (chroot). Exit 0 as expected, 1 not, 2 could not run.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
K6="$ROOT/build/k6"
LANES="${LANES:-3}"
QEMU="${QEMU_BIN:-qemu-system-x86_64}"
command -v "$QEMU" >/dev/null 2>&1 || { echo "SKIP K6-13: $QEMU not installed"; exit 2; }
bash "$ROOT/scripts/build-k6-python.sh"
bash "$ROOT/scripts/build-k6-user.sh" > "$ROOT/build/k6-user.log" 2>&1 || { tail -5 "$ROOT/build/k6-user.log"; exit 1; }
cp "$ROOT/build/k6-python/PYTHON.ELF" "$ROOT/build/k6-python/PYLIB.ZIP" "$K6/"
python3 "$ROOT/tools/gen-k6-novacore.py" "$K6" "$LANES"
(cd "$ROOT/kernel" && cargo build --quiet --release --features qemu-exit --target-dir target/selftest)

LOGS=()
PIDS=()
for lane in $(seq "$LANES"); do
  cp "$K6/RUNS$lane.TXT" "$K6/RUNS.TXT"
  NOVA_TEST=novacore NOVA_LANE="$lane" bash "$ROOT/scripts/build-disk.sh" > "$ROOT/build/novacore-disk.log" 2>&1 \
    || { tail -5 "$ROOT/build/novacore-disk.log"; exit 1; }
  LOG="$ROOT/build/serial-novacore-$lane.log"
  rm -f "$LOG"
  LOGS+=("$LOG")
  # RDRAND: see scripts/test-k6-python.sh.
  timeout "${NOVA_BOOT_TIMEOUT:-900}" "$QEMU" -M q35 -cpu qemu64,+rdrand -m 512M \
    -drive "file=$ROOT/build/nova-novacore-$lane.hdd,format=raw,snapshot=on" -serial "file:$LOG" \
    -display none -no-reboot -device isa-debug-exit,iobase=0x501,iosize=0x02 &
  PIDS+=($!)
done
BAD=0
for i in "${!PIDS[@]}"; do
  RC=0
  wait "${PIDS[$i]}" || RC=$?
  echo "novacore image $((i + 1)): QEMU exit=$RC (33 = clean)"
  [ "$RC" -eq 33 ] || BAD=1
done
python3 "$ROOT/tools/check-k6-novacore.py" "$K6" "${LOGS[@]}" || exit $?
exit "$BAD"
