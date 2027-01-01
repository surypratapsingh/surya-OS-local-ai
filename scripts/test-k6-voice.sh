#!/usr/bin/env bash
# K6-21: speech to text (TinyASR) on Nucleus, alone and as NovaCore's ears,
# against the same on Linux. Builds and downloads what is missing
# (scripts/build-tinyasr.sh, and a recording of 0.4 MB), puts the speech model and
# the sound on a FAT32 pendrive, boots build/nova-voice-1.hdd and -2.hdd at the
# same time, and has tools/check-k6-voice.py compare. Needs espeak-ng,
# dosfstools, mtools, and root for the comparison (chroot). Exit 0 as
# expected, 1 not, 2 could not run.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
K6="$ROOT/build/k6"
OUT="$ROOT/build/k6-voice"
QEMU="${QEMU_BIN:-qemu-system-x86_64}"
# A person speaking: President Kennedy, 1961, a work of the US government, from
# the samples of whisper.cpp. Only the recording is used, nothing of Whisper.
SPEECH=https://raw.githubusercontent.com/ggml-org/whisper.cpp/v1.7.4/samples/jfk.wav
SPEECH_SHA256=59dfb9a4acb36fe2a2affc14bacbee2920ff435cb13cc314a08c13f66ba7860e
for TOOL in "$QEMU" espeak-ng mkfs.fat mcopy; do
  command -v "$TOOL" >/dev/null 2>&1 || { echo "SKIP K6-21: $TOOL not installed"; exit 2; }
done
bash "$ROOT/scripts/build-k6-python.sh"
bash "$ROOT/scripts/build-tinyasr.sh"
mkdir -p "$K6" "$OUT"
[ -f "$OUT/speech.wav" ] || curl -fsSL -o "$OUT/speech.wav" "$SPEECH"
echo "$SPEECH_SHA256  $OUT/speech.wav" | sha256sum -c -
cp "$ROOT/build/k6-python/PYTHON.ELF" "$ROOT/build/k6-python/PYLIB.ZIP" "$K6/"
cp "$ROOT/build/tinyasr/tinyasr-listen" "$K6/TINYASR.ELF"
python3 "$ROOT/tools/gen-k6-voice.py" "$K6" "$OUT" "$OUT/speech.wav"
rm -f "$OUT/pendrive.img"
truncate -s 64M "$OUT/pendrive.img"
mkfs.fat -F 32 "$OUT/pendrive.img" > "$OUT/mkfs.log"
mmd -i "$OUT/pendrive.img" ::/tinyasr
mcopy -i "$OUT/pendrive.img" "$ROOT"/build/tinyasr/models/* ::/tinyasr/
mcopy -i "$OUT/pendrive.img" "$OUT/speech.raw" "$OUT/command.raw" ::
(cd "$ROOT/kernel" && cargo build --quiet --release --features qemu-exit --target-dir target/selftest)

LOGS=() PIDS=() BAD=0
for LANE in 1 2; do
  cp "$K6/RUNS$LANE.TXT" "$K6/RUNS.TXT"
  NOVA_TEST=voice NOVA_LANE="$LANE" bash "$ROOT/scripts/build-disk.sh" > "$ROOT/build/voice-disk.log" 2>&1 \
    || { tail -5 "$ROOT/build/voice-disk.log"; exit 1; }
  LOG="$ROOT/build/serial-voice-$LANE.log"
  rm -f "$LOG"
  LOGS+=("$LOG")
  timeout "${NOVA_BOOT_TIMEOUT:-900}" "$QEMU" -M q35 -cpu max -m 1G \
    -drive "file=$ROOT/build/nova-voice-$LANE.hdd,format=raw,snapshot=on" -serial "file:$LOG" \
    -device qemu-xhci -drive "if=none,id=stick,file=$OUT/pendrive.img,format=raw,snapshot=on" \
    -device usb-storage,drive=stick \
    -display none -no-reboot -device isa-debug-exit,iobase=0x501,iosize=0x02 &
  PIDS+=($!)
done
for I in "${!PIDS[@]}"; do
  RC=0
  wait "${PIDS[$I]}" || RC=$?
  echo "voice image $((I + 1)): QEMU exit=$RC (33 = clean)"
  [ "$RC" -eq 33 ] || BAD=1
done
python3 "$ROOT/tools/check-k6-voice.py" "$K6" "$OUT/pendrive.img" "${LOGS[@]}" || exit $?
exit "$BAD"
