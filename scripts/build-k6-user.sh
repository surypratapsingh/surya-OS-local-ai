#!/usr/bin/env bash
# K6-8: build the static musl programs the selftest image runs in ring 3, into
# build/k6/: HELLO.ELF (kernel/user/hello-musl),
# FSPROBE.ELF (kernel/user/fs-probe), THREADS.ELF (kernel/user/thread-probe),
# SPAWN.ELF (kernel/user/spawn-probe), VECTORS.ELF (kernel/user/vector-probe),
# RIGHTS.ELF (kernel/user/rights-probe),
# MATHD.ELF (mathd-cli, sources
# unchanged), mathd's test binaries (*.TST) and the files
# they read, CLAIMS.TXT and expected.txt (tools/gen-k6-claims.py).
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
  --manifest-path kernel/user/fs-probe/Cargo.toml
cargo build --quiet --release --target "$TARGET" --target-dir "$ROOT/build/k6-target" \
  --manifest-path kernel/user/thread-probe/Cargo.toml
cargo build --quiet --release --target "$TARGET" --target-dir "$ROOT/build/k6-target" \
  --manifest-path kernel/user/spawn-probe/Cargo.toml
cargo build --quiet --release --target "$TARGET" --target-dir "$ROOT/build/k6-target" \
  --manifest-path kernel/user/vector-probe/Cargo.toml
cargo build --quiet --release --target "$TARGET" --target-dir "$ROOT/build/k6-target" \
  --manifest-path kernel/user/rights-probe/Cargo.toml
cargo build --quiet --release --target "$TARGET" --target-dir "$ROOT/build/k6-target" \
  --manifest-path mathd/Cargo.toml --bin mathd-cli
cp "$ROOT/build/k6-target/$TARGET/release/hello-musl" "$OUT/HELLO.ELF"
cp "$ROOT/build/k6-target/$TARGET/release/fs-probe" "$OUT/FSPROBE.ELF"
cp "$ROOT/build/k6-target/$TARGET/release/thread-probe" "$OUT/THREADS.ELF"
cp "$ROOT/build/k6-target/$TARGET/release/spawn-probe" "$OUT/SPAWN.ELF"
cp "$ROOT/build/k6-target/$TARGET/release/vector-probe" "$OUT/VECTORS.ELF"
cp "$ROOT/build/k6-target/$TARGET/release/rights-probe" "$OUT/RIGHTS.ELF"
cp "$ROOT/build/k6-target/$TARGET/release/mathd-cli" "$OUT/MATHD.ELF"
# All of mathd's test binaries.
cargo test --quiet --no-run --release --target "$TARGET" --target-dir "$ROOT/build/k6-target" \
  --manifest-path mathd/Cargo.toml --message-format=json > "$OUT/build.json"
"$PY" - "$OUT" "$ROOT/mathd" <<'PYEOF'
import json, pathlib, shutil, sys
out, mathd = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
names = {
    ("test", "canonical"): "CANON", ("test", "card_store"): "CARDS", ("test", "corpus"): "CORPUS",
    ("test", "differentiator"): "DIFFER", ("test", "evaluator"): "EVALUAT", ("test", "mutant_kills"): "MUTANTS",
    ("test", "roundtrip"): "ROUNDTR", ("test", "verifier"): "VERIFIE", ("lib", "mathd"): "LIBUNIT",
    ("bin", "mathd"): "MAINBIN", ("bin", "mathd-cli"): "CLIUNIT", ("test", "ledger"): "LEDGER",
}
built = {}
for line in (out / "build.json").read_text(encoding="utf-8").splitlines():
    row = json.loads(line)
    if row.get("reason") == "compiler-artifact" and row["profile"]["test"] and row["executable"]:
        built[row["target"]["kind"][0], row["target"]["name"]] = row["executable"]
if built.keys() != names.keys():
    sys.exit(f"build-k6-user: cargo built {sorted(built)}, this script knows {sorted(names)}")
for target, name in names.items():
    shutil.copyfile(built[target], out / f"{name}.TST")
    (out / f"{name}.TST").chmod(0o755)
# The files they read, and where they expect them (kernel/src/linuxfs.rs).
files = {
    "corpus/ground_truth.jsonl": "GTRUTH.TXT", "corpus/wrong_answers.jsonl": "WRONG.TXT",
    "corpus/domain_claims.jsonl": "DOMAIN.TXT", "fixtures/diff.json": "DIFFFIX.TXT",
    "fixtures/eval.json": "EVALFIX.TXT", "fixtures/verifier.json": "VERIFIX.TXT",
    "fixtures/b7_session.json": "SESSION.TXT",
}
for path, name in files.items():
    shutil.copyfile(mathd / path, out / name)
(out / "FILES.TXT").write_text(
    f"{mathd}\n" + "".join(f"{mathd}/{path}\t{name}\n" for path, name in files.items()), encoding="utf-8", newline="\n")
PYEOF
"$PY" "$ROOT/tools/gen-k6-claims.py" "$OUT/CLAIMS.TXT" "$OUT/expected.txt" "${K6_CLAIMS_STEP:-8}"
