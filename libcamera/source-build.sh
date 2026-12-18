#!/bin/bash
# Other distributions: build libcamera 0.7.2 from source with the Surface Laptop 7 patch and the
# same features Fedora enables, into a staging directory; ../install.sh libcamera copies it over
# the system's libcamera 0.7.2 (same soname, so PipeWire keeps working). Your package manager will
# overwrite it on the next libcamera update: pin/hold the libcamera packages.
# Needs the libcamera build dependencies: meson ninja g++ python3-{yaml,ply,jinja2} pkg-config
# libyaml libgnutls libudev libevent libdrm libegl/gles2 libjpeg libtiff gstreamer-1.0 devel packages.
set -euo pipefail
D=$(cd "$(dirname "$0")" && pwd)
SRC=$D/src/libcamera-v0.7.2
PREFIX=${PREFIX:-/usr}
# Where the distribution keeps its libcamera (lib64, lib/x86_64-linux-gnu, ...). Without the .pc file
# (no -dev package) meson's own default for this distribution is used: a guessed "lib" would put the
# library where the loader finds the distribution's copy first.
LIBDIR=${LIBDIR:-$(pkg-config --variable=libdir libcamera 2>/dev/null || true)}
LIBDIR=${LIBDIR#$PREFIX/}
mkdir -p "$D/src"
# a tree that was patched with an older version of the patch is fetched again
if [ -f "$SRC/.sl7-patched" ] && [ "$D/libcamera-0.7.2-sl7.patch" -nt "$SRC/.sl7-patched" ]; then rm -rf "$SRC"; fi
command -v patch >/dev/null || { echo "the patch program is needed (package: patch)"; exit 1; }
if [ ! -d "$SRC" ]; then
  echo "== fetching libcamera v0.7.2 =="
  # Unpacked aside and moved into place when it is whole. tar makes the directory with the first file,
  # so a download that broke off used to leave a tree that every later run took for the sources.
  FETCH=$D/src/.fetch
  rm -rf "$FETCH"; mkdir -p "$FETCH"
  if ! curl -sfL https://gitlab.freedesktop.org/camera/libcamera/-/archive/v0.7.2/libcamera-v0.7.2.tar.bz2 | tar -xj -C "$FETCH" \
     || [ ! -f "$FETCH/libcamera-v0.7.2/meson.build" ]; then
    rm -rf "$FETCH"; echo "the download of the libcamera sources did not complete; run this again"; exit 1
  fi
  mv "$FETCH/libcamera-v0.7.2" "$SRC"; rmdir "$FETCH"
fi
cd "$SRC"
# A tree in which the patch does not apply is not built: it would be staged, copied over the system's
# library by install.sh, and the tuning file that goes with it names algorithms only the patched library
# has. Such a tree (cut off while it was fetched or patched by an earlier version of this script) is
# removed, so that the next run starts from a fresh download. -N: no questions about hunks that are
# already in.
if [ ! -f .sl7-patched ]; then
  if ! patch -p1 -s -N < "$D/libcamera-0.7.2-sl7.patch"; then
    cd "$D"; rm -rf "$SRC"
    echo "the Surface Laptop 7 patch did not apply to the sources in $SRC; they were removed. Run this again to fetch them afresh."
    exit 1
  fi
  touch .sl7-patched
fi
rm -rf build
meson setup build --prefix="$PREFIX" ${LIBDIR:+--libdir="$LIBDIR"} --buildtype=release \
  -Dpipelines=simple,uvcvideo -Dipas=simple -Dv4l2=enabled -Dgstreamer=enabled -Dcam=enabled \
  -Dqcam=disabled -Dlc-compliance=disabled -Dpycamera=disabled -Ddocumentation=disabled -Dtest=false > "$D/meson-setup.log" 2>&1 \
  || { tail -20 "$D/meson-setup.log"; echo "meson setup failed (missing dependencies?)"; exit 1; }
ninja -C build > "$D/build.log" 2>&1 || { tail -20 "$D/build.log"; echo "BUILD FAILED"; exit 1; }
rm -rf "$D/stage"; DESTDIR=$D/stage ninja -C build install > /dev/null
echo "staged in $D/stage (prefix $PREFIX, libdir ${LIBDIR:-default of this distribution}) -> sudo $D/../install.sh libcamera"
