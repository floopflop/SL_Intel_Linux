# Surface Laptop 7 (Intel) on Linux

Based on nierdal's bring-up work [here](https://github.com/linux-surface/linux-surface/issues/1710#issuecomment-5048324568) and Christian Schaller's work [here](https://blogs.gnome.org/uraeus/2026/10/15/aiandreverseengineerhardware/).

Fixes for the Surface Laptop for Business 7th Edition with Intel (Lunar Lake, ACPI id MSHW0551,
model 2107) on a stock distribution kernel. Developed and tested on Fedora 44 with kernel 7.2.x and
upgraded in place to Fedora 45, where it also runs on kernel 7.3.3;
the kernel part fetches the sources for whatever kernel you run and should work on any
distribution with 7.2 or newer. One command installs everything:

```
git clone https://github.com/floopflop/SL_Intel_Linux.git && cd SL_Intel_Linux
sudo ./install.sh all          # then reboot
./install.sh status            # afterwards: everything should say patched / active / present
./install.sh audio             # optional, without sudo: Microsoft's speaker tuning (downloads 0.9 GB once)
sl7-settings                   # a window for everything adjustable: touchpad, speakers, camera
```

Before you start:

- You need an external USB keyboard for the installation and until the first reboot after
  `install.sh all`: the internal keyboard hangs off the Surface Aggregator Module, which the stock
  kernel does not know on this model. Wi-Fi and the touchpad work out of the box. If `git` is
  missing, `sudo dnf install git` first.
- Network access is required: the kernel sources come from kernel.org, iptsd and the three libraries
  it links statically (fmt, spdlog, inih) from GitHub and wrapdb.mesonbuild.com, and the libcamera
  source package from Fedora.
  The libcamera rebuild is the slow part (tens of minutes).
- Secure Boot can stay on. DKMS signs the modules with a machine owner key (MOK). With Secure Boot
  on, `install.sh` asks you to choose a one-time password, and the next boot shows the blue MOK
  manager for about ten seconds: press a key before it times out, then Enroll MOK, Continue, Yes,
  enter that password, Reboot. If it times out the request is dropped; run
  `sudo mokutil --import /var/lib/dkms/mok.pub` and reboot again. Until this is done the patched
  modules do not load (`./install.sh status` says so). With Secure Boot off nothing is asked;
  `sudo ./install.sh kernel` prints how to enrol the key if you want to turn Secure Boot on later.

## What is fixed

| Area | Problem on a stock kernel | Fix | Where |
|---|---|---|---|
| Battery, AC, fan, keyboard, light sensor | Not present: upstream's MSHW0551 node group is for the Snapdragon model, where they are not SAM devices | Intel node group with battery/AC, performance profile with fan, SAM keyboard and sensors | `surface_aggregator_registry` module |
| Speakers | No sound: the BIOS declares a second RT1320 amplifier that never attaches, and the SoundWire card setup waits for it forever | Skip peripherals that have not enumerated after 1.5 s, renumber the real amp for UCM | `snd-soc-sdw-utils` module |
| Speaker sound (optional) | Thin and tinny: Windows runs Microsoft's speaker processing (correction EQ, bass and treble lift that grows as the volume drops, 4-band compressor, resonance limiters); Linux has a 100 Hz high-pass and a generic 10:1 compressor | The same chain with Microsoft's own numbers, read from the Surface driver pack, as a PipeWire sink in front of the speakers | `audio/`, per user: `./install.sh audio` |
| Webcam frame rate | 18.8 fps and a wrong pixel rate: the sensor runs from a 12 MHz clock, the driver only knows 19.2 MHz | Accept 12 MHz and scale both PLL multipliers (400 to 640) | `ov02c10` module |
| Webcam trails | Flickering horizontal line fragments behind moving objects: IPU7 capture DMA does not snoop the CPU caches and the driver flushes buffers only once | Flush each buffer before it is queued and when it is dequeued | `intel-ipu7-isys` module |
| Webcam picture | Flat, uncalibrated software ISP: vignetting, poor white balance, slow and bright exposure, noise, mains flicker bands | Lens shading from the module EEPROM, shading-aware AWB, fast exposure control with frame-length extension, anti-banding, spatial + temporal denoise, YUYV output for V4L2 apps | `libcamera/` patch + tuning |
| Touchpad | Blinks at the end of gestures, twitchy cursor after resume, two close fingers merged, scroll too fast, no palm rejection; iptsd stopped until the next boot or resume by package updates that run `udevadm trigger`; pointer twitching at touch-down and lift-off, slow motion in steps; pointer dead, slow or scrolling while a palm rests on the pad | Tracker-level lift grace, evdev fuzz (libinput hysteresis), cluster merging in the detector, motion scaling, thresholds, libinput palm quirk, udev rule that survives `change` events; motion conditioning per contact (speed-adaptive low-pass, settling after touch-down, no motion from a leaving finger, coasting for flicks only); finger count and touch state taken from the touches that are reported, not from every contact | our iptsd fork (`iptsd/build.sh`) + `configs/` |
| Keyboard dead at login screen | SAM keyboard appears ~8 s into boot, while the greeter starts | Load `surface_aggregator_registry` and `surface_hid` early | `configs/etc/modules-load.d` |
| Keyboard, battery, power button dead for a whole boot | `surface_serial_hub: failed to setup IRQ`: when the SAM driver loads before the Lunar Lake pin controller (it does once it sits in the initramfs), its wake-GPIO lookup fails and the driver gives up instead of deferring | modprobe softdep loading `pinctrl_intel_platform` first | `configs/etc/modprobe.d` |
| Camera gone after a DKMS build | dracut copies every out-of-tree module and its dependencies into the initramfs; the IPU7 driver then probes there without its firmware and never recovers | dracut omit list for the camera and audio modules | `configs/etc/dracut.conf.d` |
| Power button does not wake | Wakeup disabled on the serial hub the keyboard sits behind | udev rule enabling wakeup | `configs/etc/udev` |
| Battery drains while asleep (15-inch) | The microSD reader powers itself down when idle; at suspend the kernel wakes it, its PCIe link does not retrain, and the processor never reaches its deep idle state: about 1.5 W, a third of the battery in a night | Sleep hook that wakes the reader just before each suspend (keeping it awake all the time fixes sleep too, but costs 1 W while the laptop is on) | `configs/usr/lib/systemd/system-sleep` |
| Suspend aborts, Bluetooth dead | `btintel_pcie` fails to enter D2 | Unload before sleep, reload after | `configs/usr/lib/systemd/system-sleep` |
| Interrupt storm | SAM GPE 0xAB fires continuously | `acpi_mask_gpe=0xAB` on the kernel command line | `install.sh configs` |
| Camera pickers | 30+ raw IPU7 V4L2 nodes listed next to the real camera | WirePlumber rule hiding them | `configs/etc/wireplumber` |

Optional, not Surface-specific: `sudo ./install.sh vte` rebuilds Fedora's VTE (the terminal widget of
Ptyxis and GNOME Console) with a one-hunk patch so that two-finger scrolling inside programs that capture
the mouse (less, vim, htop, Claude Code's fullscreen UI) moves one wheel click per text line of finger
travel instead of one per pixel (VTE issue 2720, open). See "Terminal scrolling" below.

Not fixed:

- **A suspend can fail to resume**: lid opened, black screen, only a hard reset helps. linux-surface
  issue #2263 tracks an intermittent hang of this kind on this model; its reporter measured it on 52%
  of suspends with kernel 6.19.8 and on none of 12 with 7.2.13, and has withdrawn the SAM UART
  interrupt storm as its cause. Troubleshooting, last entry, shows how to tell such a hang from an
  empty battery and how to count them.
- **Sleep is not quiet**: with the lid closed the laptop wakes by itself every 20 to 50 minutes and
  goes back to sleep 25 s later. Every such wake comes through the embedded controller's wake signal,
  which `90-surface-sam-wakeup.rules` arms so that the keyboard and the power button can wake the
  laptop; they come about once per percent of charge, so its battery state messages are the likely
  cause. With the card reader hook in place the time in between is spent in deep idle.
  `/var/log/sl7-suspend.log` records every wake (same entry).

## How it works

**Kernel modules.** `kernel/fetch-sources.sh` downloads the handful of driver files the four
modules need from kernel.org, for exactly the kernel version being built for (`uname -r`, override
with `KERNEL_TAG=vX.Y.Z` if your distribution's version string does not map to a stable tag).
`kernel/port-patches.py` applies the fixes as anchored edits, so they survive line drift between
releases and fail loudly if the code they patch has changed. The modules are built out of tree and
installed in `/lib/modules/<kernel>/updates/` (or `extra/`, where Fedora's DKMS puts them; a
`depmod.d` file makes both take precedence over the distribution's copies). With `dkms` installed
(recommended, `install.sh deps` installs it on Fedora), `install.sh kernel` registers the tree
with DKMS so every kernel update rebuilds the modules automatically (network access is needed at
that time). Without DKMS, run `sudo ./install.sh kernel` after each kernel update; those modules are
unsigned, so that path needs Secure Boot off. Nothing in the
running kernel is modified; `uninstall.sh` returns to the distribution's modules.

Two side effects of out-of-tree modules are handled by `configs/`: dracut (and Fedora's DKMS, which
rebuilds every initramfs after each build) copies the modules and their dependencies into the
initramfs. There the SAM stack would load before the pin controller that provides its wake GPIO
and fail for the whole boot (`configs/etc/modprobe.d/surface-sam.conf` orders the two), and the
IPU7 camera driver would probe without its firmware (`configs/etc/dracut.conf.d/` keeps the camera
and audio modules out). `install.sh kernel` and `install.sh configs` install these files before the
initramfs is rebuilt, and rebuild it themselves when DKMS does not. On Fedora, installing `dkms`
can also pull in the newest kernel's `kernel-core` without its `kernel-modules` (through the
`kernel-devel-matched` dependency); `install.sh deps` completes such a kernel.

**Touchpad.** `iptsd/build.sh` clones our fork of iptsd, https://github.com/floopflop/iptsd
(linux-surface's iptsd plus the work for this laptop's haptic touchpad, on its branch `sl7`), checks
out the commit that the script names, and builds it
with fmt, spdlog and inih from iptsd's own meson wraps, linked statically: the installed binaries
depend only on the toolchain's runtime (glibc, libstdc++, libgcc_s). The distribution's sonames of
two of them changed with this release (Fedora 44 to 45: fmt 11 to 12, spdlog 1.15 to 1.17; inih is
built in as well so a future bump cannot bite), and a dynamically linked `iptsd-check-device` that no
longer starts makes udev silently stop
requesting the iptsd service, which leaves the touchpad in the firmware's raw mouse mode (see
Troubleshooting). The fork's udev rule matches `change` events too: udev rebuilds a
device's properties from the matching rules at every event, so after a bare `udevadm trigger` (the
udisks2 and nvme-cli package scriptlets run one at every update) the touchpad's hidraw node lost its
systemd tag, systemd stopped the iptsd service bound to it, and nothing started it again before the
next boot. `install.sh iptsd` installs everything to `/usr/local` together with the tuned configuration
(`configs/etc/iptsd.d/`), the libinput palm quirk and a udev rule that keeps libinput's hysteresis margin
across `change` events, rebuilding first when the built tree is
missing, still linked dynamically, has lost its libraries, or was configured by another meson
version. The service that restarts iptsd after resume (the touchpad firmware falls back to its native
mode after sleep) is part of the fork and is installed, enabled, with it. GNOME users may also want click-method `fingers` and tap-to-click.

**Webcam.** `libcamera/libcamera-0.7.2-sl7.patch` is a patch against libcamera 0.7.2 (the version
in Fedora 44 and 45). On Fedora, `libcamera/fedora-rpm.sh` rebuilds the distribution's source package with
it, again whenever Fedora has a newer source release or the patch changed, and `install.sh libcamera`
installs and version-locks the result, installs the tuning file
`libcamera/tuning/ov02c10.yaml` and restarts WirePlumber. On other distributions
`libcamera/source-build.sh` builds 0.7.2 from source with the same options and the installer copies
it over the system libcamera as root-owned files (pin the package afterwards). It then checks that
programs really load that copy, and does not install the tuning file otherwise: the stock library
rejects it. GNOME Camera, Firefox and other PipeWire
clients use the camera directly; V4L2-only applications (Zoom) need `pipewire-v4l2`:
`tools/zoom-camera.sh` launches Zoom through it.

**Speaker sound (optional, per user).** On Windows the speakers run through Microsoft's "Surface APO".
Its tuning is a readable JSON file per model in the Surface driver pack (`SurfaceAPO_3072.json` for the
13.8", `3074` for the 15"; the number is the audio controller's PCI subsystem id). `audio/fetch-tuning.py`
downloads the pack from Microsoft into `~/.cache/sl7-driverpack` and pulls the file out;
`audio/gen-tuning.py` turns it into a C header; `audio/sl7_speaker.c` is a small LADSPA plugin that runs
the chain with those numbers: volume, correction EQ per speaker, a low shelf and a high shelf that grow as
the volume drops (up to +20 dB below 100 Hz and +10 dB in the top octave) with a 60 Hz notch, a 4-band
compressor, seven narrow-band limiters between 135 and 800 Hz and a look-ahead limiter at -0.5 dBFS.
`audio/tests/check.py` drives the compiled plugin offline and compares it with the JSON (response within
0.15 dB at every volume step, each limiter at its limit, nothing above the ceiling under hostile input,
nor behind a model of the sound card's own high-pass, which comes after the plugin);
`audio/install.sh` refuses to install a plugin that fails. WirePlumber's software-DSP hook loads the
plugin as the sink "Surface Laptop Speakers" whenever the built-in speaker sink exists and hides the raw
sink from applications; the sink's volume is handed to the plugin instead of being applied by PipeWire,
because the chain depends on it. The raw sink itself stays at a low fixed volume (0.064, WirePlumber's
default for a new device) and the plugin's `Output gain` undoes that exactly, in floating point: if the
plugin is ever missing, what reaches the speakers directly is quiet instead of full level. On the sound
card the generic compressor is switched off and the DSP's
speaker volume lowered by 4 dB, which keeps the highest level the amplifier can see where the stock path
had it (about -4 dBFS): the amplifier runs without the protection firmware it has on Windows. The DSP's
100 Hz high-pass stays, so Microsoft's two high-passes (50 and 75 Hz) are replaced by one at 35 Hz. That
filter sits behind the plugin's ceiling, and a high-pass lets the peaks of hard-clipped bass grow again
(by up to 7 dB for a square wave), so the plugin runs a copy of it and holds the ceiling for its output too.
Measured on the 13.8" with a USB microphone (`audio/measure.py`, stepped tones; log of 2026-12-10): the
raw speakers are 23 dB down at 200 Hz and 7 dB up at 5 kHz against the midrange, the processed sound stays
within about 10 dB from 160 Hz to 12.5 kHz, the change matches the filter model within 1 dB, the bass is
clean (2 to 7% distortion, no buzz) at -6 dBFS at the amplifier, 1.5 dB under the highest level this
setup can send, and below 160 Hz the
speakers fall by 12 dB per octave, so a lower DSP high-pass would add nothing audible. The bass lift
therefore follows Microsoft's tables all the way; the treble lift stops 15 dB down, where it measured
level with the midrange (`Bass limit`, `Treble limit` below). Microsoft's files are not in this repository and the header generated from them
must not be committed. Headphones, HDMI and Bluetooth are untouched. Running `./audio/install.sh` again
(after a `git pull`, or when `status` says so) keeps the volume and what you changed in the tuning file.
`./audio/install.sh remove` goes back to the stock path.

**Terminal scrolling (optional).** GTK4 delivers touchpad scrolling in pixels and wheel scrolling in
notches; VTE's GTK4 build hands the deltas to mouse-capturing programs unconverted, so each pixel of
finger travel is one wheel click (and, on the alternate screen, `ceil(rows/10)` fake arrow keys). Plain
shell scrollback is unaffected (Ptyxis lets GTK scroll it, at the same speed as every GTK4 app), which
is why only TUI programs feel wrong. `vte/vte-touchpad-scroll-units.patch` divides pixel deltas by the
cell size; `vte/fedora-rpm.sh` rebuilds the distribution's `vte291` source package with it (again
whenever Fedora has a newer source release or the patch changed, otherwise it says "up to date") and
`install.sh vte` installs and version-locks the result (`vte291`, `vte291-gtk4`, `vte-profile`), then
terminals need a restart. Application-side knobs cannot do this: Claude Code, for instance, scrolls at
least one line per wheel event in GTK terminals, so `CLAUDE_CODE_SCROLL_SPEED` below 1 has no effect
there (its fractions work only on xterm.js-style terminals); with the patched VTE, 2 or 3 lines per event
(`CLAUDE_CODE_SCROLL_SPEED=3`, acceleration off) matches GTK applications. The lock holds this build
until VTE fixes the issue upstream; then drop it and go back to the distribution's packages, as
`uninstall.sh` does: `sudo dnf versionlock delete vte291 vte291-gtk4 vte-profile` and
`sudo dnf distro-sync 'vte291*' vte-profile`. A Fedora release upgrade may force that decision earlier,
if its Ptyxis needs a newer VTE: drop the lock, or run `vte/fedora-rpm.sh` once against the new source
package (it says so if the patch needs porting).

## Tuning knobs

**The window: `sl7-settings`** ("Surface Laptop 7 Settings" among the applications; `sudo ./install.sh gui`,
part of `all`). It has every value of this section on four pages, each with its explanation, its unit and
a button back to the default, and it never asks for a password:

- Touchpad: click weight, adaptive click and feedback strength; scroll and swipe speed, the flick
  threshold and the start of slow gestures; the pointer's filter, dead zone, landing and lifting; what
  counts as a palm; contact detection. A change is felt at once: iptsd applies its whole configuration
  while it runs, within a second during a touch and otherwise before the next touch. Two kinds wait
  until nothing touches the pad: contact detection, and the dead zone, for which the touchpad
  reconnects for a moment. The values go to `/etc/iptsd.d/99-zz-touchpad-settings.conf`, the file
  `sl7-touchpad` writes too; it only holds what differs from the file below, so the defaults of this
  repository keep applying to everything else.
- Speakers (with `./install.sh audio`): the tuning on and off, bass and treble lift at low volume, the
  volume curve, the single stages. A change goes to the running filter and into the graph file, so it
  also holds after the next login. Changing the volume curve moves the volume slider along, quieter
  step first, so the loudness stays where it is.
- Camera: brightness, mains frequency, when the frame rate drops in low light, exposure steadiness,
  noise reduction over time. The values are changed in the tuning file, which `install.sh gui` makes
  writable for the administrators' group; what was changed is noted at the end of the file, and
  `install.sh libcamera` carries it over into a newer tuning. The page offers to restart the camera
  service (WirePlumber; sound pauses for a moment), after which the camera uses the new values.
- Status: whether each part is installed and running, and the report of `./install.sh status`.

It needs PyGObject with GTK 4 and libadwaita 1.5 or newer (on Fedora Workstation they are there).
Scrolling a page never changes the slider or number under the pointer. `gui/tests/test_model.py` and
`gui/tests/smoke.py` test it without a screen, on copies of the files.

The same values by hand:

`/etc/iptsd.d/99-surface-laptop-7-touchpad.conf`: `ActivationThreshold`/`DeactivationThreshold`
(24/20), `PeakSuppressionRadius`/`Factor` (2 / 0.3, keeps close fingers apart), `LiftGraceMs` (30: how long a contact that disappeared is held before it is reported lifted; it
bridges three missing frames),
`TwoFingerMotionScale` (0.45, scroll/pinch speed), `MultiFingerMotionScale` (0.6, three-finger
gestures), `MotionScaleMaxSize` (1.68 cm, libinput's palm size: a longer touch, a resting thumb, is not
counted as a finger for those two scales), `TwoFingerStartTravel`/`TwoFingerStartScale` (2.0 mm at 1.0) and
`MultiFingerStartTravel`/`MultiFingerStartScale` (4.0 mm at 2.0): the start of a gesture is reported
at the start scale and not at the motion scale, because libinput and GNOME Shell only react after the
fingers have moved 1.5 mm (scroll) or 3.5 mm (swipe) and that travel is lost; with these values a slow
scroll starts after 1.5 mm and a slow swipe after 1.8 mm of finger travel; lower `MultiFingerStartScale`
towards 1 if resting fingers start swipes, `HysteresisMm` (0.12, libinput's dead zone: the travel before the pointer starts or
reverses), `RepositionCeiling` (not in the file, iptsd's own 0.15: a contact that is farther from where it was
a frame before, 18 mm to the side or 12 mm up or down on this pad, counts as a new touch; 0 switches that
off). Pointer feel, all per contact and in mm and mm/s: `FilterMinCutoff` (2.0 Hz; lower is
steadier at rest and slower to start), `FilterBeta` (0.6; higher follows fast motion more closely
and lets more noise into slow motion), `SettleMs`/`SettleSpeed` (150 / 8: after touch-down, motion
slower than this is ignored for that long), `BreakDrop`/`BreakSpeed` (0.12 / 30: a slow finger
whose signal has dropped this far is leaving and does not move the pointer), `CoastMinSpeed` (60:
only a two-finger lift faster than this keeps its momentum; lower it if scroll flicks stop dead, raise
it if a scroll drifts on after you stop; one finger never coasts). The file explains each with the measurement behind
it. iptsd applies a changed file while it runs (since 2026-12-11; `journalctl -b -u 'iptsd@*'` then says
"Settings changed: applied"); put your own values into a file that sorts after this one, which the
installer overwrites.
The click: `sl7-touchpad` chooses how hard a press has to be and how strong the haptic tick is, without
sudo and without restarting anything. Run it with no arguments and adjust both with single keys while
pressing the pad, or give the setting: `sl7-touchpad click light` (110 g; `medium` is 150 g, what the
pad does by itself; `firm` is 190 g; or any weight from 80 to 210), `sl7-touchpad haptic low` (`off`,
`low`, `normal`, `high`, `max`, or 0 to 100), `sl7-touchpad adaptive off`, `sl7-touchpad reset`. The
default here is 110 g, adaptive, with the pad's own tick strength.
How it works: the pad's firmware decides when a press becomes a click and plays the tick, and takes the
press and release force from the host. On Windows, Microsoft's touchpad processor sends them whenever
what is on the pad changes; iptsd now does the same, with the same table (`ClickForce`, `ClickAdaptive`
and `HapticIntensity` under `[Touchpad]`). Adaptive means: two fingers need about 50 g more than one and
three about 200 g more, a held click lets go only at 20 g with the finger at rest and only when the
finger lifts during a drag, and a finger that is moving fast, or several moving fingers, cannot click at
all. A palm cannot click and is not counted as a finger; for the click a palm is a contact longer than
2.5 cm, or longer than 1.7 cm within 1 cm of the left or right edge (`ClickPalmSize`, `ClickPalmEdge`,
`ClickPalmEdgeSize`). A thumb laid flat is shorter than that and clicks like a finger, also to hold the
button while another finger drags. `sl7-touchpad` writes `/etc/iptsd.d/99-zz-touchpad-settings.conf`
(writable for the administrators' group, wheel or sudo), and iptsd applies a change within a second
during a touch, otherwise before the next touch. The standard HID setting for click force is in the pad's
descriptor too; the firmware acknowledges it and ignores it.

`~/.config/sl7-audio/speaker-graph.conf`, the `control` block of the speaker plugin: `Enable` (0 passes
the sound through with only the volume applied, to compare), `Bass limit` and `Treble limit` (60 and 15:
how many dB below full volume the bass and treble lift keep following the volume; 60 is all of
Microsoft's lift, 0 none; raise `Treble limit` for a brighter sound at low volume), `DSP highpass` (1 while the sound card's DSP keeps its 100 Hz high-pass) and `Stages`
(bit mask: 1 EQ, 2 shelves, 4 compressor, 8 narrow-band limiters, 16 limiter). `Taper` (1.75) is the curve of
the volume slider: the gain is the slider's position to that power. PipeWire's own curve is the cube
(3), which is -18 dB half way and -36 dB at a quarter; Windows, for whose slider Microsoft made the
tuning, is close to 1.75 (-10.5 dB and -20 dB), and the tuning's volume-dependent stages only span the
top 25 dB. With 3 everything below half is too quiet to use. `Trim` (-4: the
attenuation applied after the plugin by the DSP volume) and `Output gain` (the inverse of the raw sink's
fixed volume) must match what the installer set up; leave them to it. `./audio/install.sh set Enable 0`
changes a control on the running filter until the next login; edit the file and run
`systemctl --user restart wireplumber` to keep a change. The level the amplifier can see is set in
`audio/install.sh` (`DSP_VOLUME_STEP`); read the comment there before raising it.

`/usr/share/libcamera/ipa/simple/ov02c10.yaml`, section `Agc`: `exposureValue` (brightness in
stops, -0.5), `flickerPeriod` (8333 us for 60 Hz mains, 10000 for 50 Hz, 0 off), `longExposureGain`
(gain above which the frame rate drops for longer exposures, 12), `hysteresis` (0.1). Section
`Denoise`: `temporalStrength` / `temporalChromaStrength` (0.5 / 0.75; lower if motion looks
smeared, 0 to disable), `temporalMotionLow` / `High`, the `chroma` and `luma` spatial curves.
libcamera reads the file when it sets the camera up. For applications that reach the camera through
PipeWire that is when WirePlumber starts: `systemctl --user restart wireplumber` (sound pauses for a
moment). A program that uses libcamera itself, such as `cam`, reads it at its own start.
`LIBCAMERA_SOFTISP_NOTEMPORAL=1` in the environment disables the temporal filter for comparisons.

## Firmware updates

Microsoft ships this laptop's firmware (UEFI, the System Aggregator that the keyboard and battery hang
off, Management Engine, touch, display and USB-C controllers) only inside its Windows driver pack, and
not on the Linux firmware service that `fwupdmgr update` uses. `firmware/sl7-firmware` takes the pack
and stages what is newer than installed through fwupd; the firmware flashes it at the next reboot, as
it does for Windows.

```
./firmware/sl7-firmware check ~/Downloads/SurfaceLaptop7withIntel_Win11_26100_<version>.msi        # no root: installed -> pack
sudo ./firmware/sl7-firmware stage ~/Downloads/SurfaceLaptop7withIntel_Win11_26100_<version>.msi   # asks first; then reboot on the charger
sudo ./firmware/sl7-firmware check ~/Downloads/SurfaceLaptop7withIntel_Win11_26100_<version>.msi   # after the reboot: versions and what the firmware made of each attempt
```

The pack is the "Surface Laptop 7th Edition with Intel" download from Microsoft's download centre (0.9 GB).
It needs `fwupd` and `7z` (`sudo dnf install 7zip`), and the charger: fwupd does not stage on battery.

- **What it offers.** Every firmware package of the pack (18 capsules in 26.114.42377.0) whose GUID is
  in this machine's own table of updatable components (the ESRT; 11 here, the other 7 are for other
  variants of the model) and whose version is higher than the installed one. It never downgrades.
  `--only uefi` (or `sam`, a GUID, several with commas) stages a part.
- **fwupd's signature check is switched off while it stages, and back on afterwards.** fwupd installs
  only archives signed for the Linux firmware service. The pack's signatures are Windows catalogs, which
  fwupd does not read and would not trust, so `stage` says what it is about to do and asks; then it sets
  `OnlyTrusted=false` in `/etc/fwupd/fwupd.conf`, stages, puts the file back byte for byte, and reads
  from the running fwupd that the check is on again. That also happens when fwupd refuses a capsule or
  the program is interrupted. After a crash or a power cut in those seconds the next run puts it back,
  as does `sudo ./firmware/sl7-firmware restore`; `./firmware/sl7-firmware status` says how things stand.
  If you set `OnlyTrusted=false` yourself, it is left alone.
- **What protects the flash.** The capsules are Microsoft's files, byte for byte: each is checked to be
  addressed to the component its `.inf` names and to be listed in the Microsoft catalog of its package,
  and the firmware checks Microsoft's signature on it before flashing, whatever fwupd is set to. A
  capsule the firmware rejects leaves the old version in place and shows up as the last attempt's
  status in `check`.
- **Run `check` again after the reboot.** A component can turn up that was up to date before: after
  the UEFI and System Aggregator update of 26.114.42377.0 the firmware reported no version (0) for the
  touch firmware, so the same version was offered and flashed once more, which put the number back.
- The archives are kept in `~/.cache/sl7-firmware/` (28 MB per pack); unpacking needs a gigabyte there
  for some seconds.

It reads any Surface driver pack the same way and only offers what the machine's ESRT lists, but only
this model's pack has been through it. `firmware/tests/check.py [PACK.msi]` runs its checks without
root and without touching fwupd or firmware.

## Troubleshooting

`./install.sh status` reports most of these. Kernel messages: `journalctl -kb`. Run `status` after
every distribution release upgrade (Fedora 44 to 45 broke only the touchpad daemon, see below; DKMS
rebuilt the modules and the version lock kept libcamera).

- **Touchpad twitchy, no gestures, no palm rejection**: iptsd is not running and the touchpad is in the
  firmware's raw mouse mode (`sudo tools/tpcheck.sh` reports events only on the raw quickspi-hid
  nodes). After a distribution upgrade `status` says `CANNOT START, missing libfmt.so.11
  libspdlog.so.1.15`: the iptsd binaries were linked against libraries whose sonames the upgrade
  changed, and udev ignores the failing `iptsd-check-device` without logging anything.
  `sudo ./install.sh iptsd` rebuilds iptsd (statically linked since 2026-11-04, so this cannot recur
  for fmt, spdlog or inih), reinstalls it and starts the service; no reboot is needed. `status` saying
  `NOT RUNNING` with a binary that starts usually means a udev `change` event stopped it (iptsd built
  before 2026-11-04; a package update ran `udevadm trigger`): `udevadm info /dev/hidrawN | grep
  CURRENT_TAGS` on the touchpad's node then lacks `systemd`, and `journalctl -b | grep 'Stopping iptsd@'`
  shows the stop. `sudo udevadm trigger --action=add --subsystem-match=hidraw` starts it again and
  `sudo ./install.sh iptsd` installs the fixed rule. Otherwise run the udev helper by hand,
  `sudo /usr/local/bin/iptsd-check-device /dev/hidrawN` (exit 0 and "is an IPTS device" expected;
  `udevadm test` cannot show this, it does not run `PROGRAM=`), and read `journalctl -b -u 'iptsd@*'`.
- **Internal keyboard, battery, AC and power button all missing for a boot**, with
  `surface_serial_hub serial0-0: error -EINVAL: failed to setup IRQ` in the log: the SAM driver
  probed before the pin controller. `sudo ./install.sh configs` installs the softdep and rebuilds
  the initramfs; reboot. (An external keyboard works meanwhile.)
- **Camera missing**, with `intel-ipu7 ... Direct firmware load for intel/ipu/ipu7_fw.bin failed`
  early in the log: the IPU7 driver was loaded from the initramfs. Same fix as above.
- **Modules fail with `Unknown symbol`** and `status` reports a kernel without `kernel-modules`:
  the kernel is half installed (Fedora, see above). `sudo ./install.sh deps` completes it, or
  `sudo dnf install kernel-<ver> kernel-modules-<ver> kernel-modules-extra-<ver>`; then reboot.
- **`version magic` errors**: modules built for another kernel were copied into this kernel's tree.
  `sudo ./install.sh kernel` removes stale copies and rebuilds.
- **DKMS did not build for a new kernel** (`dkms status` lacks the kernel): the build at kernel
  installation failed (no network, or kernel.org had no tag yet). `surface-laptop-7-intel-dkms.service`
  retries once the network is up at the next boot; `sudo ./install.sh kernel` builds right away.
- **Secure Boot rejects the modules** (`module verification failed` plus a load failure): the MOK key
  is not enrolled, so redo the enrolment above. `sudo ./install.sh status` shows which kernel keyring
  holds the key. Fedora's kernel accepts it from the platform keyring; a kernel that only consults
  the machine keyring needs the MOK certificate to be a CA certificate (`basicConstraints=CA:TRUE`,
  `keyUsage=keyCertSign`), so regenerate and re-enrol it that way.
- **`status` says `NOT VERSION-LOCKED`, or that libcamera is a `DISTRIBUTION BUILD`**: the patched
  libcamera and VTE packages are held by dnf version locks, and a lock is gone. `dnf versionlock
  clear` removes every lock, not only the one in the way; to release one package use `sudo dnf
  versionlock delete <name>`. A patched package without its lock is replaced by the next
  distribution update without a word, and `install.sh all` restores libcamera's lock but not VTE's
  (the VTE step is optional and not part of it). `sudo dnf versionlock add <names>`, as `status`
  prints it, restores a lock; `sudo ./install.sh libcamera` or `sudo ./install.sh vte` reinstalls a
  build that an update has already replaced and locks it again.
- **The battery drains with the lid closed** and every `post` line in `/var/log/sl7-suspend.log`
  says `s0ix=0s`: the processor never reaches its deep idle state. On the 15-inch model the cause
  seen here is the microSD reader, powered down by runtime power management when the suspend starts
  (table above): `journalctl -kb | grep -B3 'suspend devices took'` then shows `pcieport
  0000:00:1c.4: retraining failed` before a device suspend of about 3 s. The sleep hook
  `sl7-card-reader.sh` wakes the reader first, so that it is active when the suspend starts and
  goes down cleanly; `sudo ./install.sh configs` installs it. Waking the reader delays the suspend
  by about 3 s, and by about 9 s when the reader is slow to come back (two suspends in seven
  here). With the reader active at suspend the
  share of deep idle went from 0 to over 99% of a sleep. Do not simply keep the reader awake
  (`power/control` set to `on`): that fixes sleep as well, but an idle laptop then draws 2.85 W
  where it drew 1.8 W, because the processor cannot idle deeply while awake either. The 13.8-inch
  laptop here reaches deep idle without any of this.
- **The laptop does not come back from sleep** (lid opened, black screen, hard reset). First rule out
  an empty battery: without deep idle sleep costs about 1.5 W, so a laptop that went to sleep at 6%
  is off two and a half hours later, and the journal of that boot ends at `PM: suspend entry` exactly
  as it does after a hang; it then starts only on the charger, at a few percent. `./install.sh status` counts the
  suspends that never resumed from `/var/log/sl7-suspend.log`, which the sleep hook
  `sl7-suspend-log.sh` writes: a `pre` line, synced to disk, before every suspend and a `post` line
  after it. A `pre` without a `post` never resumed, whatever the journal kept (the kernel's messages
  of a suspend cycle are only written after a successful resume). `post` has the time away (`slept`),
  the part of it the SoC spent in its deep idle state (`s0ix`), the battery, the wake interrupt
  (`irq`) and the wakeup sources and ACPI GPEs that fired meanwhile (`fired`); `pre` has the battery,
  the number of Thunderbolt devices (`tb`) and the network interfaces with their drivers (`net`).
- **Speakers thin and quiet with dead volume keys, squashed, or the "Surface Laptop Speakers" device
  is gone** (only with `./install.sh audio`): `./install.sh status` (without sudo) says which. A
  missing sink means the plugin did not load, typically after a PipeWire or WirePlumber upgrade: the
  raw speaker sink, which applications cannot see, then plays unprocessed at its fixed low volume.
  `journalctl --user -b -u wireplumber | grep -i -e filter -e ladspa -e dsp` has the reason,
  `./audio/install.sh` rebuilds and reinstalls, `./audio/install.sh remove` goes back to the stock
  path. A warning that the DSP's compressor is on again means ALSA re-initialised the sound card
  (kernel or firmware update); the login unit `sl7-speaker-mixer.service` normally undoes that,
  `./audio/install.sh` does it by hand. The processing exists per user: another account, or the
  login screen, gets the plain speaker path, quieter than before because the compressor's make-up
  gain is off.

## Diagnostics

`gui/`: `sl7-settings`, the settings window (Tuning knobs), with its tests in `gui/tests/`.
`firmware/`: `sl7-firmware` (Firmware updates), with its tests in `firmware/tests/`.
`tools/`: `sl7-touchpad` (click weight and haptic strength; installed to `/usr/local/bin`), `haptic.py` (root; send click thresholds or tick strength straight to the pad, for experiments), `tpcheck.sh` (root; which device feeds libinput), `capture2.sh` (root; restarts iptsd when done; raw heatmap +
evdev recording with prompted gestures), `capture-feel.py` (root; `capture-feel.py palm` for thumbs and palms, `flick` for quick multi-finger flicks; a listen-only recording of the
raw reports with timestamps and of the touchpad's input nodes, prompted for landing, lifting, slow
motion, clicks and flicks; iptsd keeps running and `iptsd-replay` reads the result), `metrics.py` and `hmstats.py` (analyse an
`iptsd-replay` run of such a recording: `iptsd/src/build/src/iptsd-replay <raw.bin>`).
`libcamera/tools/`: `snap.py` (save a frame as PNG), `aetrace.py` (per-frame exposure, gain,
frame duration, brightness, banding metric), `noise.py` and `tnoise.py` (spatial and temporal
noise), `latency.py` (capture-to-delivery), `sensor-reset.py` (force a dark start),
`camdbg` (root; sensor registers, module EEPROM dump), `eeprom_nvm.py` and
`gen-ov02c10-tuning.py` (regenerate the tuning for your own module: the EEPROM dump comes from
`camdbg eeprom 8192`; the colour matrices come from the `OV02C10_MSHW0550_LNL.aiqb` file in the
Windows driver store, `ov02c10_extension.inf_amd64_*`, which this repository does not ship).
All camera tools run `cam` and need the camera to be free (close camera apps first).
`tools/report.sh` (ideally as root) collects everything about an installation into one text
file: `sudo ./tools/report.sh > report.txt`. Attach it when reporting a problem.
`/var/log/sl7-suspend.log` has one `pre` and one `post` line per suspend (Troubleshooting, last
entry); `uninstall.sh` removes the hook that writes it and leaves the log.

## License

GPL-2.0-or-later (see `LICENSE`). The kernel patches in `kernel/` are derived from the Linux kernel
and are GPL-2.0-only like the files they modify; the iptsd patches follow iptsd (GPL-2.0-or-later);
`libcamera/libcamera-0.7.2-sl7.patch` modifies libcamera and is LGPL-2.1-or-later like libcamera
itself. `audio/` is ours (GPL-2.0-or-later); the speaker tuning it uses is Microsoft's, is downloaded
from Microsoft by `audio/fetch-tuning.py` and is not redistributed here.
Copyright (C) 2026 the contributors to this repository.

## Details

`docs/engineering-log.md` is the day-by-day record with measurements, dead ends and the reasoning
behind each value above. The SAM and audio fixes come from nierdal's bring-up report in linux-surface issue #1710
(https://github.com/linux-surface/linux-surface/issues/1710), which is not redistributed here. Credits: nierdal (issue #1710 fixes), alex-lentz
(his iptsd fork with Sensel touchpad support was the base of the touchpad work until 2026-12-17), Christian Schaller (software ISP lens shading port).
The libcamera and iptsd changes were developed with the help of an AI coding assistant (Claude)
and reviewed and tested on this hardware.
