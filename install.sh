#!/bin/bash
# Surface Laptop 7 (Intel) fixes: one entry point. Run as root (sudo).
#   sudo ./install.sh all        deps, kernel modules, configs, touchpad daemon, webcam stack
#   sudo ./install.sh kernel     patched modules (DKMS when available, so kernel updates rebuild them; enrols the signing key when Secure Boot is on)
#   sudo ./install.sh configs    udev/systemd/libinput/wireplumber/modprobe/dracut files, kernel command line, initramfs rebuild
#   sudo ./install.sh iptsd      touchpad daemon fork with the fixes (builds first if needed), sl7-touchpad, and the service that revives the pad when its firmware resets
#   sudo ./install.sh libcamera  patched libcamera 0.7.2 + OV02C10 tuning (Fedora RPM rebuild, or from source)
#   sudo ./install.sh vte        optional, Fedora: VTE rebuilt so touchpad scrolling in Ptyxis/Console TUI programs is sane
#   sudo ./install.sh gui        sl7-settings: a window for every adjustable setting (touchpad, speakers, camera)
#   sudo ./install.sh deps       install build dependencies (Fedora; prints the list elsewhere)
#        ./install.sh audio      the second step, after the reboot, as your own user (no sudo): Microsoft's speaker tuning run by PipeWire
#   sudo ./install.sh firmware stage PACK.msi   firmware updates from Microsoft's driver pack through fwupd; "firmware check PACK.msi" needs no sudo (firmware/sl7-firmware)
#        ./install.sh status     what is installed and active (no root needed)
set -euo pipefail
D=$(cd "$(dirname "$0")" && pwd)
K=$(uname -r)
. /etc/os-release 2>/dev/null || true
case "${ID:-} ${ID_LIKE:-}" in *fedora*|*rhel*) DISTRO=fedora;; *debian*|*ubuntu*) DISTRO=debian;; *arch*) DISTRO=arch;; *) DISTRO=other;; esac
DKMS_NAME=surface-laptop-7-intel; DKMS_VER=$(sed -n 's/^PACKAGE_VERSION="\(.*\)"/\1/p' "$D/kernel/dkms.conf")
MODULES="surface_aggregator_registry ov02c10 snd-soc-sdw-utils intel-ipu7-isys"

# With Secure Boot on, the kernel loads only modules signed with a key it trusts. DKMS signs with
# /var/lib/dkms/mok.key; the matching certificate must be enrolled in the firmware's Machine Owner Key
# list, which takes a one-time password now and a confirmation in the MOK manager at the next boot.
MOK_PUB=/var/lib/dkms/mok.pub
MOK_PENDING=
KERNEL_FAILED=   # set when a module build failed; reported at the end of "all"
secure_boot_on() { case "$(mokutil --sb-state 2>/dev/null)" in *"SecureBoot enabled"*) return 0;; *) return 1;; esac; }
ensure_mok_key() { [ -f "$MOK_PUB" ] || dkms generate_mok >/dev/null 2>&1 || true; }
ensure_mok_enrolled() {
  command -v mokutil >/dev/null || { echo "WARNING: mokutil missing; cannot check the Secure Boot key"; return 0; }
  [ -f "$MOK_PUB" ] || { echo "WARNING: no DKMS signing key at $MOK_PUB; the modules are unsigned"; return 0; }
  # Go by what mokutil says, not by its exit status: --test-key exits 1 when the key IS enrolled, and
  # with pipefail a pipe into grep then counted as "not enrolled" on every machine where it was.
  local mok_test mok_new
  mok_test=$(mokutil --test-key "$MOK_PUB" 2>&1 || true); mok_new=$(mokutil --list-new 2>/dev/null || true)
  case $mok_test in *"already enrolled"*) echo "DKMS signing key: enrolled in MOK"; return 0;; esac
  if grep -q 'DKMS module signing key' <<<"$mok_new"; then
    echo "DKMS signing key: enrolment pending; reboot, press a key at the blue MOK manager screen, then Enroll MOK, Continue, Yes, password"; MOK_PENDING=1; return 0; fi
  if secure_boot_on; then
    echo "== Secure Boot is on: the DKMS signing key must be enrolled or the modules will not load =="
    # mokutil prints its prompts through stdout: when the script's output is piped (tee), they would be
    # buffered and appear only afterwards. Talk to the terminal directly.
    if { true </dev/tty; } 2>/dev/null; then
      {
        echo "Choose a one-time password. mokutil asks 'input password:' twice; what you type is not shown."
        echo "At the next boot a blue MOK manager screen appears for ~10 s: press any key before it times out,"
        echo "then Enroll MOK -> Continue -> Yes -> enter that password -> Reboot."
        echo "(If it times out the request is dropped: run  sudo mokutil --import $MOK_PUB  and reboot again.)"
      } >/dev/tty
      if mokutil --import "$MOK_PUB" </dev/tty >/dev/tty 2>&1; then MOK_PENDING=1; echo "MOK enrolment requested"
      else echo "WARNING: mokutil --import failed; run: sudo mokutil --import $MOK_PUB"; fi
    else echo "no terminal: run  sudo mokutil --import $MOK_PUB  then reboot and confirm in the MOK manager"; fi
  else
    echo "Secure Boot is off. To turn it on later: sudo mokutil --import $MOK_PUB, reboot, confirm in the MOK manager, then enable Secure Boot in the firmware."
  fi
}

# The build that fetches sources needs the network. Fedora's dkms.service runs before networking; an
# earlier version of this script ordered it after network-online.target, which forms a dependency
# cycle that systemd breaks by dropping a job, sometimes NetworkManager (no Wi-Fi). Remove that
# drop-in wherever it exists and use our own after-network unit (configs/) as the retry instead.
enable_dkms_fallback() {
  if [ -f /etc/systemd/system/dkms.service.d/surface-laptop-7-intel.conf ]; then
    rm -f /etc/systemd/system/dkms.service.d/surface-laptop-7-intel.conf; rmdir /etc/systemd/system/dkms.service.d 2>/dev/null || true
    echo "removed the old dkms.service drop-in (it caused a systemd ordering cycle)"
  fi
  systemctl daemon-reload
  command -v dkms >/dev/null && systemctl enable surface-laptop-7-intel-dkms.service >/dev/null 2>&1 || true
}

# Files under configs/ go to /. Three of them also end up inside the initramfs (modules-load.d, the
# modprobe.d softdep, the dracut omit list), so they must be in place before anything rebuilds it.
install_config_files() {
  echo "== config files =="
  (cd "$D/configs" && find . -type f ! -path ./etc/libinput/local-overrides.quirks | while read -r f; do install -D -m 644 "${f#./}" "/${f#./}"; done)
  install_quirks
  chmod 755 /usr/lib/systemd/system-sleep/btintel-pcie.sh /usr/lib/systemd/system-sleep/sl7-suspend-log.sh \
            /usr/lib/systemd/system-sleep/sl7-card-reader.sh   # systemd-sleep runs executables only
}
# libinput reads one file of local quirks, /etc/libinput/local-overrides.quirks, so it may hold sections
# for other devices that somebody put there. The repository's section is put into it between two marker
# lines and everything else is kept (tools/quirks-section.py); written over the file, as it used to be,
# those sections were gone without a word.
install_quirks() { python3 -I "$D/tools/quirks-section.py" install "$D/configs/etc/libinput/local-overrides.quirks" /etc/libinput/local-overrides.quirks; }
# Fedora's dkms rebuilds every initramfs after each transaction (framework.conf: post_transaction="dracut ...").
dkms_regenerates_initramfs() { grep -qsE '^post_transaction=.*(dracut|initramfs|mkinitcpio)' /etc/dkms/framework.conf /etc/dkms/framework.conf.d/*.conf; }
regen_initramfs() {
  echo "== rebuilding the initramfs of every installed kernel (about a minute) =="
  if command -v dracut >/dev/null; then dracut --regenerate-all --force || echo "WARNING: dracut failed"
  elif command -v update-initramfs >/dev/null; then update-initramfs -u -k all || echo "WARNING: update-initramfs failed"
  elif command -v mkinitcpio >/dev/null; then mkinitcpio -P || echo "WARNING: mkinitcpio failed"
  else echo "WARNING: no dracut/update-initramfs/mkinitcpio found; rebuild your initramfs by hand"; fi
}
# A kernel-core without its kernel-modules (dkms' kernel-devel-matched dependency can install one) has no
# camera, audio or Bluetooth drivers, and the patched modules cannot resolve their symbols on it.
complete_fedora_kernels() {
  rpm -q kernel-core >/dev/null 2>&1 || return 0
  local nvr
  for nvr in $(rpm -q kernel-core --qf '%{VERSION}-%{RELEASE}.%{ARCH}\n'); do
    rpm -q "kernel-modules-$nvr" >/dev/null 2>&1 && continue
    echo "== kernel $nvr is installed without kernel-modules: completing it =="
    dnf install -y --skip-unavailable "kernel-$nvr" "kernel-modules-$nvr" "kernel-modules-extra-$nvr" \
      || echo "WARNING: could not complete kernel $nvr; remove it with: dnf remove kernel-core-$nvr"
  done
}

need_root() { [ "$(id -u)" = 0 ] || { echo "run this as root: sudo $0 $*"; exit 1; }; }
as_user() { if [ -n "${SUDO_USER:-}" ]; then sudo -u "$SUDO_USER" -H "$@"; else "$@"; fi; }
user_home() { if [ -n "${SUDO_USER:-}" ]; then getent passwd "$SUDO_USER" | cut -d: -f6; else echo "$HOME"; fi; }
restart_wireplumber() {
  # WirePlumber hosts the PipeWire camera node and keeps the old libcamera mapped until restarted.
  [ -n "${SUDO_USER:-}" ] || return 0
  local uid; uid=$(id -u "$SUDO_USER")
  sudo -u "$SUDO_USER" XDG_RUNTIME_DIR=/run/user/$uid DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$uid/bus \
    systemctl --user restart wireplumber 2>/dev/null && echo "wireplumber restarted (reopen the camera app)" || true
}

cmd_deps() {
  need_root deps
  case $DISTRO in
  fedora)
    # dnf5-plugins provides the builddep, download and versionlock commands.
    # dkms requires kernel-devel-matched; dnf satisfies that with the NEWEST kernel's package and pulls that
    # kernel's kernel-core in, but not its kernel-modules. Ask for the running kernel's version explicitly
    # and complete any kernel that ended up half installed.
    dnf install -y --skip-unavailable dkms "kernel-devel-$K" "kernel-devel-matched-$K" gcc make curl python3 git \
      meson ninja-build gcc-c++ cmake eigen3-devel cli11-devel guidelines-support-library-devel \
      rpm-build rpmdevtools dnf5-plugins libcamera libcamera-tools pipewire-plugin-libcamera pipewire-v4l2 \
      mokutil keyutils openssl 7zip alsa-utils python3-gobject gtk4 libadwaita
    complete_fedora_kernels
    # The libcamera version lock that cmd_libcamera adds hides every other libcamera package from dnf,
    # the source package included, so without disable_excludes this builddep fails with "No package
    # matched libcamera" on every machine that already has the patched libcamera (every re-run, every
    # distribution upgrade). The lock is the only exclude install.sh creates; `dnf download --source`
    # in libcamera/fedora-rpm.sh is not affected. The build dependencies are only needed to rebuild
    # libcamera, so a failure here must not stop the kernel, configs and iptsd steps of "all".
    dnf builddep -y --setopt=disable_excludes='*' --enablerepo=fedora-source,updates-source libcamera vte291 \
      || echo "WARNING: libcamera/vte build dependencies not installed (needed only to rebuild libcamera or vte; see above)"
    for t in dkms gcc meson cmake rpmbuild; do command -v $t >/dev/null || echo "WARNING: $t still missing"; done
    ;;
  debian)
    echo "Install: sudo apt install dkms linux-headers-\$(uname -r) build-essential curl python3 meson ninja-build cmake"
    echo "  libeigen3-dev libcli11-dev libmsgsl-dev   (iptsd; fmt, spdlog and inih are built from meson wraps)"
    echo "  and the libcamera build dependencies (apt build-dep libcamera), libcamera-tools, pipewire-v4l2"
    echo "  python3-gi gir1.2-gtk-4.0 gir1.2-adw-1   (sl7-settings, the settings window; libadwaita 1.5 or newer)";;
  arch)
    echo "Install: sudo pacman -S dkms linux-headers base-devel curl python meson ninja cmake eigen cli11 microsoft-gsl"
    echo "  and the libcamera makedepends (see the libcamera PKGBUILD), libcamera-tools, pipewire-v4l2"
    echo "  python-gobject gtk4 libadwaita   (sl7-settings, the settings window)";;
  *) echo "Unknown distribution: install dkms, kernel headers for $K, gcc, make, curl, python3, meson, ninja, cmake, eigen3, CLI11, GSL, and the libcamera build dependencies (fmt, spdlog and inih are built from meson wraps).";;
  esac
}

# dkms builds a changed source tree of the same version only after the old build has been removed, and
# "dkms remove --all" takes the installed modules of every kernel with it before anything new exists. A
# build that then fails (kernel.org not answering and nothing cached, a compile error after a toolchain
# update) used to leave every kernel with the distribution's modules: no internal keyboard, battery or
# power button at the next boot. So the installed modules are kept aside first, and put back for every
# kernel that does not get new ones, also when the script ends early. That includes kernels that are not
# built at all (no headers any more): a fallback kernel keeps the modules it had.
KEEP_DIR=            # where they are kept while cmd_kernel runs
KEEP_FOR=            # the kernels whose modules are there and have not been replaced by a new build
KERNEL_KEPT=         # set when the running kernel got its old modules back
INITRAMFS_DONE=      # set when put_modules_back rebuilt the initramfs
save_modules() {   # <kernel>: copies its patched modules (dkms: extra/ or updates/, compressed or not); false when it has none
  local m f n=0
  for m in $MODULES; do
    f=$(modinfo -k "$1" -n "$m" 2>/dev/null) || continue
    case $f in "/lib/modules/$1/extra/"*|"/lib/modules/$1/updates/"*)
      install -D -m 644 "$f" "$KEEP_DIR/$1/${f#"/lib/modules/$1/"}"; n=$((n + 1));; esac
  done
  [ $n -gt 0 ]
}
put_modules_back() {   # for the kernels still in KEEP_FOR; then the copies go
  local kv f back=
  [ -n "$KEEP_DIR" ] || return 0
  for kv in $KEEP_FOR; do
    [ -d "/lib/modules/$kv" ] || continue
    (cd "$KEEP_DIR/$kv" && find . -type f) | while IFS= read -r f; do install -D -m 644 "$KEEP_DIR/$kv/${f#./}" "/lib/modules/$kv/${f#./}"; done
    depmod -a "$kv" || true
    echo "  $kv: no new modules; the ones that were installed before are back in place"
    back=1; if [ "$kv" = "$K" ]; then KERNEL_KEPT=1; fi
  done
  rm -rf "$KEEP_DIR"; KEEP_DIR=; KEEP_FOR=
  # the initramfs that dkms made after the removal has the distribution's modules in it
  if [ -n "$back" ]; then regen_initramfs; INITRAMFS_DONE=1; fi
}

cmd_kernel() {
  need_root kernel
  # every installed kernel that has headers, the running one first
  # (the patches are for 7.2 and newer; older kernels are skipped, their sources differ)
  local kernels=() kv m
  for kv in "$K" $(ls /lib/modules 2>/dev/null | grep -vx "$K"); do
    [ -d "/lib/modules/$kv/build" ] || continue
    if [ "$(printf '%s\n' 7.2 "${kv%%[-+]*}" | sort -V | head -1)" != 7.2 ]; then echo "skipping $kv (older than 7.2)"; continue; fi
    kernels+=("$kv"); done
  [ ${#kernels[@]} -gt 0 ] || { echo "no installed kernel has headers (Fedora: dnf install kernel-devel-$K)"; exit 1; }
  [ -d "/lib/modules/$K/build" ] || echo "WARNING: no headers for the running kernel $K; building for ${kernels[*]} instead (reboot into one of them)"
  install_config_files   # the modprobe.d softdep and the dracut omit list must be in place before the initramfs is rebuilt
  if command -v dkms >/dev/null; then
    echo "== DKMS: $DKMS_NAME/$DKMS_VER =="
    KEEP_DIR=$(mktemp -d); KEEP_FOR=
    for kv in $(ls /lib/modules 2>/dev/null); do if save_modules "$kv"; then KEEP_FOR="$KEEP_FOR $kv"; fi; done
    trap put_modules_back EXIT     # whatever ends this script before the builds are through
    [ -n "$(dkms status -m "$DKMS_NAME" -v "$DKMS_VER" 2>/dev/null)" ] && dkms remove -m "$DKMS_NAME" -v "$DKMS_VER" --all >/dev/null 2>&1 || true
    rm -rf "/usr/src/$DKMS_NAME-$DKMS_VER"; mkdir -p "/usr/src/$DKMS_NAME-$DKMS_VER"
    cp "$D"/kernel/dkms.conf "$D"/kernel/Kbuild "$D"/kernel/fetch-sources.sh "$D"/kernel/port-patches.py "/usr/src/$DKMS_NAME-$DKMS_VER/"
    # Fedora's dkms installs to /lib/modules/<kernel>/extra, which depmod does not search unless told to.
    printf 'search updates extra built-in weak-updates\n' > /etc/depmod.d/surface-laptop-7-intel.conf
    enable_dkms_fallback
    dkms add -m "$DKMS_NAME" -v "$DKMS_VER"
    ensure_mok_key   # so the first build is already signed
    for kv in "${kernels[@]}"; do
      echo "== DKMS build for $kv =="
      rm -f "/lib/modules/$kv/updates/"{surface_aggregator_registry,ov02c10,snd-soc-sdw-utils,intel-ipu7-isys}.ko   # stale manual installs
      if dkms build -m "$DKMS_NAME" -v "$DKMS_VER" -k "$kv" && dkms install -m "$DKMS_NAME" -v "$DKMS_VER" -k "$kv" --force; then
        echo "built and installed for $kv"
        KEEP_FOR=$(for m in $KEEP_FOR; do [ "$m" = "$kv" ] || printf ' %s' "$m"; done)   # this kernel has new ones
      else echo "WARNING: DKMS build FAILED for $kv (see /var/lib/dkms/$DKMS_NAME/$DKMS_VER/build/make.log)"; [ "$kv" = "$K" ] && KERNEL_FAILED=1; fi
      depmod -a "$kv"
    done
    put_modules_back; trap - EXIT
    for kv in "${kernels[@]}"; do for m in $MODULES; do
      case "$(modinfo -k "$kv" -n "$m" 2>/dev/null)" in */extra/*|*/updates/*) ;; *) echo "ERROR: $m for $kv still resolves to the distribution's module (build failed?)"; [ "$kv" = "$K" ] && KERNEL_FAILED=1;; esac; done; done
    echo "DKMS will rebuild the modules for every new kernel (at kernel installation, or at boot if that failed)."
    if [ -n "$INITRAMFS_DONE" ]; then :; elif dkms_regenerates_initramfs; then echo "(dkms rebuilt the initramfs)"; else regen_initramfs; fi
    ensure_mok_enrolled
  else
    echo "== no dkms: building without signing (re-run after every kernel update) =="
    secure_boot_on && echo "WARNING: Secure Boot is on and unsigned modules will be refused; install dkms and re-run instead"
    for kv in "${kernels[@]}"; do
      as_user "$D/kernel/build.sh" "$kv"
      install -d "/lib/modules/$kv/updates"
      for m in $MODULES; do install -m 644 "$D/kernel/out/$m.ko" "/lib/modules/$kv/updates/$m.ko"; done
      depmod -a "$kv"
    done
    regen_initramfs
  fi
  if [ -n "$KERNEL_FAILED" ] && [ -n "$KERNEL_KEPT" ]; then echo "THE NEW MODULES FOR THE RUNNING KERNEL DID NOT BUILD; the ones that were installed before are still in place. Fix the build error above, then re-run: sudo $0 kernel"
  elif [ -n "$KERNEL_FAILED" ]; then echo "MODULES FOR THE RUNNING KERNEL ARE NOT INSTALLED: fix the build error above, then re-run: sudo $0 kernel"
  else echo "modules installed; they take effect after a reboot"; fi
}

cmd_configs() {
  need_root configs
  install_config_files
  systemctl daemon-reload
  enable_dkms_fallback
  # The 15" model's card reader is woken before each suspend by the sleep hook sl7-card-reader.sh.
  # The udev rule that kept it active all the time (installed 2026-11-12) fixed sleep but cost 1 W
  # while awake: remove an installed copy (the initramfs rebuilt below loses its copy too) and hand
  # a reader that the rule left "on" back to runtime power management.
  rm -f /etc/udev/rules.d/90-surface-sl7-card-reader.rules
  udevadm control --reload
  local rd; for rd in /sys/bus/pci/devices/*; do
    [ "$(cat "$rd/vendor" 2>/dev/null)" = 0x10ec ] && [ "$(cat "$rd/device" 2>/dev/null)" = 0x5261 ] && echo auto > "$rd/power/control" 2>/dev/null || true
  done
  echo "== kernel command line: acpi_mask_gpe=0xAB (SAM GPE storm) =="
  if grep -q 'acpi_mask_gpe=0xAB' /proc/cmdline; then echo "already active"
  elif command -v grubby >/dev/null; then grubby --update-kernel=ALL --args="acpi_mask_gpe=0xAB"; echo "added via grubby (active after reboot)"
  elif [ -f /etc/default/grub ]; then
    grep -q 'acpi_mask_gpe=0xAB' /etc/default/grub || sed -i 's/^GRUB_CMDLINE_LINUX_DEFAULT="\(.*\)"/GRUB_CMDLINE_LINUX_DEFAULT="\1 acpi_mask_gpe=0xAB"/' /etc/default/grub
    if ! grep -q 'acpi_mask_gpe=0xAB' /etc/default/grub; then
      echo "WARNING: /etc/default/grub has no GRUB_CMDLINE_LINUX_DEFAULT=\"...\" line to extend; add acpi_mask_gpe=0xAB to the kernel command line by hand"
    else
      # nothing here may stop the script: the kernel modules and the touchpad come after this step
      local gcfg= gtool=
      for gcfg in /boot/grub2/grub.cfg /boot/grub/grub.cfg; do [ -f "$gcfg" ] && break; gcfg=; done
      for gtool in grub2-mkconfig grub-mkconfig; do command -v $gtool >/dev/null && break; gtool=; done
      if command -v update-grub >/dev/null; then update-grub || echo "WARNING: update-grub failed"
      elif [ -n "$gcfg" ] && [ -n "$gtool" ]; then $gtool -o "$gcfg" || echo "WARNING: $gtool failed"
      else echo "WARNING: added to /etc/default/grub, but no grub.cfg or grub-mkconfig was found: regenerate your boot loader's configuration"; fi
      echo "added to /etc/default/grub (active after reboot)"
    fi
  else echo "add acpi_mask_gpe=0xAB to the kernel command line with your boot loader's tool"; fi
  echo mask > /sys/firmware/acpi/interrupts/gpeAB 2>/dev/null || true
  [ -n "${SKIP_REGEN:-}" ] || regen_initramfs
}

# The pad's firmware can reset itself, and the kernel's driver then leaves it without touches until the next
# boot (the click still ticks). sl7-touchpad-revive.service follows the kernel log and binds the pad's
# controller to its driver again when that happens. Restarted here, it reads the log of the whole boot
# again: a reset that nothing has followed yet is dealt with now.
install_touchpad_revive() {
  install -D -m 755 "$D/tools/sl7-touchpad-revive" /usr/local/bin/sl7-touchpad-revive
  install -D -m 644 "$D/configs/etc/systemd/system/sl7-touchpad-revive.service" /etc/systemd/system/sl7-touchpad-revive.service
  systemctl daemon-reload
  systemctl enable sl7-touchpad-revive.service >/dev/null 2>&1 || true
  if systemctl restart sl7-touchpad-revive.service; then
    case "$(/usr/local/bin/sl7-touchpad-revive show --line 2>/dev/null)" in *"NOT RE-INITIALIZED"*) sleep 4;; esac   # it is doing that now
    echo "touchpad firmware resets: $(/usr/local/bin/sl7-touchpad-revive show --line 2>/dev/null)"
  else echo "WARNING: sl7-touchpad-revive.service did not start (journalctl -b -u sl7-touchpad-revive): a reset of the pad's firmware leaves it without touches until a reboot"; fi
}

# iptsd/build.sh links fmt, spdlog and inih statically: their sonames change between distribution
# releases (Fedora 44 -> 45 replaced libfmt.so.11 and libspdlog.so.1.15) and a dynamically linked
# iptsd-check-device then fails to start, so the udev rule never requests iptsd@.service and the
# touchpad silently falls back to the firmware's mouse mode. A tree that is missing, was built the
# old way, or whose libraries have disappeared is rebuilt.
iptsd_dynamic_deps() { ldd "$1" 2>/dev/null | grep -E 'not found|libfmt|libspdlog|libINIReader|libinih' | awk '{print $1}' | paste -sd' ' || true; }   # || true: grep finds nothing in the good case (set -e, pipefail)
# meson refuses a build directory configured by a meson with another major.minor (Fedora rebases meson at
# every release); the version that configured the tree is recorded in meson-info/meson-info.json.
iptsd_tree_meson_matches() {
  local have want
  have=$(meson --version 2>/dev/null) || return 1
  want=$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["meson_version"]["full"])' "$1/meson-info/meson-info.json" 2>/dev/null) || return 1
  [ "$(cut -d. -f1,2 <<<"$have")" = "$(cut -d. -f1,2 <<<"$want")" ]
}
iptsd_needs_build() {
  local b=$D/iptsd/src/build
  [ -x "$b/src/iptsd" ] || return 0
  iptsd_tree_meson_matches "$b" || return 0
  # the build script, which names the commit of the fork that gets built, newer than the binary: a git pull
  # brought changes that are not built yet (the new configuration with an old binary would be worse than
  # either alone)
  [ -z "$(find "$D/iptsd/build.sh" -newer "$b/src/iptsd" -print -quit 2>/dev/null)" ] || return 0
  [ -n "$(iptsd_dynamic_deps "$b/src/iptsd")" ]
}
# The group whose members administer the machine: wheel on Fedora and Arch, sudo on Debian and Ubuntu.
admin_group() { local ag=root g; for g in sudo wheel; do if getent group $g >/dev/null; then ag=$g; fi; done; echo "$ag"; }

# sl7-settings changes single values of the camera tuning in place. Once the window is installed the file
# is writable for the administrators' group, as the touchpad's settings file is.
tuning_for_gui() {   # $1 = the installed tuning file
  [ -x /usr/local/bin/sl7-settings ] && [ -f "$1" ] || return 0
  chown root:"$(admin_group)" "$1"; chmod 664 "$1"
}

# Installs the camera tuning. Values that were changed with sl7-settings are noted at the end of the
# installed file and are carried over into the new one; everything else follows the repository.
install_tuning() {   # $1 = where it goes
  local src="$D/libcamera/tuning/ov02c10.yaml" tmp; tmp=$(mktemp)
  if [ -f "$1" ] && grep -q '^# sl7-settings: ' "$1" && python3 -I "$D/gui/sl7-settings" --keep-camera "$1" "$src" > "$tmp" 2>/dev/null && [ -s "$tmp" ]; then
    echo "  keeping the camera values changed with sl7-settings ($(grep -c '^# sl7-settings: ' "$tmp"))"
  else cp "$src" "$tmp"; fi
  install -D -m 644 "$tmp" "$1"; rm -f "$tmp"; tuning_for_gui "$1"
}

cmd_iptsd() {
  need_root iptsd
  if iptsd_needs_build; then echo "== building iptsd (a few minutes; needs the network the first time for the wrap sources) =="; as_user "$D/iptsd/build.sh"; fi
  local b deps units
  units=$(systemctl list-units --plain --no-legend --state=running 'iptsd@*.service' | awk '{print $1}' | paste -sd' ')   # instances running the old binary
  echo "== installing iptsd to /usr/local =="
  meson install -C "$D/iptsd/src/build" --no-rebuild --skip-subprojects >/dev/null \
    || { echo "== meson install failed, rebuilding =="; as_user "$D/iptsd/build.sh"; meson install -C "$D/iptsd/src/build" --no-rebuild --skip-subprojects >/dev/null; }
  install -D -m 644 "$D/configs/etc/iptsd.d/99-surface-laptop-7-touchpad.conf" /etc/iptsd.d/99-surface-laptop-7-touchpad.conf
  # sl7-touchpad chooses click weight and haptic strength without sudo: it writes this file, which iptsd
  # reads after the one above and applies while running. Writable for administrators only; what it holds is
  # kept across reinstalls.
  install -m 755 "$D/tools/sl7-touchpad" /usr/local/bin/sl7-touchpad
  local sf=/etc/iptsd.d/99-zz-touchpad-settings.conf
  [ -e "$sf" ] || : > "$sf"
  chown root:"$(admin_group)" "$sf"; chmod 664 "$sf"
  install_quirks
  install -D -m 644 "$D/configs/etc/udev/rules.d/91-iptsd-keep-fuzz.rules" /etc/udev/rules.d/91-iptsd-keep-fuzz.rules
  # The unit that restarts iptsd after resume comes with iptsd itself now (floopflop/iptsd installs
  # iptsd-resume.service next to iptsd@.service, enabled). The copy that this installer used to put into /etc
  # would hide it, and the sleep hook of the daemon's earlier base is not part of it any more.
  if [ -e /etc/systemd/system/iptsd-resume.service ]; then
    systemctl disable iptsd-resume.service >/dev/null 2>&1 || true; rm -f /etc/systemd/system/iptsd-resume.service
  fi
  rm -f /usr/lib/systemd/system-sleep/iptsd
  for b in iptsd iptsd-check-device; do
    deps=$(iptsd_dynamic_deps /usr/local/bin/$b)
    [ -z "$deps" ] || echo "WARNING: /usr/local/bin/$b depends on $deps (it will break at the next soname change; rebuild with iptsd/build.sh)"
    /usr/local/bin/$b --help >/dev/null 2>&1 || { echo "ERROR: /usr/local/bin/$b does not start:"; /usr/local/bin/$b --help 2>&1 | head -3 || true; }
  done
  systemctl daemon-reload; udevadm control --reload
  [ -z "$units" ] || systemctl restart $units   # pick up the new binary where iptsd was already running
  # where it was not: the hidraw add event re-runs 50-iptsd.rules, which requests iptsd@<hidraw>.service
  # for the touchpad's node (a no-op for an instance that is already active)
  udevadm trigger --action=add --subsystem-match=hidraw 2>/dev/null || true; udevadm settle 2>/dev/null || true
  sleep 2
  units=$(systemctl list-units --plain --no-legend --state=running 'iptsd@*.service' | awk '{print $1}' | paste -sd' ')
  if [ -n "$units" ] && grep -q 'IPTSD Virtual Touchpad' /proc/bus/input/devices; then echo "iptsd running ($units), virtual touchpad present"
    # the click weight and haptic strength the pad was told, when the configuration sets them
    journalctl -b -u 'iptsd@*' --since "-20s" --no-pager -o cat 2>/dev/null | grep -E 'ClickForce|HapticIntensity' | sed 's/^.*\] //; s/^/  /' | tail -2 || true
    if [ -x /usr/local/bin/sl7-settings ]; then echo "  to change the touchpad's settings: sl7-settings (Surface Laptop 7 Settings), or sl7-touchpad for the click"
    else echo "  to change the click: sl7-touchpad; for every setting in a window: sudo $0 gui"; fi
  elif [ -n "$units" ]; then echo "iptsd running ($units) but no IPTSD Virtual Touchpad device yet; check: journalctl -b -u 'iptsd@*'"
  else echo "WARNING: no iptsd@ unit is running, the touchpad stays in the firmware's mouse mode. Check the udev helper on the touchpad's node (exit 0 expected): /usr/local/bin/iptsd-check-device /dev/hidrawN; echo \$?  then  udevadm info /dev/hidrawN | grep -E 'TAGS|SYSTEMD_WANTS'  and  journalctl -b -u 'iptsd@*'  (udevadm test does not run PROGRAM= and cannot show this)"; fi
  install_touchpad_revive
}

# Installs the packages of one patched rebuild (libcamera, vte): $1 = directory of the RPMs, $2 = version-release
# of the build, $3 = the names to version-lock, the rest = every package name of the build. Installed
# packages only. The version locks stay in place until the new packages are in (disable_excludes gets
# past them): were they removed first, a failed installation would leave the patched build unlocked and
# the next update would replace it. A package that is installed in this very version and was rebuilt
# since (a changed patch) is reinstalled.
install_sl7_rpms() {
  local R=$1 vr=$2 locks=$3 p f inst=() reinst=(); shift 3
  for p in "$@"; do
    rpm -q "$p" >/dev/null 2>&1 || continue
    f=$R/$p-$vr.x86_64.rpm; [ -f "$f" ] || continue
    if [ "$(rpm -q --qf '%{VERSION}-%{RELEASE}' "$p")" != "$vr" ]; then inst+=("$f")
    elif [ "$(stat -c %Y "$f")" -gt "$(rpm -q --qf '%{INSTALLTIME}' "$p")" ]; then reinst+=("$f"); fi
  done
  if [ ${#inst[@]} -gt 0 ]; then dnf install -y --setopt=disable_excludes='*' "${inst[@]}"; fi
  if [ ${#reinst[@]} -gt 0 ]; then dnf reinstall -y --setopt=disable_excludes='*' "${reinst[@]}"; fi
  [ ${#inst[@]} -gt 0 ] || [ ${#reinst[@]} -gt 0 ] || echo "already installed"
  for p in "$@"; do dnf versionlock delete "$p" >/dev/null 2>&1 || true; done
  # shellcheck disable=SC2086
  dnf versionlock add $locks >/dev/null 2>&1 || echo "(no dnf versionlock: an update would replace this build)"
}

cmd_libcamera() {
  need_root libcamera
  local H; H=$(user_home)
  local tuning=/usr/share/libcamera/ipa/simple/ov02c10.yaml     # where the tuning file goes; the source build may know better
  if [ $DISTRO = fedora ]; then
    rpm -q libcamera >/dev/null 2>&1 || { echo "libcamera is not installed; install it first (dnf install libcamera libcamera-tools)"; exit 1; }
    [ "$(rpm -q --qf '%{VERSION}' libcamera)" = 0.7.2 ] || { echo "installed libcamera is $(rpm -q --qf '%{VERSION}' libcamera); the patch is for 0.7.2 only"; exit 1; }
    local R=$H/rpmbuild/RPMS/x86_64 rel=
    # fedora-rpm.sh builds unless a package of Fedora's current source release, made with the current
    # patch, is there already. A package that merely exists is not enough: one built on the previous
    # Fedora release, or before a git pull changed the patch, used to be installed forever.
    if as_user env RPMBUILD_DIR="$H/rpmbuild" "$D/libcamera/fedora-rpm.sh"; then
      rel=$(sed 's/^libcamera-0.7.2-//; s/\.x86_64\.rpm$//' "$H/rpmbuild/libcamera-sl7.built" 2>/dev/null) || rel=
    else
      echo "WARNING: the patched libcamera could not be rebuilt (see above); using the newest build that is there"
    fi
    [ -n "$rel" ] && [ -f "$R/libcamera-0.7.2-$rel.x86_64.rpm" ] \
      || rel=$(ls "$R"/libcamera-0.7.2-*.sl7*.x86_64.rpm 2>/dev/null | sed 's/.*libcamera-0.7.2-//; s/\.x86_64\.rpm//' | sort -V | tail -1)
    [ -n "$rel" ] || { echo "no patched libcamera package in $R"; exit 1; }
    echo "== installing libcamera 0.7.2-$rel =="
    install_sl7_rpms "$R" "0.7.2-$rel" "libcamera libcamera-ipa libcamera-tools" \
      libcamera libcamera-ipa libcamera-tools libcamera-devel libcamera-gstreamer libcamera-qcam libcamera-v4l2 python3-libcamera
    install_tuning "$tuning"
  else
    if [ ! -d "$D/libcamera/stage" ] || [ -n "$(find "$D/libcamera/libcamera-0.7.2-sl7.patch" "$D/libcamera/source-build.sh" -newer "$D/libcamera/stage" -print -quit)" ]; then
      as_user "$D/libcamera/source-build.sh"   # no stage yet, or the patch or the script changed since
    fi
    echo "== copying the staged libcamera over the system one =="
    # Not cp -a: the stage belongs to the user who built it, and cp -a puts owner and mode of its
    # directories on the ones that exist already: /, /usr, /usr/lib ... would end up owned by that user.
    tar -C "$D/libcamera/stage" -cf - . | tar -C / -xf - --no-same-owner --no-overwrite-dir
    ldconfig
    # The tuning file names algorithms that only the patched library has. If programs load another copy
    # (a multiarch directory that comes first in the loader's search order), that copy rejects the file
    # and the camera stops working: check before installing it.
    # Neither pipe ends its reader early (no "| head -1", no exit in awk): under pipefail a writer that is
    # cut off counts as a failure, and with a loader cache of more than a pipe's worth of entries behind
    # the match that ended this script here, between the copy of the library and the tuning file.
    local staged active
    staged=$(cd "$D/libcamera/stage" && find . -name 'libcamera.so.0.7' -print -quit); staged=/${staged#./}
    active=$(ldconfig -p | awk '$1 == "libcamera.so.0.7" && !seen++ { print $NF }')
    if [ -n "$active" ] && [ "$(readlink -f "$active")" != "$(readlink -f "$staged")" ]; then
      echo "ERROR: the patched library is $staged, but programs load $active."
      echo "The tuning file was NOT installed: the library in use would reject it and the camera would stop working."
      echo "Rebuild into the directory of the library in use and run this again:"
      echo "  LIBDIR=$(dirname "$active") $D/libcamera/source-build.sh && sudo $0 libcamera"
      exit 1
    fi
    # The tuning goes next to the IPA's uncalibrated.yaml: where the build that was just copied put it
    # (whatever its prefix), else where a libcamera that is installed has it, else the usual place.
    # (dirname of an empty find result is ".", not empty: the tuning used to land in the current directory
    # then, with the usual place printed below.)
    local found
    found=$(cd "$D/libcamera/stage" && find . -name uncalibrated.yaml -path '*/ipa/simple/*' -print -quit); found=${found:+/${found#./}}
    [ -n "$found" ] || found=$(find /usr/share/libcamera/ipa /usr/local/share/libcamera/ipa -name uncalibrated.yaml -print -quit 2>/dev/null) || true
    if [ -n "$found" ]; then tuning=$(dirname "$found")/ov02c10.yaml; fi
    install_tuning "$tuning"
    echo "pin/hold your libcamera packages so an update does not overwrite this build"
  fi
  echo "tuning: $tuning"; restart_wireplumber
}

# Optional. VTE's GTK4 build (Ptyxis, GNOME Console) passes touchpad deltas, which GTK delivers in
# pixels, straight to programs that capture the mouse: one wheel click per pixel of finger travel
# (vte#2720, open). vte/vte-touchpad-scroll-units.patch divides them by the cell size. Fedora only:
# the distribution's source package is rebuilt with the patch and version-locked, like libcamera.
cmd_vte() {
  need_root vte
  [ $DISTRO = fedora ] || { echo "the VTE rebuild is implemented for Fedora (vte/fedora-rpm.sh); elsewhere apply vte/vte-touchpad-scroll-units.patch to your vte package"; exit 1; }
  rpm -q vte291-gtk4 >/dev/null 2>&1 || { echo "vte291-gtk4 is not installed (no GTK4 VTE terminal here); nothing to do"; exit 0; }
  local H R rel= rc; H=$(user_home); R=$H/rpmbuild/RPMS/x86_64
  # vte/fedora-rpm.sh --check says whether a build is needed (exit 10): there is none of Fedora's
  # current source release yet, or the patch changed since. The build dependencies are only installed then.
  rc=0; as_user env RPMBUILD_DIR="$H/rpmbuild" "$D/vte/fedora-rpm.sh" --check || rc=$?
  if [ $rc = 10 ]; then
    echo "== vte291 build dependencies =="   # disable_excludes: the version lock this step adds would hide the vte291 source package next time
    dnf builddep -y --setopt=disable_excludes='*' --enablerepo=fedora-source,updates-source vte291
    echo "== rebuilding vte291 with the patch (several minutes) =="
    as_user env RPMBUILD_DIR="$H/rpmbuild" "$D/vte/fedora-rpm.sh" || echo "WARNING: the patched vte could not be rebuilt (see above); using the newest build that is there"
  elif [ $rc != 0 ]; then echo "WARNING: could not check for a newer vte source package; using the newest build that is there"; fi
  # vte291-gtk4-[0-9]*: the version follows, which keeps vte291-gtk4-devel-debuginfo-* out of the match
  rel=$(sed 's/^vte291-gtk4-//; s/\.x86_64\.rpm$//' "$H/rpmbuild/vte-sl7.built" 2>/dev/null) || rel=   # e.g. 0.84.1-1.sl7.fc45
  [ -n "$rel" ] && [ -f "$R/vte291-gtk4-$rel.x86_64.rpm" ] \
    || rel=$(ls "$R"/vte291-gtk4-[0-9]*.sl7*.x86_64.rpm 2>/dev/null | sed -E 's/.*vte291-gtk4-//; s/\.x86_64\.rpm//' | sort -V | tail -1)
  [ -n "$rel" ] || { echo "no patched vte package in $R"; exit 1; }
  echo "== installing vte291 $rel =="
  install_sl7_rpms "$R" "$rel" "vte291 vte291-gtk4 vte-profile" vte291 vte291-gtk4 vte-profile vte291-devel vte291-gtk4-devel
  echo "installed: $(rpm -q vte291-gtk4). Terminals load the new library when restarted: close every Ptyxis (or Console) window"
  echo "and open it again; a Claude Code session running in it can be resumed afterwards with: claude --continue"
}

# The patched libcamera and vte packages (release "N.sl7") are held by dnf version locks; without
# its lock a package is replaced by the next distribution update without a word. `dnf versionlock
# clear` removes every lock, not only the one in the way: used to let a kernel update through, it
# let the same `dnf upgrade` replace libcamera, and "all" restored libcamera's lock but not vte's
# (vte is not one of its steps). $1 = label, the rest = the packages that step locks. Prints
# nothing when every installed sl7 build is locked, and nothing for a distribution build.
sl7_lock_check() {
  local label=$1 p missing=; shift
  command -v dnf >/dev/null && command -v rpm >/dev/null || return 0
  if [ -z "${SL7_LOCKS_READ:-}" ]; then   # one query per status run (0.05 s, no root needed)
    SL7_LOCKS_READ=1
    SL7_LOCKS=$(dnf versionlock list 2>/dev/null) || SL7_LOCKS=unavailable
  fi
  for p in "$@"; do
    case "$(rpm -q --qf '%{RELEASE}' "$p" 2>/dev/null)" in *sl7*) ;; *) continue;; esac
    # dnf 5 prints "Package name: <name>", dnf 4 one "<name>-<epoch>:<version>..." pattern per line
    grep -qxF "Package name: $p" <<<"$SL7_LOCKS" || grep -qE "^$p-[0-9]+:" <<<"$SL7_LOCKS" || missing="$missing $p"
  done
  [ -n "$missing" ] || return 0
  if [ "$SL7_LOCKS" = unavailable ]; then echo "  $label: version lock unknown (dnf versionlock is not available); an update may replace the patched build"
  else echo "  $label: NOT VERSION-LOCKED:$missing (the next update replaces the patched build; run: sudo dnf versionlock add$missing)"; fi
}

# The settings window (gui/): the touchpad's tuning, the speaker plugin's controls and the camera's
# exposure and noise settings in one place. It runs as the user and never asks for a password: the
# touchpad's values go to the settings file that cmd_iptsd makes writable, the speakers' files belong to
# the user, and the camera tuning is made writable here.
cmd_gui() {
  need_root gui
  if ! python3 -I -c 'import gi; gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1"); from gi.repository import Adw; assert (Adw.MAJOR_VERSION, Adw.MINOR_VERSION) >= (1, 5)' 2>/dev/null; then
    echo "sl7-settings was NOT installed: it needs PyGObject with GTK 4 and libadwaita 1.5 or newer."
    case $DISTRO in
      fedora) echo "  sudo dnf install python3-gobject gtk4 libadwaita";;
      debian) echo "  sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1";;
      arch) echo "  sudo pacman -S python-gobject gtk4 libadwaita";;
    esac
    return 0
  fi
  echo "== installing sl7-settings to /usr/local =="
  local S=/usr/local/share/sl7-settings id=io.github.floopflop.SL7Settings t
  rm -rf "$S/sl7_settings"; install -d "$S/sl7_settings"
  install -m 644 "$D"/gui/sl7_settings/*.py "$S/sl7_settings/"
  printf '%s\n' "$D" > "$S/repository"        # where "install.sh status" is, for the Status page
  install -D -m 755 "$D/gui/sl7-settings" /usr/local/bin/sl7-settings
  install -D -m 644 "$D/gui/data/$id.desktop" "/usr/local/share/applications/$id.desktop"
  install -D -m 644 "$D/gui/data/$id.svg" "/usr/local/share/icons/hicolor/scalable/apps/$id.svg"
  if command -v gtk-update-icon-cache >/dev/null; then gtk-update-icon-cache -q -t -f /usr/local/share/icons/hicolor 2>/dev/null || true; fi
  if command -v update-desktop-database >/dev/null; then update-desktop-database -q /usr/local/share/applications 2>/dev/null || true; fi
  for t in /usr/share/libcamera/ipa/simple/ov02c10.yaml /usr/local/share/libcamera/ipa/simple/ov02c10.yaml; do tuning_for_gui "$t"; done
  echo "sl7-settings installed: \"Surface Laptop 7 Settings\" among the applications, or sl7-settings in a terminal"
  if ! grep -q 'Settings changed: applied' /usr/local/bin/iptsd 2>/dev/null; then
    echo "  the installed touchpad daemon only applies the click settings while it runs; for the rest: sudo $0 iptsd"; fi
}

cmd_status() {
  echo "kernel $K  ($DISTRO)"
  for m in $MODULES; do
    f=$(modinfo -n "$m" 2>/dev/null || echo missing); case $f in */updates/*|*/extra/*) w=patched;; missing) w=missing;; *) w=DISTRIBUTION;; esac
    l=$([ -d "/sys/module/${m//-/_}" ] && echo loaded || echo "not loaded")
    printf '  %-30s %-13s %s\n' "$m" "$w" "$l"; done
  local ds klog; ds=$(dkms status 2>/dev/null || true); klog=$(journalctl -kb --no-pager 2>/dev/null || true)
  if ! command -v dkms >/dev/null; then echo "  dkms: not installed (modules must be rebuilt by hand after kernel updates)"
  elif grep -q "$DKMS_NAME" <<<"$ds"; then grep "$DKMS_NAME" <<<"$ds" | sed 's/^/  dkms: /'
  else echo "  dkms: installed, modules not registered (run: sudo ./install.sh kernel)"; fi
  # kernel/fetch-sources.sh leaves a note when kernel.org did not have or did not deliver a kernel's own sources
  local note; for note in "${SOURCE_CACHE:-/var/cache/$DKMS_NAME}"/substituted/*; do
    [ -f "$note" ] && [ -d "/lib/modules/${note##*/}" ] || continue
    echo "  kernel ${note##*/}: modules built from $(head -1 "$note"); from its own: sudo ./install.sh kernel"; done
  if grep -q 'surface_serial_hub.*failed to setup IRQ' <<<"$klog"; then
    echo "  SAM: controller probe FAILED this boot (keyboard/battery dead; README, Troubleshooting)"
  elif ls /sys/bus/surface_aggregator/devices 2>/dev/null | grep -q .; then echo "  SAM: controller up ($(ls /sys/bus/surface_aggregator/devices | wc -l) devices)"
  else echo "  SAM: controller not up"; fi
  grep -q 'ipu7_fw.bin failed' <<<"$klog" && echo "  camera: IPU7 firmware load FAILED this boot (driver probed inside the initramfs; README, Troubleshooting)"
  [ $DISTRO = fedora ] && for nvr in $(rpm -q kernel-core --qf '%{VERSION}-%{RELEASE}.%{ARCH}\n' 2>/dev/null); do
    rpm -q "kernel-modules-$nvr" >/dev/null 2>&1 || echo "  kernel $nvr: kernel-modules MISSING, most drivers absent (run: sudo ./install.sh deps)"; done
  grep -q 'acpi_mask_gpe=0xAB' /proc/cmdline && echo "  cmdline: acpi_mask_gpe=0xAB active" || echo "  cmdline: acpi_mask_gpe=0xAB MISSING"
  local sb; sb=$(mokutil --sb-state 2>/dev/null | head -1) || sb=; printf '  secure boot: %s' "${sb:-unknown}"
  if [ "$(id -u)" = 0 ] && command -v keyctl >/dev/null; then   # the kernel loads MOK keys only while Secure Boot is on
    local r found=; for r in .machine .platform; do keyctl list "%:$r" 2>/dev/null | grep -q 'DKMS module signing key' && found="$found $r"; done
    case "$sb" in *enabled*) echo ", DKMS key in kernel keyring:${found:- NONE (modules will be rejected)}";; *) echo ", DKMS key enrolled in MOK: $(mokutil --list-enrolled 2>/dev/null | grep -q 'DKMS module signing key' && echo yes || echo no)";; esac
  else echo; fi
  local ib iu; ib=$(command -v iptsd || true)
  if [ -z "$ib" ]; then echo "  iptsd: missing (run: sudo ./install.sh iptsd)"
  elif ldd "$ib" 2>/dev/null | grep -q 'not found'; then
    echo "  iptsd: $ib CANNOT START, missing $(ldd "$ib" | awk '/not found/{print $1}' | paste -sd' ') (distribution upgrade?); touchpad in firmware mouse mode. Rebuild: sudo ./install.sh iptsd"
  elif ! "$ib" --help >/dev/null 2>&1; then
    echo "  iptsd: $ib CANNOT START: $("$ib" --help 2>&1 | head -1); touchpad in firmware mouse mode. Rebuild: sudo ./install.sh iptsd"
  else
    iu=$(systemctl list-units --plain --no-legend 'iptsd@*.service' 2>/dev/null | awk '{print $1, $4}' | head -1)
    if [ -n "$iu" ]; then echo "  iptsd: $ib, $iu, virtual touchpad $(grep -q 'IPTSD Virtual Touchpad' /proc/bus/input/devices && echo present || echo MISSING)"
      # libinput's hysteresis margin comes from a udev property that a "change" event used to drop (91-iptsd-keep-fuzz.rules)
      local tpn; tpn=$(grep -l 'IPTSD Virtual Touchpad' /sys/class/input/event*/device/name 2>/dev/null | head -1 | sed 's#.*/\(event[0-9]*\)/.*#\1#') || tpn=
      if [ -n "$tpn" ] && grep -qE '^HysteresisMm *= *0*\.?[0-9]*[1-9]' /etc/iptsd.d/*.conf 2>/dev/null && ! udevadm info "/dev/input/$tpn" 2>/dev/null | grep -q 'LIBINPUT_FUZZ_35='; then
        echo "  touchpad hysteresis: LOST (a udev change event dropped it; the pointer may jitter under a resting finger). Restart iptsd: sudo systemctl restart 'iptsd@*'"; fi
      # after a suspend the pad's firmware is back in its mouse mode until iptsd starts again
      if systemctl show -p Wants suspend.target 2>/dev/null | tr ' =' '\n\n' | grep -qx 'iptsd-resume.service'; then echo "  touchpad after resume: iptsd is restarted (iptsd-resume.service)"
      else echo "  touchpad after resume: NOTHING RESTARTS iptsd (iptsd-resume.service is not enabled; the touchpad stays in mouse mode after a suspend; run: sudo ./install.sh iptsd)"; fi
      if ! grep -q ClickForce "$ib" 2>/dev/null; then echo "  touchpad click: this iptsd cannot set it (older build; run: sudo ./install.sh iptsd)"
      elif command -v sl7-touchpad >/dev/null; then echo "  touchpad click: $(sl7-touchpad show --line 2>/dev/null) (change with: sl7-touchpad)"; fi
      if [ -x /usr/local/bin/sl7-settings ]; then
        if grep -q 'Settings changed: applied' "$ib" 2>/dev/null; then echo "  settings window: sl7-settings (every touchpad setting applies while iptsd runs)"
        else echo "  settings window: sl7-settings, but this iptsd only applies the click settings while it runs (run: sudo ./install.sh iptsd)"; fi
      else echo "  settings window: not installed (optional: sudo ./install.sh gui)"; fi
    else echo "  iptsd: $ib, NOT RUNNING (touchpad in firmware mouse mode; run: sudo ./install.sh iptsd, then: journalctl -b -u 'iptsd@*')"; fi
  fi
  # the pad's firmware can reset itself; the kernel's driver then leaves it without touches until its controller is bound again
  if [ -d /sys/bus/pci/drivers/intel_quickspi ]; then
    if [ -x /usr/local/bin/sl7-touchpad-revive ]; then echo "  touchpad firmware resets: $(/usr/local/bin/sl7-touchpad-revive show --line 2>/dev/null || echo unknown)"
    else echo "  touchpad firmware resets: NOT WATCHED (sl7-touchpad-revive is not installed; a reset leaves the pad without touches until a reboot; run: sudo ./install.sh iptsd)"; fi
  fi
  local lc; lc=$(rpm -q libcamera 2>/dev/null) || lc=
  if [ -z "$lc" ]; then printf '  libcamera: %s\n' "$(cam --version 2>/dev/null | head -1 || echo unknown)"
  else case "$(rpm -q --qf '%{RELEASE}' libcamera)" in
    *sl7*) echo "  libcamera: $lc";;
    *) echo "  libcamera: $lc, DISTRIBUTION BUILD: the patched build is not installed (replaced by an update?); run: sudo ./install.sh libcamera";;
  esac; fi
  sl7_lock_check libcamera libcamera libcamera-ipa libcamera-tools
  [ -f /usr/share/libcamera/ipa/simple/ov02c10.yaml ] && echo "  tuning: ov02c10.yaml present ($(grep -c 'flickerPeriod\|temporalStrength' /usr/share/libcamera/ipa/simple/ov02c10.yaml) of 2 recent keys)" || echo "  tuning: ov02c10.yaml MISSING"
  # sl7-suspend-log.sh writes a synced "pre" line before every suspend and a "post" line after it:
  # a "pre" that is followed by another "pre", or by nothing, is a suspend that never resumed.
  local sl=/var/log/sl7-suspend.log
  if [ -r "$sl" ]; then
    awk '$2 == "pre"  { n++; if (open) { lost++; when = t }; open = 1; t = $1 }
         $2 == "post" { open = 0; last = $0; sub(/^[^ ]+ post [^ ]+ /, "", last) }
         END { if (open) { lost++; when = t }
               printf "  suspend log: %d suspends, %d never resumed%s\n", n, lost, (lost ? " (last one entered " when "; a hang, or the battery ran flat: README, Troubleshooting)" : "")
               if (last != "") print "  last resume: " last }' "$sl"
  elif [ -x /usr/lib/systemd/system-sleep/sl7-suspend-log.sh ]; then echo "  suspend log: hook installed, no suspend recorded yet"
  else echo "  suspend log: hook not installed (sudo ./install.sh configs)"; fi
  if command -v rpm >/dev/null && rpm -q vte291-gtk4 >/dev/null 2>&1; then
    case "$(rpm -q --qf '%{RELEASE}' vte291-gtk4)" in
      *sl7*) echo "  vte (GTK4 terminals): $(rpm -q vte291-gtk4), touchpad scroll patch";;
      *) echo "  vte (GTK4 terminals): $(rpm -q vte291-gtk4), distribution build (touchpad scrolls TUI programs one line per pixel; optional: sudo ./install.sh vte)";;
    esac
    sl7_lock_check vte vte291 vte291-gtk4 vte-profile
  fi
  # the speaker processing lives in the user's PipeWire session, which root cannot see
  if [ "$(id -u)" = 0 ]; then echo "  audio: per user; run ./install.sh status without sudo to see the speaker processing"
  else "$D/audio/install.sh" status 2>/dev/null | sed 's/^/  /' || true; fi
}

# A step of "all" that the steps after it do not need. One that ends early (cmd_libcamera does, for a
# libcamera other than 0.7.2 for one) used to end the script: no settings window, and no closing lines,
# which is where the instructions for the Secure Boot key are. It runs in a subshell with an errexit of
# its own; as the left side of "||" it would run with errexit switched off altogether.
ALL_FAILED=
step() {   # <name> <function>
  local rc
  set +e; ( set -e; "$2" ); rc=$?; set -e
  if [ $rc != 0 ]; then ALL_FAILED="$ALL_FAILED $1"; echo "== $1 did not finish (status $rc); going on with the rest =="; fi
}

# The speaker tuning is the second step of an installation and is not run from here: PipeWire's settings
# belong to the user and not to root, and the sound card only exists once the patched modules are loaded,
# which on a first installation is after the reboot. So "all" ends by naming the command, unless the user
# who called sudo has the tuning already or took it out on purpose (audio/install.sh remove leaves a note).
audio_next() {
  local c; c=$(user_home)/.config
  [ -e "$c/wireplumber/wireplumber.conf.d/60-sl7-speaker.conf" ] || [ -e "$c/sl7-audio/stock-by-choice" ] || \
    echo "Then the speakers, as yourself and without sudo: $0 audio"
}

case "${1:-help}" in
  deps) cmd_deps;; kernel) cmd_kernel;; configs) cmd_configs;; iptsd) cmd_iptsd;; libcamera) cmd_libcamera;; vte) cmd_vte;; gui) cmd_gui;; status) cmd_status;;
  audio) shift; exec "$D/audio/install.sh" "$@";;
  firmware) shift; exec "$D/firmware/sl7-firmware" "$@";;
  all) cmd_deps; SKIP_REGEN=1 cmd_configs; cmd_kernel; step iptsd cmd_iptsd; step libcamera cmd_libcamera; step gui cmd_gui; echo
       for s in $ALL_FAILED; do echo "NOT DONE: $s (its messages are above). When that is sorted out: sudo $0 $s"; done
       word="All done."; [ -z "$ALL_FAILED" ] || word="The rest is done."
       if [ -n "$KERNEL_FAILED" ]; then echo "NOT DONE: the kernel modules did not build (see the DKMS warning above and /var/lib/dkms/$DKMS_NAME/$DKMS_VER/build/make.log)."
       elif [ -n "$MOK_PENDING" ]; then echo "$word Reboot now. Press a key when the blue MOK manager screen appears (it times out after ~10 s), then Enroll MOK, Continue, Yes, enter the password you chose, Reboot."
       else echo "$word Reboot to activate the kernel modules and the command line."; fi
       [ -n "$KERNEL_FAILED" ] || audio_next
       cmd_status
       [ -z "$KERNEL_FAILED$ALL_FAILED" ] || exit 1;;
  *) sed -n '2,13p' "$0";;
esac
