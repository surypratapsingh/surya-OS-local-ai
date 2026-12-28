#!/usr/bin/env bash
# The pendrives of the K6-17 test, build/k6-disk/{mbr,gpt,plain}.img, made by
# mkfs.fat, sfdisk or sgdisk, and mtools from the files of tools/gen-k6-disk.py:
#   mbr    512-byte clusters, in the first partition of an MBR
#   gpt    4 KiB clusters, in the second partition of a GPT, after an empty one
#   plain  32 KiB clusters, no partitions
# FAT32 needs 65525 clusters, so the last two are large, and mostly holes.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
D="$ROOT/build/k6-disk"
rm -rf "$D"
mkdir -p "$D"
python3 "$ROOT/tools/gen-k6-disk.py" tree "$D/tree"
export TZ=UTC LC_ALL=C.UTF-8 MTOOLSRC=/dev/null

fill() { # name, first sector of the volume, sectors per cluster, sectors of the volume
  local img="$D/$1.img" vol="$D/$1.vol" pads=() n
  truncate -s "$(($4 * 512))" "$vol"
  mkfs.fat -F 32 -s "$3" -n "NOVA ${1^^}" "$vol" > "$D/$1.log"
  (cd "$D/tree/stay" && for n in *; do [ "$n" = "in pieces.bin" ] || [ "$n" = holes ] || mcopy -s -m -i "$vol" "$n" ::; done)
  mmd -i "$vol" ::holes
  for n in $(seq -w 0 79); do
    if [ -e "$D/tree/stay/holes/$n" ]; then pads+=("$D/tree/stay/holes/$n"); else pads+=("$D/tree/gone/$n"); fi
  done
  mcopy -m -i "$vol" "${pads[@]}" ::holes
  (cd "$D/tree/gone" && for n in *; do echo "::holes/$n"; done) | xargs mdel -i "$vol"
  # Where to look for the next free cluster (FSInfo, offset 492): not known, so
  # mtools begins at the first one and finds the holes.
  printf '\xff\xff\xff\xff' | dd of="$vol" bs=1 seek=$((512 + 492)) conv=notrunc status=none
  mcopy -m -i "$vol" "$D/tree/stay/in pieces.bin" ::
  # <first-last> for each part of a file
  mshowfat -i "$vol" "::in pieces.bin" ::damaged/broken.bin ::damaged/loop ::damaged/outside.bin > "$D/$1.parts"
  fsck.fat -n -v "$vol" > "$D/$1.fsck" || { cat "$D/$1.fsck"; exit 1; }
  # shellcheck disable=SC2046
  python3 "$ROOT/tools/gen-k6-disk.py" break "$vol" $(sed -n 's|^::/damaged/[^<]*<\([0-9]*\)[->].*|\1|p' "$D/$1.parts")
  if [ "$2" -eq 0 ]; then
    mv "$vol" "$img"
  else
    truncate -s "$((($2 + $4 + 2048) * 512))" "$img"
    dd if="$vol" of="$img" bs=1M seek="$(($2 / 2048))" conv=notrunc,sparse status=none
    rm "$vol"
  fi
}

fill mbr 2048 1 98304 &
fill gpt 4096 8 614400 &
fill plain 0 64 4300800 &
for job in $(jobs -p); do wait "$job"; done
echo "2048,98304,c" | sfdisk --quiet "$D/mbr.img"
sgdisk --set-alignment=1 -n 1:2048:4095 -t 1:8300 -n 2:4096:618495 -t 2:0700 "$D/gpt.img" > "$D/gpt.sgdisk"
echo "make-k6-disks: $(find "$D/tree/stay" -type f | wc -l) files; 'in pieces.bin' in $(for n in mbr gpt plain; do grep -o '<' <(head -1 "$D/$n.parts") | wc -l; done | paste -sd/) parts (mbr/gpt/plain)"
