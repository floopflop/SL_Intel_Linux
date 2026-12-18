#!/bin/bash
# Fetch the kernel sources the four patched modules need, for a given kernel version, from the
# stable tree on kernel.org, apply the Surface Laptop 7 fixes and lay them out for one Kbuild run.
# Usage: fetch-sources.sh [kernel-version]   (default: running kernel; KERNEL_TAG=vX.Y.Z overrides
# the tag derived from the version string). Writes into the directory of this script.
# What was fetched once is kept in $CACHE, by tag. When kernel.org does not answer, the kernel is
# built from the cached sources of another patch level of its series (cached_neighbour below).
set -euo pipefail
D=$(cd "$(dirname "$0")" && pwd)
K=${1:-$(uname -r)}
# Series and patch level are the numbers the version starts with, whatever the distribution appends and
# however: 7.2.11-200.fc44.x86_64 -> 7.2.11 ; 7.2.9+deb14-amd64 -> 7.2.9 ; 7.3.0-... and 7.3-... -> 7.3.0,
# which is tagged v7.3. Cut at the first "-" only, Debian's version kept its "+deb14", its patch level
# was no number and became 0 without a word: modules from v7.2 for a 7.2.9 kernel.
if [[ $K =~ ^([0-9]+)\.([0-9]+)(\.([0-9]+))? ]]; then
  V1=${BASH_REMATCH[1]}; V2=${BASH_REMATCH[2]}; PL=${BASH_REMATCH[4]:-0}
  PL=$((10#$PL))                               # 7.2.09 is patch level 9, not an octal number
elif [ -n "${KERNEL_TAG:-}" ]; then V1=0; V2=0; PL=0        # the tag is named: nothing is derived from the version
else
  echo "cannot read series and patch level from the kernel version '$K': not guessing which sources it is built from."
  echo "Name the stable tag they are from: KERNEL_TAG=vX.Y.Z $0 $K"
  exit 1
fi
VER=$V1.$V2.$PL; SERIES=$V1.$V2
WANT=$PL                                       # this kernel's own patch level; PL goes down below
tag_of() { if [ "$1" -gt 0 ]; then echo "v$SERIES.$1"; else echo "v$SERIES"; fi; }
B=https://git.kernel.org/pub/scm/linux/kernel/git/stable/linux.git/plain
SRC=$D/src
I=drivers/staging/media/ipu7                    # used by both the fetch and the Kbuild layout below
CACHE=${SOURCE_CACHE:-/var/cache/surface-laptop-7-intel}
NOTE=$CACHE/substituted/$K                      # there while this kernel's modules are built from another patch level's sources
SUBST=                                          # why they are, when they are
# The tag for this version may not exist yet (distribution builds can run ahead of the stable
# tag); fall back to the previous patch levels of the SAME series and say so. Never to another
# series: its sources would build against these headers and be wrong. Only a 404 means "no such
# tag"; anything else (timeout, 5xx) is kernel.org not answering, and is no reason to go back.
tag_state() {   # 0: exists, 1: does not exist, 2: no answer
  local code t
  for t in 1 2 3; do
    code=$(curl -sL -m 30 -o /dev/null -w '%{http_code}' "$B/Makefile?h=$1" 2>/dev/null) || code=000
    case $code in 200) return 0;; 404) return 1;; esac
    [ $t -lt 3 ] && sleep 3
  done
  echo "kernel.org did not answer for tag $1 (HTTP $code)" >&2; return 2
}
# kernel.org not answering while a kernel is installed must not cost that kernel its modules (no
# keyboard until a boot with a network has built them). It is built instead from the sources of
# another patch level of the SAME series that an earlier build left in the cache: the newest one at
# or below this kernel's, else the closest above it. Within a series these files hardly change (v7.3.3
# to v7.3.9: five lines in three of the 64 files; v7.2.13 to v7.2.15: none), so what such a build can
# lack is a stable fix to one of the four drivers. $NOTE records it, "install.sh status" shows it,
# and "install.sh kernel" builds the modules again from the kernel's own tag.
cached_neighbour() {   # prints the tag, or nothing when the cache holds nothing of this series
  local d n below= above=
  for d in "$CACHE/v$SERIES" "$CACHE/v$SERIES".*; do
    [ -d "$d" ] || continue
    n=${d#"$CACHE/v$SERIES"}; n=${n#.}; n=${n:-0}
    case $n in *[!0-9]*) continue;; esac        # a copy in the making (.new), a release candidate
    if [ "$n" -le "$WANT" ]; then
      if [ -z "$below" ] || [ "$n" -gt "$below" ]; then below=$n; fi
    elif [ -z "$above" ] || [ "$n" -lt "$above" ]; then above=$n; fi
  done
  n=${below:-$above}
  if [ -n "$n" ]; then tag_of "$n"; fi
}
use_neighbour() {   # <what kernel.org did>; ends the script when there is nothing to build from
  local n; n=$(cached_neighbour)
  [ -n "$n" ] || { echo "$1, and $CACHE has no sources of another $SERIES kernel to build from. Try again later, or set KERNEL_TAG=vX.Y.Z"; exit 1; }
  TAG=$n; SUBST=$1
  echo "WARNING: $1. Building $K from the cached $TAG sources; 'install.sh kernel' builds it from its own when kernel.org answers."
}
if [ -n "${KERNEL_TAG:-}" ]; then TAG=$KERNEL_TAG
else
  TAG=$(tag_of "$PL")
  while [ ! -d "$CACHE/$TAG" ]; do
    rc=0; tag_state "$TAG" || rc=$?
    [ $rc = 0 ] && break
    if [ $rc != 1 ]; then use_neighbour "kernel.org did not answer"; break; fi
    [ "$PL" -gt 0 ] || { echo "no stable tag for the $SERIES series on kernel.org (a release candidate? set KERNEL_TAG, e.g. v$SERIES-rc5)"; exit 1; }
    PL=$((PL - 1)); TAG=$(tag_of "$PL")
    echo "tag for $VER not on kernel.org yet, trying $TAG"
    SUBST="kernel.org had no $(tag_of "$WANT") yet"
  done
fi
# The timeouts: a connection that stalls must end, or the cached sources are never reached.
try_fetch() {  # <path in kernel tree>; returns 1 if the file does not exist at the tag
  local t; mkdir -p "$SRC/$(dirname "$1")"
  for t in 1 2 3 4 5; do
    curl -sfL --connect-timeout 15 -m 30 "$B/$1?h=$TAG" -o "$SRC/$1" && return 0
    [ $t -lt 5 ] && sleep 2
  done
  rm -f "$SRC/$1"; return 1
}
fetch() { try_fetch "$1" || { echo "fetch failed: $1 ($TAG). Does the tag exist? Set KERNEL_TAG=vX.Y.Z to override."; exit 1; }; }
fetch_all() {
  mkdir -p "$SRC"
  fetch drivers/platform/surface/surface_aggregator_registry.c
  fetch drivers/media/i2c/ov02c10.c
  fetch sound/soc/sdw_utils/Makefile
  fetch sound/soc/codecs/rt1308.h
  # the object list of the sdw-utils module spans continuation lines
  for o in $(sed -e ':a' -e '/\\$/N; s/\\\n//; ta' "$SRC/sound/soc/sdw_utils/Makefile" | sed -n 's/^snd-soc-sdw-utils-y *:= *//p' | tr -s '\t ' '\n'); do fetch "sound/soc/sdw_utils/${o%.o}.c"; done
  for h in $(grep -ho '#include "[^"]*"' "$SRC"/sound/soc/sdw_utils/*.c | sed 's/#include "//;s/"//' | sort -u); do
    case $h in ../*) fetch "sound/soc/${h#../}";; *) fetch "sound/soc/sdw_utils/$h";; esac
  done
  # IPU7 staging driver: all sources named in its Makefile plus the local headers they include
  fetch $I/Makefile
  for o in $(sed -e ':a' -e '/\\$/N; s/\\\n//; ta' "$SRC/$I/Makefile" | grep -oE '[a-z0-9-]+\.o' | grep -v '^intel-' | sort -u); do fetch "$I/${o%.o}.c"; done
  for pass in 1 2 3 4 5; do
    for h in $(grep -ho '#include "[^"]*"' "$SRC/$I"/*.c "$SRC/$I"/*.h "$SRC/$I"/abi/*.h 2>/dev/null | sed 's/#include "//;s/"//' | sort -u); do
      [ -e "$SRC/$I/$h" ] || [ -e "$SRC/$I/abi/$h" ] || try_fetch "$I/$h" || fetch "$I/abi/$h"
    done
  done
}
rm -rf "$SRC"
if [ ! -d "$CACHE/$TAG" ]; then
  echo "== fetching sources for $TAG =="
  # in a subshell: a file that cannot be had ends the fetch, and what follows decides about the script
  set +e; ( set -e; fetch_all ); rc=$?; set -e
  if [ $rc = 0 ]; then
    # keep a copy so that rebuilds (and other kernels on the same tag) need no network. Under its name
    # only when it is whole: other kernels of the series may be built from it.
    if mkdir -p "$CACHE" 2>/dev/null && [ -w "$CACHE" ]; then
      rm -rf "$CACHE/$TAG.new" "$CACHE/$TAG"; cp -r "$SRC" "$CACHE/$TAG.new" && mv "$CACHE/$TAG.new" "$CACHE/$TAG"
    fi
  else
    rm -rf "$SRC"
    [ -z "${KERNEL_TAG:-}" ] || exit 1          # a tag that was asked for by name is not replaced by another
    use_neighbour "kernel.org did not deliver the $TAG sources"
  fi
fi
if [ ! -d "$SRC" ]; then echo "== using cached sources for $TAG =="; cp -r "$CACHE/$TAG" "$SRC"; fi
if mkdir -p "$CACHE/substituted" 2>/dev/null && [ -w "$CACHE/substituted" ]; then
  if [ -n "$SUBST" ]; then echo "$TAG sources ($SUBST, $(date +%F))" > "$NOTE"; else rm -f "$NOTE"; fi
fi
echo "== applying the fixes =="
python3 -I "$D/port-patches.py" "$SRC"
echo "== Kbuild layout =="
cat > "$SRC/Kbuild" <<'K'
obj-m += drivers/platform/surface/ drivers/media/i2c/ sound/soc/sdw_utils/ drivers/staging/media/ipu7/
K
echo 'obj-m += surface_aggregator_registry.o' > "$SRC/drivers/platform/surface/Kbuild"
echo 'obj-m += ov02c10.o' > "$SRC/drivers/media/i2c/Kbuild"
sed 's/^obj-\$(CONFIG_SND_SOC_SDW_UTILS)/obj-m/' "$SRC/sound/soc/sdw_utils/Makefile" > "$SRC/sound/soc/sdw_utils/Kbuild"
# only the input system module is rebuilt; the core intel-ipu7 module stays the distribution's
sed -e 's/^obj-\$(CONFIG_VIDEO_INTEL_IPU7)[[:space:]]*+= intel-ipu7\.o/obj-n += intel-ipu7.o/' \
    -e 's/^obj-\$(CONFIG_VIDEO_INTEL_IPU7)[[:space:]]*+= intel-ipu7-isys\.o/obj-m += intel-ipu7-isys.o/' "$SRC/$I/Makefile" > "$SRC/$I/Kbuild"
echo "sources ready in $SRC"
