#!/bin/bash
# Usage: build.sh <python> <htcondor-src> <out-dir>
#
# Configure and build HTCondor's Python bindings for macOS arm64, then package
# them into a wheel with make_wheel.sh. <htcondor-src> is a checkout of
# github.com/htcondor/htcondor at a release tag. Needs: Xcode CLT, cmake, uv.
#
# The build tree goes in $BUILD_DIR (default: work/build next to this script).
# The bindings use only Python's stable ABI, so <python> can be any supported
# version; the wheel works on every CPython from 3.10 up.
set -euo pipefail
PY=$1; SRC=$(cd "$2" && pwd); OUT=$3
HERE=$(cd "$(dirname "$0")" && pwd)
B=${BUILD_DIR:-$HERE/work/build}
export MACOSX_DEPLOYMENT_TARGET=12.0   # floor set by the bundled LibreSSL

INC=$("$PY" -c 'import sysconfig; print(sysconfig.get_paths()["include"])')
cmake -S "$SRC" -B "$B" -DPROPER:BOOL=FALSE -DBUILDID:STRING=UW_development \
  -DCMAKE_BUILD_TYPE=RelWithDebInfo -DCMAKE_OSX_DEPLOYMENT_TARGET="$MACOSX_DEPLOYMENT_TARGET" \
  -DWANT_PYTHON_WHEELS=ON -DUSE_PYTHON3_INCLUDE_DIR="$INC" \
  -DUSE_PYTHON3_EXT_SUFFIX=.abi3.so -DPython3_EXECUTABLE="$PY" -DBUILD_TESTING=OFF
cmake --build "$B" -j"$(sysctl -n hw.ncpu)" --target py3classad2_impl py3htcondor2_impl

"$HERE/make_wheel.sh" "$PY" "$B" "$SRC" "$OUT"
