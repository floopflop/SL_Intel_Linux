# Surface Laptop 7 (Intel) on Linux

Fixes for the Surface Laptop for Business 7th Edition with Intel (Lunar Lake, ACPI id `MSHW0551`) on a
stock distribution kernel. Developed on the 13.8-inch model with Fedora 44 and 45, kernels 7.2 and
7.3. The kernel part should work on any distribution with kernel 7.2 or newer.

## Install

```
git clone https://github.com/floopflop/SL_Intel_Linux.git && cd SL_Intel_Linux
sudo ./install.sh all      # then reboot
./install.sh audio         # after the reboot, without sudo: the speaker tuning
./install.sh status        # everything should say patched / active / present
```

Before you start:

- **USB keyboard.** The internal keyboard is dead until the first reboot after `install.sh all`.
  Wi-Fi and the touchpad work out of the box.
- **Network.** Sources are downloaded during the build (kernel.org, GitHub, wrapdb.mesonbuild.com,
  Fedora). The libcamera rebuild takes tens of minutes.
- **Secure Boot can stay on.** The installer asks for a one-time password. The next boot shows the
  blue MOK manager for about ten seconds: press a key, then Enroll MOK, Continue, Yes, the password,
  Reboot. If it timed out: `sudo mokutil --import /var/lib/dkms/mok.pub`, then reboot again.

The parts, one by one:

| Command | What it installs |
|---|---|
| `sudo ./install.sh all` | `deps`, `configs`, `kernel`, `iptsd`, `libcamera` and `gui`. A step of the last three that fails is named at the end; the others still run |
| `sudo ./install.sh deps` | Build dependencies (Fedora; elsewhere it prints the list) |
| `sudo ./install.sh kernel` | The four patched modules, through DKMS, signed for Secure Boot |
| `sudo ./install.sh configs` | udev, systemd, modprobe, dracut, libinput and WirePlumber files, the kernel command line, a new initramfs |
| `sudo ./install.sh iptsd` | The touchpad daemon, `sl7-touchpad`, and the service that revives the pad when its firmware resets |
| `sudo ./install.sh libcamera` | Patched libcamera 0.7.2 and the camera tuning |
| `sudo ./install.sh gui` | `sl7-settings`, the settings window |
| `./install.sh audio` | The second step, after the reboot, per user and without sudo: Microsoft's speaker tuning, run by PipeWire |
| `sudo ./install.sh vte` | Optional, Fedora: touchpad scrolling in terminal programs |
| `./install.sh status` | Nothing: reports what is installed and active (no root) |

`sudo ./uninstall.sh` undoes it and prints what is left to do by hand: the distribution's libcamera and
VTE packages, the per-user speaker processing, the enrolled signing key.

## What is fixed

| Area | Problem on a stock kernel | Fix |
|---|---|---|
| Keyboard, battery, AC, fan, light sensor | Missing: upstream's `MSHW0551` entry is for the Snapdragon model | Intel device group in `surface_aggregator_registry` |
| Speakers | No sound: the card setup waits forever for a second RT1320 amplifier that the BIOS declares and that never attaches | `snd-soc-sdw-utils` skips peripherals that have not enumerated after 1.5 s |
| Speaker sound | Thin and tinny: Windows runs Microsoft's speaker processing, Linux does not | The same chain with Microsoft's numbers, as a PipeWire sink (`audio/`) |
| Webcam frame rate | 18.8 fps: the sensor's clock is 12 MHz, the driver only knows 19.2 MHz | `ov02c10` accepts 12 MHz and scales both PLL multipliers |
| Webcam trails | Flickering line fragments behind moving objects: IPU7 capture DMA does not snoop the CPU caches | `intel-ipu7-isys` flushes each buffer when it is queued and dequeued |
| Webcam picture | Vignetting, poor white balance, slow exposure, noise, mains flicker bands | libcamera patch and tuning: lens shading from the module EEPROM, shading-aware AWB, fast exposure, anti-banding, denoise, YUYV output |
| Touchpad | Pointer twitches at touch-down and lift-off, gestures blink, two close fingers merge, scrolling too fast, no palm rejection, daemon stopped by package updates | Our iptsd fork (`iptsd/build.sh`) and `configs/`; click weight and haptic strength become adjustable |
| Touchpad dead until a reboot | The pad's firmware resets itself (`Receive DIR` in the kernel log, seen once during a boot); the kernel's driver only notes it, and the pad then clicks but sends no touches | `sl7-touchpad-revive.service` binds the pad's controller to its driver again: back within seconds |
| Keyboard dead at the login screen | The SAM keyboard appears about 8 s into boot | SAM modules loaded early (`modules-load.d`) |
| Keyboard, battery, power button dead for a whole boot | The SAM driver loads before the pin controller and gives up (`failed to setup IRQ`) | modprobe softdep (`modprobe.d`) |
| Camera gone after a DKMS build | The IPU7 driver probes inside the initramfs, without its firmware | dracut omit list (`dracut.conf.d`) |
| Power button does not wake | Wakeup disabled on the serial hub | udev rule |
| Battery drains while asleep (15-inch) | The microSD reader keeps the processor out of deep idle: about 1.5 W | Sleep hook that wakes the reader before each suspend |
| Suspend aborts, Bluetooth dead | `btintel_pcie` fails to enter D2 | Sleep hook that unloads it before sleep and reloads it after |
| Interrupt storm | SAM GPE 0xAB fires continuously | `acpi_mask_gpe=0xAB` on the kernel command line |
| Camera pickers | 30+ raw IPU7 nodes listed next to the real camera | WirePlumber rule that hides them |
| Firmware updates | Microsoft ships them only inside its Windows driver pack | `firmware/sl7-firmware` stages them through fwupd |
| Terminal scrolling (optional, not Surface-specific) | In Ptyxis and GNOME Console, programs that capture the mouse (less, vim, htop) scroll one wheel click per pixel | VTE rebuilt with a one-hunk patch: one click per text line (VTE issue 2720) |

SAM is the Surface Aggregator Module, the embedded controller behind the keyboard and the battery.

### Not fixed

- **Sleep is not quiet.** With the lid closed the laptop wakes by itself every 20 to 50 minutes and
  sleeps again 25 s later. The wakes come from the embedded controller, probably its battery messages.

## How it works

### Kernel modules (`kernel/`)

- `fetch-sources.sh` downloads the driver files of the four modules from kernel.org, for the kernel
  being built for. `KERNEL_TAG=vX.Y.Z` overrides the tag.
- When kernel.org does not answer, it builds from the sources an earlier kernel of the same series
  (7.3.x) left in `/var/cache/surface-laptop-7-intel`. `status` names such a kernel;
  `sudo ./install.sh kernel` builds it from its own sources.
- `port-patches.py` applies the fixes as anchored edits: they survive line drift between releases and
  fail loudly when the code they patch has changed.
- DKMS rebuilds and signs the modules at every kernel update (the first kernel of a series needs
  the network). Without DKMS, run `sudo ./install.sh kernel` after each kernel update; those
  modules are unsigned, so Secure Boot must be off.
- The modules are built out of tree and take precedence over the distribution's copies;
  `uninstall.sh` returns to those.
- A rebuild that fails leaves a kernel the modules it had.

### Touchpad (`iptsd/`)

- `build.sh` builds our fork of iptsd, https://github.com/floopflop/iptsd (branch `sl7`), at the
  commit the script names.
- fmt, spdlog and inih are linked statically, so a distribution upgrade cannot break the daemon by
  changing a library version.
- It goes to `/usr/local`, with the tuned configuration (`configs/etc/iptsd.d/`), a libinput palm
  quirk and udev rules. A service restarts it after every resume.
- `sl7-touchpad-revive.service` (`tools/sl7-touchpad-revive watch`) follows the kernel log. When the
  pad's firmware has reset itself, it unbinds the pad's controller from `intel_quickspi` and binds it
  again, which resets and enumerates the pad as a boot does; udev then starts iptsd for the new
  device. Nothing less brings the touches back. `sudo sl7-touchpad-revive test` tries it out.
- The quirk is a marked block in `/etc/libinput/local-overrides.quirks`; other entries in that file
  are kept, also by `uninstall.sh`.

### Webcam (`libcamera/`)

- `libcamera-0.7.2-sl7.patch` is against libcamera 0.7.2, the version in Fedora 44 and 45.
- Fedora: `fedora-rpm.sh` rebuilds the distribution's source package; the result is installed and
  version-locked.
- Elsewhere: `source-build.sh` builds 0.7.2 from source and the installer copies it over the system's
  libcamera. Pin the package afterwards.
- PipeWire clients (GNOME Camera, Firefox) use the camera directly. V4L2-only applications need
  `pipewire-v4l2`: `tools/zoom-camera.sh` starts Zoom through it.

### Speakers (`audio/`, per user)

- A step of its own, after the reboot and without sudo: PipeWire's settings belong to the user, and
  the sound card only exists once the patched modules are loaded. Each account runs it once.
- On Windows the speakers run through Microsoft's "Surface APO". Its tuning is a JSON file in the
  Surface driver pack. `tuning/` holds its numbers as the plugin is compiled with them, so nothing
  is downloaded.
- `gen-tuning.py` made those headers; `--verify` compares one with the JSON. `fetch-tuning.py` gets
  the JSON from Microsoft (0.9 GB): for a model without a header, or to check against a newer pack.
- `sl7_speaker.c` is a LADSPA plugin that runs the same chain: correction EQ, a bass and treble lift
  that grows as the volume drops, a 4-band compressor, narrow-band limiters, a look-ahead limiter.
- `tests/check.py` compares the built plugin with the JSON; a plugin that fails is not installed.
- WirePlumber loads it as the sink "Surface Laptop Speakers" and hides the raw sink. Headphones, HDMI
  and Bluetooth are untouched.
- The sound card's generic compressor is switched off and its speaker volume lowered by 4 dB, so the
  amplifier never sees a higher level than on the stock path.
- `./install.sh audio remove` goes back to the stock path; `status` then stops asking for the tuning.

### Terminal scrolling (`vte/`, optional)

- GTK4 delivers touchpad scrolling in pixels, and VTE hands each pixel to mouse-capturing programs
  as a wheel click. The patch divides by the cell size.
- `sudo ./install.sh vte` rebuilds Fedora's `vte291` with it and version-locks the result. Restart
  the terminals afterwards.
- VTE fixed it upstream on 2026-12-05, after its 0.84.3 release, which Fedora ships and which still
  needs the patch. Once Fedora has a release with the fix:
  `sudo dnf versionlock delete vte291 vte291-gtk4 vte-profile`, then
  `sudo dnf distro-sync 'vte291*' vte-profile`.

## Settings

`sl7-settings` ("Surface Laptop 7 Settings" among the applications) has every adjustable value on
four pages: Touchpad, Speakers, Camera, Status. Each value comes with its explanation and a button
back to the default. It never asks for a password, and touchpad changes apply at once. It needs
PyGObject with GTK 4 and libadwaita 1.5 or newer.

The same by hand; each file explains its keys:

- **Touchpad:** `/etc/iptsd.d/99-surface-laptop-7-touchpad.conf` holds the defaults. The installer
  overwrites it, so put your own values in a file that sorts after it. iptsd applies a changed file
  while it runs.
- **Click:** `sl7-touchpad`, without sudo.

  ```
  sl7-touchpad                 # adjust with single keys while pressing the pad
  sl7-touchpad click light     # 110 g, the default; medium is 150 g, firm 190 g; or 80 to 210
  sl7-touchpad haptic low      # off, low, normal, high, max, or 0 to 100
  sl7-touchpad adaptive off    # the same weight whatever is on the pad
  sl7-touchpad reset
  ```

- **Speakers:** the `control` block of `~/.config/sl7-audio/speaker-graph.conf`, then
  `systemctl --user restart wireplumber`. `./audio/install.sh set NAME VALUE` changes the running
  filter until the next login.
  - `Enable`: 0 leaves only the volume, to compare.
  - `Bass limit`, `Treble limit` (60, 15): how far below full volume the lift keeps growing. Raise
    `Treble limit` for a brighter sound at low volume.
  - `Taper` (1.75): the volume slider's curve. PipeWire's own is 3.
  - Leave `Trim` and `Output gain` to the installer. The level the amplifier can see is
    `DSP_VOLUME_STEP` in `audio/install.sh`: read the comment there before raising it.
- **Camera:** `/usr/share/libcamera/ipa/simple/ov02c10.yaml`, then
  `systemctl --user restart wireplumber` (sound pauses for a moment).
  - `Agc`: `exposureValue` (brightness in stops, -0.5), `flickerPeriod` (8333 µs for 60 Hz mains,
    10000 for 50 Hz, 0 off).
  - `Denoise`: `temporalStrength` (0.5; lower it if motion looks smeared, 0 disables it).

## Firmware updates

Microsoft ships this laptop's firmware only inside its Windows driver pack, not on the service that
`fwupdmgr update` uses. `firmware/sl7-firmware` stages what is newer than installed through fwupd,
and the firmware flashes it at the next reboot.

```
./firmware/sl7-firmware check PACK.msi         # no root: installed -> pack
sudo ./firmware/sl7-firmware stage PACK.msi    # asks first; then reboot on the charger
sudo ./firmware/sl7-firmware check PACK.msi    # after the reboot: versions, and the result of each attempt
```

- `PACK.msi` is the "Surface Laptop 7th Edition with Intel" download from Microsoft's download centre
  (0.9 GB). It needs `fwupd`, `7z` (`sudo dnf install 7zip`) and the charger.
- It offers only components that this machine lists as updatable (its ESRT) and that are newer than
  installed. It never downgrades. `--only uefi` (or `sam`, or a GUID) stages a part.
- **fwupd's signature check is off while it stages, and back on afterwards.** fwupd cannot read the
  pack's Windows signatures, so `stage` says what it will do and asks. After a crash,
  `sudo ./firmware/sl7-firmware restore` switches the check back on; `status` shows how things stand.
- The firmware checks Microsoft's signature on every capsule before it flashes, whatever fwupd is set
  to. A rejected capsule leaves the old version in place.
- Run `check` again after the reboot: a component can turn up that was up to date before.

## Troubleshooting

`./install.sh status` reports most of these; run it after every distribution upgrade. Kernel
messages: `journalctl -kb`.

| Symptom | Cause | Fix |
|---|---|---|
| Touchpad twitchy, no gestures, no palm rejection | iptsd is not running; the pad is in the firmware's mouse mode | `sudo ./install.sh iptsd` (no reboot). Log: `journalctl -b -u 'iptsd@*'` |
| Touchpad dead, but a press still ticks; `intel_quickspi ...: Receive DIR` in the log | The pad's firmware reset itself and nothing re-initialized it (`sl7-touchpad-revive.service` not installed or not running) | `sudo sl7-touchpad-revive now` (no reboot), or `sudo ./install.sh iptsd`, which installs the service. Without either: `echo 0000:00:10.1 \| sudo tee /sys/bus/pci/drivers/intel_quickspi/unbind`, then the same with `bind`. Log: `journalctl -b -u sl7-touchpad-revive` |
| Keyboard, battery, AC and power button missing for a boot; `surface_serial_hub ... failed to setup IRQ` in the log | The SAM driver probed before the pin controller | `sudo ./install.sh configs`, then reboot. An external keyboard works meanwhile |
| Camera missing; `ipu7_fw.bin failed` early in the log | The IPU7 driver was loaded from the initramfs | The same |
| Modules fail with `Unknown symbol` | A kernel without its `kernel-modules` (Fedora: installing `dkms` can pull in a new `kernel-core` alone) | `sudo ./install.sh deps`, then reboot |
| `version magic` errors | Modules built for another kernel | `sudo ./install.sh kernel` |
| DKMS did not build for a new kernel | The first kernel of a series (7.4.0) was installed without network, or before kernel.org had its tag | Retried at the next boot; `sudo ./install.sh kernel` builds right away |
| `module verification failed` and the modules do not load | The MOK key is not enrolled | Redo the enrolment (Install). `sudo ./install.sh status` shows which keyring holds the key |
| `status` says `NOT VERSION-LOCKED` or `DISTRIBUTION BUILD` | A dnf version lock on the patched libcamera or VTE is gone | `sudo dnf versionlock add <names>` as `status` prints it, or `sudo ./install.sh libcamera` / `vte` again |
| Battery drains with the lid closed; every `post` line in the suspend log says `s0ix=0s` | The processor never reaches deep idle. On the 15-inch: the microSD reader (`pcieport 0000:00:1c.4: retraining failed` in the log) | `sudo ./install.sh configs` installs the sleep hook |
| The laptop does not come back from sleep | A hang, or the battery ran flat | `status` counts the suspends that never resumed |
| Speakers thin and quiet, or "Surface Laptop Speakers" is gone (with `./install.sh audio`) | The plugin did not load, typically after a PipeWire or WirePlumber upgrade | `./audio/install.sh`. Log: `journalctl --user -b -u wireplumber` |

- **Version locks:** release a single one with `sudo dnf versionlock delete <name>`.
  `dnf versionlock clear` removes them all.
- **Card reader:** do not keep it awake instead (`power/control` set to `on`): that costs 1 W
  whenever the laptop is on.
- **Secure Boot outside Fedora:** a kernel that only consults the machine keyring needs the MOK
  certificate to be a CA certificate (`basicConstraints=CA:TRUE`, `keyUsage=keyCertSign`).
- **Suspend log:** `/var/log/sl7-suspend.log` gets a `pre` line before each suspend and a `post`
  line after it. A `pre` without a `post` never resumed.
  - `post`: time away (`slept`), the part of it in deep idle (`s0ix`), the battery, the wake
    interrupt (`irq`), the wakeup sources and ACPI GPEs that fired (`fired`).
  - `pre`: the battery, Thunderbolt devices (`tb`), network interfaces and their drivers (`net`).

## Tools

| Tool | Purpose |
|---|---|
| `tools/report.sh` | Everything about an installation in one file: `sudo ./tools/report.sh > report.txt`. Attach it when you report a problem |
| `tools/sl7-touchpad` | Click weight and haptic strength (installed to `/usr/local/bin`) |
| `tools/sl7-touchpad-revive` | What the kernel log says about resets of the pad's firmware; `now` re-initializes the pad, `test` pretends a reset (root); `watch` is the service (installed to `/usr/local/bin`) |
| `tools/tpcheck.sh` | Which device feeds libinput: iptsd or the firmware's mouse mode (root) |
| `tools/capture-feel.py`, `capture2.sh`, `capture.py` | Prompted touchpad recordings (root); `iptsd-replay` reads the first two |
| `tools/metrics.py`, `hmstats.py` | Analyse an `iptsd-replay` run of such a recording |
| `tools/haptic.py` | Send click thresholds or tick strength straight to the pad, for experiments (root) |
| `tools/zoom-camera.sh` | Zoom through `pipewire-v4l2` |
| `audio/measure.py` | Speaker response with a microphone, in stepped tones |
| `libcamera/tools/` | `snap.py` (a frame as PNG), `aetrace.py` (exposure per frame), `noise.py`, `tnoise.py`, `latency.py`, `sensor-reset.py`, `camdbg` (root: sensor registers, EEPROM dump). Close camera applications first |
| `libcamera/tools/gen-ov02c10-tuning.py`, `eeprom_nvm.py`, `cpff.py` | Regenerate the tuning for your own module, from `camdbg eeprom 8192` and the `.aiqb` file of the Windows driver (not shipped here) |
| `gui/tests/`, `firmware/tests/`, `audio/tests/`, `tools/tests/` | Offline tests of the settings window, the firmware tool, the speaker plugin and the touchpad revival |

## License

GPL-2.0-or-later (`LICENSE`), except where a patch follows the code it modifies:

- `kernel/`: GPL-2.0-only, like the kernel files.
- `libcamera/libcamera-0.7.2-sl7.patch`: LGPL-2.1-or-later, like libcamera.

The numbers in `audio/tuning/` are Microsoft's speaker tuning, taken from the Surface driver pack:
they are not ours to license. Microsoft's files themselves are not in this repository.
Copyright (C) 2026 the contributors to this repository.

## More

`docs/engineering-log.md` is the day-by-day record: the measurements, the dead ends and the reasoning
behind each fix and each value. The libcamera and iptsd changes were developed with the help of an AI
coding assistant (Claude) and reviewed and tested on this hardware.
