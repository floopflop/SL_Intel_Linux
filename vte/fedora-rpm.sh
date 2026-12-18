#!/bin/bash
# Fedora: rebuild the distribution's vte291 source package with the touchpad scroll-unit patch
# (vte-touchpad-scroll-units.patch), as a normal user. Then: sudo ../install.sh vte
# Needs the vte291 build dependencies: sudo dnf builddep -y --enablerepo=fedora-source,updates-source vte291
# (or sudo ../install.sh deps). The build takes several minutes (GTK3 and GTK4 libraries plus docs).
set -euo pipefail
D=$(cd "$(dirname "$0")" && pwd)
REL=sl7
W=${RPMBUILD_DIR:-$HOME/rpmbuild}
mkdir -p "$W"/{SOURCES,SPECS,SRPMS,RPMS,BUILD}
T=$(mktemp -d)
echo "== downloading the vte291 source package =="
(cd "$T" && dnf download -q --source --setopt=disable_excludes='*' --enablerepo=fedora-source,updates-source vte291)   # past the version lock install.sh vte adds
SRPM=$(ls "$T"/vte291-*.src.rpm)
VER=$(rpm -qp --qf '%{VERSION}' "$SRPM"); FREL=$(rpm -qp --qf '%{RELEASE}' "$SRPM" | sed 's/\.fc[0-9]*$//')
echo "vte291 $VER-$FREL (the patch was written for 0.84.1; a failure in %prep below means it needs porting)"
# Nothing to do when this source release was already built with this patch, on this Fedora release. The
# copy of the patch in SOURCES is the record of what was built: it is made right before a build, so a
# package that is newer than a copy with the same content came out of it. (File times of the repository do
# not say: a git checkout changes them.)
# The release tag (.fc45) is part of the name that is looked for: a package built on the previous Fedora
# release can carry the same source release number (see libcamera/fedora-rpm.sh).
DIST=$(rpm -E '%{?dist}')
BUILT=$W/RPMS/x86_64/vte291-gtk4-$VER-$FREL.$REL$DIST.x86_64.rpm     # what the spec's Release line below makes
HAVE=; if [ -f "$BUILT" ]; then HAVE=$BUILT; fi
if [ -z "${FORCE:-}" ] && [ -n "$HAVE" ] && cmp -s "$D/vte-touchpad-scroll-units.patch" "$W/SOURCES/vte-touchpad-scroll-units.patch" && [ "$HAVE" -nt "$W/SOURCES/vte-touchpad-scroll-units.patch" ]; then
  echo "up to date: $(basename "$HAVE")"; basename "$HAVE" > "$W/vte-sl7.built"; rm -rf "$T"; exit 0
fi
# --check: only say whether a build is needed (exit 10), for install.sh, which installs the build
# dependencies first
if [ "${1:-}" = --check ]; then rm -rf "$T"; exit 10; fi
rpm -i --define "_topdir $W" "$SRPM" 2>/dev/null
cp "$D/vte-touchpad-scroll-units.patch" "$W/SOURCES/"
SPEC=$W/SPECS/vte291.spec
# after Fedora's last patch if it has any, else after Source0; with a number that Fedora will not use
if ! grep -q 'vte-touchpad-scroll-units.patch' "$SPEC"; then
  LAST=$(grep -n '^Patch[0-9]*:' "$SPEC" | tail -1 | cut -d: -f1); [ -n "$LAST" ] || LAST=$(grep -n '^Source0:' "$SPEC" | cut -d: -f1)
  [ -n "$LAST" ] || { echo "Fedora's vte291.spec has neither a Patch nor a Source0 line: cannot add the patch"; exit 1; }
  sed -i "${LAST}a # GTK4 build: touchpad deltas arrive in pixels and were counted as one wheel click each (vte#2720)\nPatch9000: vte-touchpad-scroll-units.patch" "$SPEC"
fi
sed -i -E "s/^(Release:\s*).*/\1${FREL}.${REL}%{?dist}/" "$SPEC"   # replaces the %autorelease line
# a package named sl7 that does not carry the patch would be installed and version-locked like a real one
grep -q '^Patch[0-9]*: vte-touchpad-scroll-units.patch' "$SPEC" && grep -q '^%autosetup' "$SPEC" \
  || { echo "the patch did not get into Fedora's spec, or the spec no longer applies patches with %autosetup: not building"; exit 1; }
grep -E '^(Release|Patch[0-9]*: vte-touchpad)' "$SPEC"
echo "== building (several minutes) =="
rpmbuild --define "_topdir $W" -ba --nocheck "$SPEC" > "$W/build-vte-sl7.log" 2>&1 || { tail -30 "$W/build-vte-sl7.log"; echo "RPM BUILD FAILED (log: $W/build-vte-sl7.log)"; exit 1; }
ls "$W"/RPMS/x86_64/vte291*-"$VER"-"$FREL"."$REL"*.rpm "$W"/RPMS/x86_64/vte-profile-"$VER"-"$FREL"."$REL"*.rpm 2>/dev/null | sed 's|.*/||'
echo "RPMs in $W/RPMS/x86_64 -> sudo $D/../install.sh vte"
[ -f "$BUILT" ] || { echo "the build ended without $(basename "$BUILT"): see $W/build-vte-sl7.log"; exit 1; }
basename "$BUILT" > "$W/vte-sl7.built"   # what install.sh installs
rm -rf "$T"
