#!/usr/bin/env bash
# K6-8: build the static musl programs the selftest image runs in ring 3, into
# build/k6/: HELLO.ELF (kernel/user/hello-musl), MATHD.ELF (mathd-cli, sources
# unchanged), five mathd test binaries (*.TST), CLAIMS.TXT and expected.txt (tools/gen-k6-claims.py).
# The gate takes every 8th claim so a boot stays short; K6_CLAIMS_STEP=1 takes
# all of them (then also raise NOVA_BOOT_TIMEOUT for test-boot.sh).
# Exit 1 if a program cannot be built (for example: no musl target).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$ROOT/build/k6"
TARGET=x86_64-unknown-linux-musl
export PATH="$HOME/.cargo/bin:$PATH"
rm -rf "$OUT"
mkdir -p "$OUT"

PY=python3
command -v "$PY" >/dev/null 2>&1 || PY=python

# The kernel's loader takes fixed-address images only (elf.rs: ET_EXEC).
# RUSTFLAGS also overrides kernel/.cargo/config.toml, whose linker script is
# for the kernel. Paths are remapped so the files do not name this machine.
export RUSTFLAGS="-C relocation-model=static --remap-path-prefix=$ROOT=."
cd "$ROOT"
cargo build --quiet --release --target "$TARGET" --target-dir "$ROOT/build/k6-target" \
  --manifest-path kernel/user/hello-musl/Cargo.toml
cargo build --quiet --release --target "$TARGET" --target-dir "$ROOT/build/k6-target" \
  --manifest-path mathd/Cargo.toml --bin mathd-cli
cp "$ROOT/build/k6-target/$TARGET/release/hello-musl" "$OUT/HELLO.ELF"
cp "$ROOT/build/k6-target/$TARGET/release/mathd-cli" "$OUT/MATHD.ELF"
# mathd's test binaries that need no files. The others (corpus, differentiator,
# evaluator, ledger, verifier, and the unit tests of lib and mathd-cli) read
# files or start python, which Nucleus cannot give a Linux program yet.
cargo test --quiet --no-run --release --target "$TARGET" --target-dir "$ROOT/build/k6-target" \
  --manifest-path mathd/Cargo.toml --message-format=json \
  --test canonical --test card_store --test mutant_kills --test roundtrip --bin mathd > "$OUT/build.json"
"$PY" - "$OUT" <<'PYEOF'
import json, pathlib, shutil, sys
out = pathlib.Path(sys.argv[1])
names = {"canonical": "CANON", "card_store": "CARDS", "mutant_kills": "MUTANTS", "roundtrip": "ROUNDTR", "mathd": "MAINBIN"}
built = {}
for line in (out / "build.json").read_text(encoding="utf-8").splitlines():
    row = json.loads(line)
    if row.get("reason") == "compiler-artifact" and row["profile"]["test"] and row["executable"]:
        built[row["target"]["name"]] = row["executable"]
if built.keys() != names.keys():
    sys.exit(f"build-k6-user: built {sorted(built)}, wanted {sorted(names)}")
for target, name in names.items():
    shutil.copyfile(built[target], out / f"{name}.TST")
    (out / f"{name}.TST").chmod(0o755)
PYEOF
"$PY" "$ROOT/tools/gen-k6-claims.py" "$OUT/CLAIMS.TXT" "$OUT/expected.txt" "${K6_CLAIMS_STEP:-8}"
