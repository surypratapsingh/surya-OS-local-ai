#!/usr/bin/env bash
# Build NOVA's listener (novacore/voice/tinyasr-listen) as one static program for
# Linux and for Nucleus, build/tinyasr/tinyasr-listen, and get what it reads:
# build/tinyasr/models/en-ru-uk.tzf and silero_vad.onnx.
#
# The engine and the models come from github.com/dkaraush/tinyasr (Apache-2.0) at
# one commit, models also pinned by SHA-256; 36 MB. Nothing of it is committed
# here. check.sh and CI do not run this. About a minute; it fetches once.
# Exit 2 if it cannot be built here.
set -euo pipefail

COMMIT=caecfc07cc1ebc5cc13337642ae7641c56455a6d
TARGET=x86_64-unknown-linux-musl
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$ROOT/build/tinyasr"
export PATH="$HOME/.cargo/bin:$PATH"
[ "$(uname -sm)" = "Linux x86_64" ] || { echo "SKIP tinyasr: built on x86-64 Linux only"; exit 2; }
mkdir -p "$OUT/models"

if [ "$(git -C "$OUT/engine" rev-parse HEAD 2>/dev/null)" != "$COMMIT" ] || [ ! -f "$OUT/engine/Cargo.toml" ]; then
  # The repository holds 1.3 GB of models for other languages: take src only. git
  # checks what it gets against the commit's own hash.
  rm -rf "$OUT/engine"
  git init -q "$OUT/engine"
  git -C "$OUT/engine" remote add origin https://github.com/dkaraush/tinyasr
  git -C "$OUT/engine" config remote.origin.promisor true
  git -C "$OUT/engine" config remote.origin.partialclonefilter blob:none
  git -C "$OUT/engine" sparse-checkout set --no-cone /src/ /Cargo.toml /README.md /LICENSE
  git -C "$OUT/engine" fetch -q --depth 1 --filter=blob:none origin "$COMMIT"
  git -C "$OUT/engine" checkout -q "$COMMIT"
fi

model() { # file name, SHA-256 of the packed file
  [ ! -f "$OUT/models/$1" ] || return 0
  curl -fsSL -o "$OUT/$1.gz" "https://raw.githubusercontent.com/dkaraush/tinyasr/$COMMIT/models/$1.gz"
  echo "$2  $OUT/$1.gz" | sha256sum -c -
  gzip -dc "$OUT/$1.gz" > "$OUT/models/$1.part"
  mv "$OUT/models/$1.part" "$OUT/models/$1"
  rm "$OUT/$1.gz"
}
model en-ru-uk.tzf 5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53
model silero_vad.onnx 4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13

# A fixed-address image, as scripts/build-k6-user.sh does and why.
cd "$ROOT"
RUSTFLAGS="-C relocation-model=static --remap-path-prefix=$ROOT=." cargo build --quiet --release --locked \
  --target "$TARGET" --target-dir "$OUT/target" --manifest-path novacore/voice/tinyasr-listen/Cargo.toml
cp "$OUT/target/$TARGET/release/tinyasr-listen" "$OUT/tinyasr-listen"
ls -l "$OUT/tinyasr-listen" "$OUT/models/"*
