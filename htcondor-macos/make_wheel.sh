#!/bin/bash
# Usage: make_wheel.sh <python> <build-dir> <src-dir> <out-dir>
#
# Packages an already-built HTCondor tree (see build.sh) into a delocated
# macOS arm64 wheel of the version 2 bindings (classad2, classad3, htcondor2).
# Needs: Xcode CLT, uv (for delocate and wheel). Scratch files go in $WORK
# (default: work/wheel next to this script).
#
# The extension modules define Py_LIMITED_API, so the wheel is tagged
# ${ABI3_MIN:-cp310}-abi3: one wheel for every CPython from that version up.
#
# Bundled libraries aren't listed by name (their versions change between
# releases): every non-system library the extension modules load, directly or
# indirectly, is found in the build tree and copied into the wheel.
set -euo pipefail
PY=$1; B=$2; SRC=$3; OUT=$4
HERE=$(cd "$(dirname "$0")" && pwd)
WORK=${WORK:-$HERE/work/wheel}
ABI3_MIN=${ABI3_MIN:-cp310}
rm -rf "$WORK"; mkdir -p "$WORK/stage" "$WORK/libs" "$WORK/dist" "$WORK/delocated" "$OUT"
export MACOSX_DEPLOYMENT_TARGET=${MACOSX_DEPLOYMENT_TARGET:-12.0}
L=$(cd "$WORK/libs" && pwd)

deps() {  # install names $1 loads (for a dylib, its own id comes first)
  otool -L "$1" | tail -n +2 | awk '{print $1}'
}
is_system() {
  case "$1" in /usr/lib/*|/System/*) return 0;; esac
  return 1
}

# --- stage python package tree: every top-level package the generated
# setup.py lists (e.g. 26.x adds htcondor_cli, which lives in src/condor_tools)
cp "$B/bindings/python/setup.py" "$WORK/stage/"
pkgs=$("$PY" - "$WORK/stage/setup.py" <<'EOF'
import re, sys
m = re.search(r'^packages = "([^"]*)"', open(sys.argv[1]).read(), re.M)
if not m:
    sys.exit("make_wheel.sh: no `packages = \"...\"` line in setup.py")
print(" ".join(dict.fromkeys(p.split("/")[0] for p in m.group(1).split(";") if p)))
EOF
)
for pkg in $pkgs; do
  found=
  for dir in "$SRC/bindings/python" "$SRC/src/condor_tools"; do
    if [ -d "$dir/$pkg" ]; then cp -R "$dir/$pkg" "$WORK/stage/"; found=1; break; fi
  done
  if [ -z "$found" ]; then
    echo "error: package $pkg (listed in setup.py) not found under $SRC" >&2; exit 1
  fi
  echo "staging package $pkg"
done
find "$WORK/stage" -name __pycache__ -prune -exec rm -rf {} +
cp "$B/bindings/python/classad2/classad2_impl.abi3.so" "$WORK/stage/classad2/"
cp "$B/bindings/python/htcondor2/htcondor2_impl.abi3.so" "$WORK/stage/htcondor2/"
chmod u+w "$WORK"/stage/*/*.so

# --- copy every non-system dylib they need (transitively) into a flat dir
queue=("$WORK"/stage/*/*.so)
while [ ${#queue[@]} -gt 0 ]; do
  f=${queue[0]}; queue=("${queue[@]:1}")
  for dep in $(deps "$f"); do
    is_system "$dep" && continue
    name=$(basename "$dep")
    case "$name" in
      *.so) continue ;;  # an extension module's own id
      *ython*) echo "error: $f links $dep; the bindings must not link libpython" >&2; exit 1 ;;
    esac
    [ -e "$L/$name" ] && continue
    src=$(find "$B" -name "$name" \( -type f -o -type l \) -print -quit)
    if [ -z "$src" ]; then
      echo "error: $name (needed by $f) not found under $B" >&2; exit 1
    fi
    cp -L "$src" "$L/$name"; chmod u+w "$L/$name"
    echo "bundling $name (from ${src#"$B"/})"
    queue+=("$L/$name")
  done
done

# --- point every reference at the copies, so delocate can find them
relink() {
  local f=$1 dep name
  for dep in $(deps "$f"); do
    is_system "$dep" && continue
    name=$(basename "$dep")
    [ -e "$L/$name" ] || continue
    install_name_tool -change "$dep" "$L/$name" "$f" 2>/dev/null
  done
}
for f in "$L"/*.dylib; do
  install_name_tool -id "$L/$(basename "$f")" "$f"
  relink "$f"
done
for f in "$WORK"/stage/*/*.so; do
  install_name_tool -id "@loader_path/$(basename "$f")" "$f"
  relink "$f"
done
# strip local symbols + debug info (-x: a full strip breaks Mach-O dylibs), then ad-hoc re-sign
for f in "$L"/*.dylib "$WORK"/stage/*/*.so; do strip -x "$f"; codesign --force -s - "$f"; done

# --- build wheel with the target interpreter
"$PY" -m venv "$WORK/venv"
"$WORK/venv/bin/pip" -q install setuptools wheel
(cd "$WORK/stage" && "$WORK/venv/bin/python" setup.py -q bdist_wheel --plat-name macosx_12_0_arm64 -d "$WORK/dist")

# --- bundle dylibs into the wheel, then tag it abi3
uvx --from delocate delocate-wheel --require-archs arm64 -w "$WORK/delocated" -v "$WORK"/dist/*.whl
uvx --from wheel wheel tags --python-tag "$ABI3_MIN" --abi-tag abi3 --remove "$WORK"/delocated/*.whl
mv "$WORK"/delocated/*.whl "$OUT/"
ls -l "$OUT"
