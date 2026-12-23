#!/bin/bash
# Remove what install.sh put in place (best effort). Run as root.
set -uo pipefail
D=$(cd "$(dirname "$0")" && pwd); K=$(uname -r)
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
NAME=surface-laptop-7-intel; VER=$(sed -n 's/^PACKAGE_VERSION="\(.*\)"/\1/p' "$D/kernel/dkms.conf")
command -v dkms >/dev/null && dkms remove -m $NAME -v $VER --all 2>/dev/null; rm -rf /usr/src/$NAME-$VER /etc/depmod.d/surface-laptop-7-intel.conf /etc/systemd/system/dkms.service.d/surface-laptop-7-intel.conf /var/cache/surface-laptop-7-intel
# every kernel that had the modules gets its module list rebuilt, not only the running one: a list that
# still names the deleted files keeps that kernel from loading the distribution's modules instead
for k in /lib/modules/*; do
  [ -d "$k/updates" ] || [ -d "$k/extra" ] || continue
  # also copies that dkms does not know: manual installs in updates/, and modules that install.sh put
  # back into extra/ for a kernel whose new build had failed
  rm -f "$k"/{updates,extra}/{surface_aggregator_registry,ov02c10,snd-soc-sdw-utils,intel-ipu7-isys}.ko{,.xz,.zst,.gz}
  depmod -a "$(basename "$k")" 2>/dev/null
done
# the unit that brings the touchpad back after a reset of its firmware: stopped before its files go (the unit file is one of configs/)
systemctl disable --now sl7-touchpad-revive.service 2>/dev/null; rm -f /usr/local/bin/sl7-touchpad-revive
(cd "$D/configs" && find . -type f ! -path ./etc/libinput/local-overrides.quirks | while read -r f; do rm -f "/${f#./}"; done)
# libinput's one file of local quirks may hold other people's sections: only this repository's goes, and the file with it when nothing else is in it
python3 -I "$D/tools/quirks-section.py" remove /etc/libinput/local-overrides.quirks
rm -f /etc/udev/rules.d/90-surface-sl7-card-reader.rules   # shipped 2026-11-12 to 13, replaced by the sleep hook sl7-card-reader.sh
# until 2026-12-17 this installer shipped the resume unit and the daemon's earlier base a sleep hook; both come with iptsd now (ninja uninstall below)
rm -f /etc/systemd/system/iptsd-resume.service /etc/systemd/system/*.target.wants/iptsd-resume.service /usr/lib/systemd/system-sleep/iptsd
command -v dracut >/dev/null && dracut --regenerate-all --force   # the modules-load/modprobe/dracut files were in the initramfs too
systemctl disable iptsd-resume.service surface-laptop-7-intel-dkms.service 2>/dev/null; rmdir /etc/systemd/system/dkms.service.d 2>/dev/null; systemctl daemon-reload; udevadm control --reload
command -v grubby >/dev/null && grubby --update-kernel=ALL --remove-args="acpi_mask_gpe=0xAB"
[ -d "$D/iptsd/src/build" ] && ninja -C "$D/iptsd/src/build" uninstall >/dev/null 2>&1
rm -f /usr/local/bin/sl7-touchpad /etc/iptsd.d/99-zz-touchpad-settings.conf; rmdir /etc/iptsd.d 2>/dev/null
rm -rf /usr/local/share/sl7-settings; rm -f /usr/local/bin/sl7-settings /usr/local/share/applications/io.github.floopflop.SL7Settings.desktop /usr/local/share/icons/hicolor/scalable/apps/io.github.floopflop.SL7Settings.svg
rm -f /usr/share/libcamera/ipa/simple/ov02c10.yaml
# a firmware staging that was cut off may have left fwupd's signature check off: put it back before its note goes
[ -e /var/lib/sl7-firmware/signature-check-off.json ] && "$D/firmware/sl7-firmware" restore
rm -f /var/lib/sl7-firmware/lock; rmdir /var/lib/sl7-firmware 2>/dev/null
if command -v dnf >/dev/null; then for n in libcamera libcamera-ipa libcamera-tools vte291 vte291-gtk4 vte-profile; do dnf versionlock delete $n >/dev/null 2>&1; done; echo "run: dnf distro-sync 'libcamera*' 'vte291*' vte-profile   to return to the distribution's libcamera and vte"; fi
echo "removed; reboot to go back to the distribution's modules"
echo "the speaker processing is per user: if it was installed, run ./audio/install.sh remove as that user"
[ -f /var/lib/dkms/mok.pub ] && echo "the DKMS signing key stays enrolled in the firmware; to remove it too: sudo mokutil --delete /var/lib/dkms/mok.pub (confirm at the next boot)"
exit 0
