#!/usr/bin/env bash
# K6-12: build a static CPython for Nucleus into build/k6-python/: PYTHON.ELF
# (unmodified CPython source, musl, fixed addresses) and PYLIB.ZIP (its
# standard library, compiled, without the parts named in SKIP below).
#
# This is the one script here that downloads something: the CPython source from
# python.org and the zig C compiler (it brings musl) from PyPI. Both are pinned
# by SHA-256 and used only to test the kernel; neither is committed, and
# check.sh and CI do not run this. About 2 minutes on 4 CPUs; it does nothing
# if the result is already there.
set -euo pipefail

VERSION=3.13.1
SOURCE_SHA256=9cf9427bee9e2242e3877dd0f6b641c1853ca461f39d6503ce260a59c80bf0d9
ZIG_VERSION=0.17.1
ZIG_SHA256=ea6cc5d87b033cf0aedfbc8f9549a908cae6c50ac31f1698188fa48a74524b54

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$ROOT/build/k6-python"
[ "$(uname -sm)" = "Linux x86_64" ] || { echo "SKIP K6-12: Python is built on x86-64 Linux only"; exit 2; }
if [ -f "$OUT/PYTHON.ELF" ] && [ -f "$OUT/PYLIB.ZIP" ]; then
  echo "build-k6-python: already built: $OUT"
  exit 0
fi
mkdir -p "$OUT/make"

TARBALL="$OUT/Python-$VERSION.tar.xz"
[ -f "$TARBALL" ] || curl -fsSL -o "$TARBALL" "https://www.python.org/ftp/python/$VERSION/Python-$VERSION.tar.xz"
echo "$SOURCE_SHA256  $TARBALL" | sha256sum -c -
[ -d "$OUT/Python-$VERSION" ] || tar -xf "$TARBALL" -C "$OUT"

echo "ziglang==$ZIG_VERSION --hash=sha256:$ZIG_SHA256" > "$OUT/zig.txt"
[ -d "$OUT/zig/ziglang" ] || python3 -m pip install --quiet --disable-pip-version-check --root-user-action=ignore \
  --only-binary=:all: --no-deps --require-hashes --target "$OUT/zig" -r "$OUT/zig.txt"
for tool in cc ar ranlib; do
  flags=""
  # The build date is part of `python --version -V`; zig refuses it by default.
  [ "$tool" = cc ] && flags="-target x86_64-linux-musl -Wno-date-time"
  first="${flags%% -Wno*}" last="${flags##*musl }"
  printf '#!/bin/sh\nexec "%s/zig/ziglang/zig" %s %s "$@" %s\n' "$OUT" "$tool" "$first" "$last" > "$OUT/$tool"
  chmod +x "$OUT/$tool"
done

# Modules that need a library which is not here. Everything else is built in:
# a static program cannot load modules.
NONE=(CC="$OUT/cc" AR="$OUT/ar" RANLIB="$OUT/ranlib" PKG_CONFIG=/bin/false MODULE_BUILDTYPE=static LINKFORSHARED=" "
  CFLAGS="-O2 -fno-sanitize=undefined" LDFLAGS="-static -no-pie -s"
  ac_cv_func_dlopen=no ac_cv_lib_z_gzread=no ac_cv_header_zlib_h=no ac_cv_header_uuid_uuid_h=no ac_cv_header_uuid_h=no)
for m in zlib _bz2 _lzma _ctypes _curses _curses_panel _dbm _gdbm _sqlite3 _ssl _hashlib _tkinter _uuid readline nis; do
  NONE+=("py_cv_module_$m=n/a")
done
cd "$OUT/make"
[ -f Makefile ] || env "${NONE[@]}" "../Python-$VERSION/configure" --quiet --prefix=/usr --build=x86_64-linux-musl \
  --disable-shared --disable-test-modules --without-ensurepip > configure.log 2>&1
make -j"$(nproc)" python > make.log 2>&1 || { tail -5 make.log; exit 1; }

env -i PYTHONHOME=/usr PYTHONPATH="$OUT/Python-$VERSION/Lib" ./python -S -B - "$OUT" "$OUT/Python-$VERSION/Lib" <<'PYEOF'
import os, pathlib, py_compile, sys, zipfile
out, lib = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
SKIP = {"test", "tests", "idlelib", "tkinter", "turtledemo", "ensurepip", "pydoc_data", "__phello__", "curses",
        "ctypes", "sqlite3", "dbm", "venv", "site-packages", "_pyrepl", "__pycache__", "turtle.py"}
with zipfile.ZipFile(out / "lib.part", "w") as z:
    for path in sorted(lib.rglob("*.py")):
        name = path.relative_to(lib)
        if SKIP & set(name.parts):
            continue
        py_compile.compile(str(path), str(out / "one.pyc"), dfile=f"/usr/lib/python313.zip/{name}", doraise=True,
                           invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
        z.writestr(zipfile.ZipInfo(f"{name}c"), (out / "one.pyc").read_bytes())
os.replace(out / "lib.part", out / "PYLIB.ZIP")
PYEOF
cp python "$OUT/PYTHON.ELF"
ls -l "$OUT/PYTHON.ELF" "$OUT/PYLIB.ZIP"
