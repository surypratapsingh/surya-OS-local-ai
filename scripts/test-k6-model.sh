#!/usr/bin/env bash
# K6-19: a real language model on Nucleus, read from a pendrive, against the same
# on Linux. Builds and downloads what is missing (scripts/get-k6-model.sh,
# 105 MB), puts the model on a FAT32 pendrive, boots build/nova-model-1.hdd and
# -2.hdd at the same time, and has tools/check-k6-model.py compare. Takes about
# 5 minutes without KVM. Needs dosfstools and mtools, a Linux processor with AVX2,
# and root for the comparison (mount, chroot). Exit 0 as expected, 1 not, 2 could
# not run.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
K6="$ROOT/build/k6"
OUT="$ROOT/build/k6-model"
QEMU="${QEMU_BIN:-qemu-system-x86_64}"
for TOOL in "$QEMU" mkfs.fat mcopy; do
  command -v "$TOOL" >/dev/null 2>&1 || { echo "SKIP K6-19: $TOOL not installed"; exit 2; }
done
bash "$ROOT/scripts/build-k6-llama.sh"
bash "$ROOT/scripts/get-k6-model.sh"
rm -f "$OUT/pendrive.img"
truncate -s 160M "$OUT/pendrive.img"
mkfs.fat -F 32 "$OUT/pendrive.img" > "$OUT/mkfs.log"
mcopy -i "$OUT/pendrive.img" "$OUT/MODEL.GGUF" ::
mkdir -p "$K6"
cp "$ROOT/build/k6-llama/LLAMA.ELF" "$ROOT/build/k6-llama/LLAMAVX.ELF" "$K6/"
python3 "$ROOT/tools/gen-k6-model.py" "$K6"
(cd "$ROOT/kernel" && cargo build --quiet --release --features qemu-exit --target-dir target/selftest)

LOGS=() PIDS=() BAD=0
for LANE in 1 2; do
  cp "$K6/RUNS$LANE.TXT" "$K6/RUNS.TXT"
  NOVA_TEST=model NOVA_LANE="$LANE" bash "$ROOT/scripts/build-disk.sh" > "$ROOT/build/model-disk.log" 2>&1 \
    || { tail -5 "$ROOT/build/model-disk.log"; exit 1; }
  LOG="$ROOT/build/serial-model-$LANE.log"
  rm -f "$LOG"
  LOGS+=("$LOG")
  timeout "${NOVA_BOOT_TIMEOUT:-900}" "$QEMU" -M q35 -cpu max -m 1G \
    -drive "file=$ROOT/build/nova-model-$LANE.hdd,format=raw,snapshot=on" -serial "file:$LOG" \
    -device qemu-xhci -drive "if=none,id=stick,file=$OUT/pendrive.img,format=raw,snapshot=on" \
    -device usb-storage,drive=stick \
    -display none -no-reboot -device isa-debug-exit,iobase=0x501,iosize=0x02 &
  PIDS+=($!)
done
for I in "${!PIDS[@]}"; do
  RC=0
  wait "${PIDS[$I]}" || RC=$?
  echo "model image $((I + 1)): QEMU exit=$RC (33 = clean)"
  [ "$RC" -eq 33 ] || BAD=1
done
python3 "$ROOT/tools/check-k6-model.py" "$K6" "$OUT/MODEL.GGUF" "${LOGS[@]}" || exit $?
exit "$BAD"
