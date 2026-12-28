#!/usr/bin/env bash
# K6-17: Linux programs on Nucleus read a pendrive below /disk. Builds what is
# missing, makes three pendrives (scripts/make-k6-disks.sh) and build/nova-disk.hdd,
# boots it once with each, and has tools/check-k6-disk.py compare the runs with
# the same on Linux. Needs mtools, dosfstools, sfdisk and sgdisk, and root for the
# comparison (mount, chroot). Exit 0 as expected, 1 not, 2 could not run.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
K6="$ROOT/build/k6"
QEMU="${QEMU_BIN:-qemu-system-x86_64}"
for TOOL in "$QEMU" mkfs.fat fsck.fat mcopy mshowfat sfdisk sgdisk; do
  command -v "$TOOL" >/dev/null 2>&1 || { echo "SKIP K6-17: $TOOL not installed"; exit 2; }
done
bash "$ROOT/scripts/build-k6-python.sh"
bash "$ROOT/scripts/build-k6-llama.sh"
bash "$ROOT/scripts/make-k6-disks.sh"
mkdir -p "$K6"
cp "$ROOT/build/k6-python/PYTHON.ELF" "$ROOT/build/k6-python/PYLIB.ZIP" "$ROOT/build/k6-llama/LLAMA.ELF" "$K6/"
python3 "$ROOT/tools/gen-k6-disk.py" image "$K6"
(cd "$ROOT/kernel" && cargo build --quiet --release --features qemu-exit --target-dir target/selftest)
NOVA_TEST=disk bash "$ROOT/scripts/build-disk.sh" > "$ROOT/build/disk-disk.log" 2>&1 || { tail -5 "$ROOT/build/disk-disk.log"; exit 1; }

boot() { # name of the pendrive
  local log="$ROOT/build/serial-disk-$1.log" rc=0
  rm -f "$log"
  # RDRAND: see scripts/test-k6-python.sh.
  timeout "${NOVA_BOOT_TIMEOUT:-600}" "$QEMU" -M q35 -cpu qemu64,+rdrand -m 512M \
    -drive "file=$ROOT/build/nova-disk.hdd,format=raw,snapshot=on" -serial "file:$log" \
    -device qemu-xhci -drive "if=none,id=stick,file=$ROOT/build/k6-disk/$1.img,format=raw,snapshot=on" \
    -device usb-storage,drive=stick \
    -display none -no-reboot -device isa-debug-exit,iobase=0x501,iosize=0x02 || rc=$?
  echo "$1: QEMU exit=$rc (33 = clean)"
  [ "$rc" -eq 33 ] || { tail -5 "$log"; return 1; }
  python3 "$ROOT/tools/check-k6-disk.py" "$K6" "$ROOT/build/k6-disk" "$1" "$log"
}

JOBS=() FAILED=0
for NAME in ${NOVA_DISKS:-mbr gpt plain}; do
  boot "$NAME" > "$ROOT/build/disk-$NAME.out" 2>&1 &
  JOBS+=("$!:$NAME")
done
for JOB in "${JOBS[@]}"; do
  wait "${JOB%%:*}" || FAILED=1
  cat "$ROOT/build/disk-${JOB#*:}.out"
done
exit "$FAILED"
