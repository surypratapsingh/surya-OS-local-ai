#!/usr/bin/env bash
# K6-19: download the language model of the test into build/k6-model/MODEL.GGUF:
# SmolLM2-135M-Instruct by Hugging Face, Q4_K_M, 105 MB, Apache-2.0, from
# Docker's public model catalogue (hub.docker.com/r/ai/smollm2, tag 135M-Q4_K_M),
# pinned by SHA-256. Used only to test the kernel and never committed; check.sh
# and CI do not run this. NOVA itself downloads nothing.
set -euo pipefail

SHA256=ed5fa30c487b282ec156c29062f1222e5c20875a944ac98289dbd242e947f747
REPO=ai/smollm2

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$ROOT/build/k6-model"
if [ -f "$OUT/MODEL.GGUF" ]; then
  echo "get-k6-model: already there: $OUT/MODEL.GGUF"
  exit 0
fi
mkdir -p "$OUT"
# Anyone may read a public repository, with a token that is given to anyone.
TOKEN="$(curl -fsSL "https://auth.docker.io/token?service=registry.docker.io&scope=repository:$REPO:pull" |
  python3 -I -c 'import json, sys; print(json.load(sys.stdin)["token"])')"
curl -fsSL -H "Authorization: Bearer $TOKEN" -o "$OUT/MODEL.part" "https://registry-1.docker.io/v2/$REPO/blobs/sha256:$SHA256"
echo "$SHA256  $OUT/MODEL.part" | sha256sum -c -
mv "$OUT/MODEL.part" "$OUT/MODEL.GGUF"
