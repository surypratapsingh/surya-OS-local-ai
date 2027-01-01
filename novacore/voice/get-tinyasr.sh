#!/bin/sh
# Fetch TinyASR (Apache 2.0) for tinyasr-listen.mjs: the engine from
# github.com/dkaraush/tinyasr, the English model and the silence detector from
# huggingface.co/TelegramMessenger/TinyASR. About 36 MB. Exact versions, checked
# by hash; nothing is fetched again after this, and no audio ever leaves the computer.
set -eu
dir=${NOVA_TINYASR_DIR:-$HOME/.local/share/tinyasr}
engine=https://raw.githubusercontent.com/dkaraush/tinyasr/caecfc07cc1ebc5cc13337642ae7641c56455a6d/web
models=https://huggingface.co/TelegramMessenger/TinyASR/resolve/e536ec4abc61625b162a37275b9bdb6b23c1cc5d/models
mkdir -p "$dir"
cd "$dir"
curl -fL -o tinyasr.wasm "$engine/tinyasr.wasm"
curl -fL -o en-ru-uk.tzf.gz "$models/en-ru-uk.tzf.gz"
curl -fL -o silero_vad.onnx.gz "$models/silero_vad.onnx.gz"
sha256sum -c <<'SUMS'
feaf674f85b66ff80243397f3c10f103d5eef92ffae277490601ea45af2eb0e7  tinyasr.wasm
5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53  en-ru-uk.tzf.gz
4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13  silero_vad.onnx.gz
SUMS
gunzip -f en-ru-uk.tzf.gz silero_vad.onnx.gz
echo "TinyASR is ready in $dir"
