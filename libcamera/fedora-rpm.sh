#!/bin/bash
# Fedora: rebuild the distribution's libcamera 0.7.2 source package with the Surface Laptop 7
# software-ISP patch, as a normal user. Then: sudo ../install.sh libcamera
# Credit for the software ISP lens shading port in the patch: Christian Schaller,
# https://blogs.gnome.org/uraeus/2026/10/15/aiandreverseengineerhardware/
# Needs: dnf download/builddep plugins and the libcamera build dependencies
# (sudo dnf install rpm-build rpmdevtools 'dnf5-command(builddep)' 'dnf5-command(download)' && sudo dnf builddep libcamera).
set -euo pipefail
D=$(cd "$(dirname "$0")" && pwd)
REL=sl7
W=${RPMBUILD_DIR:-$HOME/rpmbuild}
mkdir -p "$W"/{SOURCES,SPECS,SRPMS,RPMS,BUILD}
T=$(mktemp -d)
echo "== downloading the libcamera source package =="
(cd "$T" && dnf download -q --source --enablerepo=fedora-source,updates-source libcamera)
SRPM=$(ls "$T"/libcamera-*.src.rpm)
VER=$(rpm -qp --qf '%{VERSION}' "$SRPM"); FREL=$(rpm -qp --qf '%{RELEASE}' "$SRPM" | sed 's/\.fc[0-9]*$//')
[ "$VER" = 0.7.2 ] || { echo "Fedora ships libcamera $VER; the patch is for 0.7.2 only."; exit 1; }
# Nothing to do when this source release was already built with this patch, on this Fedora release. The
# copy of the patch in SOURCES is the record of what was built: it is made right before a build, so a
# package that is newer than a copy with the same content came out of it. (File times of the repository do
# not say: a git checkout changes them.)
# The release tag (.fc45) is part of the name that is looked for. Fedora's source release number alone
# is often the same on two releases, and the package built on the previous one, linked against its
# libraries, would be taken for this one's: "up to date" after every release upgrade.
DIST=$(rpm -E '%{?dist}')
BUILT=$W/RPMS/x86_64/libcamera-0.7.2-$FREL.$REL$DIST.x86_64.rpm     # what the spec's Release line below makes
HAVE=; if [ -f "$BUILT" ]; then HAVE=$BUILT; fi
if [ -z "${FORCE:-}" ] && [ -n "$HAVE" ] && cmp -s "$D/libcamera-0.7.2-sl7.patch" "$W/SOURCES/libcamera-0.7.2-sl7.patch" && [ "$HAVE" -nt "$W/SOURCES/libcamera-0.7.2-sl7.patch" ]; then
  echo "up to date: $(basename "$HAVE")"; basename "$HAVE" > "$W/libcamera-sl7.built"; rm -rf "$T"; exit 0
fi
# --check: only say whether a build is needed (exit 10), for install.sh, which installs the build
# dependencies first
if [ "${1:-}" = --check ]; then rm -rf "$T"; exit 10; fi
rpm -i --define "_topdir $W" "$SRPM" 2>/dev/null
cp "$D/libcamera-0.7.2-sl7.patch" "$W/SOURCES/"
SPEC=$W/SPECS/libcamera.spec
# after Fedora's last patch, whatever its number; with a number that Fedora will not use
if ! grep -q 'libcamera-0.7.2-sl7.patch' "$SPEC"; then
  LAST=$(grep -n '^Patch[0-9]*:' "$SPEC" | tail -1 | cut -d: -f1); [ -n "$LAST" ] || LAST=$(grep -n '^Source0:' "$SPEC" | cut -d: -f1)
  [ -n "$LAST" ] || { echo "Fedora's libcamera.spec has neither a Patch nor a Source0 line: cannot add the patch"; exit 1; }
  sed -i "${LAST}a # Surface Laptop 7 (Intel): software ISP work for the OV02C10 webcam\nPatch9000: libcamera-0.7.2-sl7.patch" "$SPEC"
fi
sed -i -E "s/^(Release:\s*).*/\1${FREL}.${REL}%{?dist}/" "$SPEC"
# a package named sl7 that does not carry the patch would be installed and version-locked like a real one
grep -q '^Patch9000: libcamera-0.7.2-sl7.patch' "$SPEC" && grep -q '^%autosetup' "$SPEC" \
  || { echo "the patch did not get into Fedora's spec, or the spec no longer applies patches with %autosetup: not building"; exit 1; }
grep -E '^(Release|Patch9000)' "$SPEC"
echo "== building (several minutes) =="
rpmbuild --define "_topdir $W" -ba --nocheck "$SPEC" > "$W/build-sl7.log" 2>&1 || { tail -30 "$W/build-sl7.log"; echo "RPM BUILD FAILED"; exit 1; }
ls "$W"/RPMS/x86_64/libcamera-0.7.2-"$FREL"."$REL"*.rpm | sed 's|.*/||'
echo "RPMs in $W/RPMS/x86_64 -> sudo $D/../install.sh libcamera"
[ -f "$BUILT" ] || { echo "the build ended without $(basename "$BUILT"): see $W/build-sl7.log"; exit 1; }
basename "$BUILT" > "$W/libcamera-sl7.built"   # what install.sh installs
rm -rf "$T"
