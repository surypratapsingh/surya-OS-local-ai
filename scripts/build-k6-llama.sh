#!/usr/bin/env bash
# K6-15, K6-18: build llama.cpp's llama-completion for Nucleus, static with musl
# and for the CPU only, twice: build/k6-llama/LLAMA.ELF for every x86-64
# processor (SSE2), and LLAMAVX.ELF for one with AVX2, FMA, F16C and BMI2 (Intel
# since 2013, AMD since 2015). The source is unmodified but for one line, see FLUSH.
#
# Downloads the source from PyPI: the source package of llama-cpp-python, which
# carries a complete llama.cpp, pinned by SHA-256. Like the Python and the C
# compiler of scripts/build-k6-python.sh it is used only to test the kernel and
# not committed, and check.sh and CI do not run this. About 4 minutes on 4
# CPUs; it does nothing if the results are already there. Needs cmake and ninja.
set -euo pipefail

VERSION=0.3.38
SOURCE_SHA256=0570c9736b5e2a239b651da18687238eeba7fc2369dcdfd8cbb009dc1321e23f

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$ROOT/build/k6-llama"
[ "$(uname -sm)" = "Linux x86_64" ] || { echo "SKIP K6-15: llama.cpp is built on x86-64 Linux only"; exit 2; }
if [ -f "$OUT/LLAMA.ELF" ] && [ -f "$OUT/LLAMAVX.ELF" ]; then
  echo "build-k6-llama: already built: $OUT"
  exit 0
fi
for tool in cmake ninja; do
  command -v "$tool" >/dev/null 2>&1 || { echo "SKIP K6-15: $tool not installed"; exit 2; }
done
bash "$ROOT/scripts/build-k6-python.sh" # brings the zig C++ compiler
mkdir -p "$OUT"

TARBALL="$OUT/llama_cpp_python-$VERSION.tar.gz"
if [ ! -f "$TARBALL" ]; then
  # pip would run the package's build; its index page names the file.
  curl -fsSL -o "$OUT/index.html" https://pypi.org/simple/llama-cpp-python/
  curl -fsSL -o "$TARBALL" "$(grep -o -m 1 "https://[^\"#]*/llama_cpp_python-$VERSION.tar.gz" "$OUT/index.html")"
fi
echo "$SOURCE_SHA256  $TARBALL" | sha256sum -c -
[ -d "$OUT/src" ] || { mkdir "$OUT/src.part"; tar -xzf "$TARBALL" -C "$OUT/src.part" --strip-components=1; mv "$OUT/src.part" "$OUT/src"; }

# FLUSH: llama.cpp writes its output from a second thread and does not wait for
# it at the end, so the last words get lost now and then ("may cause logs to be
# lost if not flushed before the program exits", common/log.cpp). For NovaCore
# that is half an answer. This line makes it wait.
LOG_CPP="$OUT/src/vendor/llama.cpp/common/log.cpp"
AFTER='        // Set default to auto-detect colors'
FLUSH='        std::atexit([]() { common_log_pause(common_log_main()); }); // added by NOVA, scripts/build-k6-llama.sh'
grep -qF "$FLUSH" "$LOG_CPP" || {
  [ "$(grep -cxF "$AFTER" "$LOG_CPP")" = 1 ] || { echo "build-k6-llama: $LOG_CPP is not the file this was written for"; exit 1; }
  sed -i "s|^$AFTER\$|&\n$FLUSH|" "$LOG_CPP"
}

for tool in cc c++ ar ranlib; do
  target=""
  case "$tool" in c*) target="-target x86_64-linux-musl" ;; esac
  printf '#!/bin/sh\nexec "%s/build/k6-python/zig/ziglang/zig" %s %s "$@"\n' "$ROOT" "$tool" "$target" > "$OUT/z$tool"
  chmod +x "$OUT/z$tool"
done

all() { local value="$1" name; shift; for name in "$@"; do printf -- '-D%s=%s\n' "$name" "$value"; done; }
mapfile -t OFF < <(all OFF BUILD_SHARED_LIBS GGML_NATIVE GGML_OPENMP GGML_LLAMAFILE LLAMA_BUILD_TESTS LLAMA_BUILD_SERVER \
  LLAMA_BUILD_UI LLAMA_OPENSSL)
build() { # name of the program, folder, ON or OFF for what the processor can
  local make="$OUT/$2" extensions
  [ ! -f "$OUT/$1" ] || return 0
  mapfile -t extensions < <(all "$3" GGML_SSE42 GGML_AVX GGML_AVX2 GGML_FMA GGML_F16C GGML_BMI2)
  cmake -S "$OUT/src/vendor/llama.cpp" -B "$make" -G Ninja -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_SYSTEM_NAME=Linux -DCMAKE_SYSTEM_PROCESSOR=x86_64 "${OFF[@]}" "${extensions[@]}" \
    -DCMAKE_C_COMPILER="$OUT/zcc" -DCMAKE_CXX_COMPILER="$OUT/zc++" -DCMAKE_AR="$OUT/zar" -DCMAKE_RANLIB="$OUT/zranlib" \
    -DCMAKE_C_FLAGS=-fno-sanitize=undefined -DCMAKE_CXX_FLAGS=-fno-sanitize=undefined \
    -DCMAKE_EXE_LINKER_FLAGS="-static -no-pie -s" > "$make.cmake.log" 2>&1 || { tail -5 "$make.cmake.log"; exit 1; }
  cmake --build "$make" --target llama-completion > "$make.log" 2>&1 || { tail -5 "$make.log"; exit 1; }
  cp "$make/bin/llama-completion" "$OUT/$1"
  ls -l "$OUT/$1"
}
build LLAMA.ELF make OFF
build LLAMAVX.ELF make-avx ON
