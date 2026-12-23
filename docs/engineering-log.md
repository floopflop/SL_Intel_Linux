<!-- Development log, kept verbatim. Paths such as webcam/tools/... and ipu7/... refer to the development tree this repository was distilled from; the shipped equivalents are listed in README.md. -->

# OV02C10 on Surface Laptop 7 (Intel): findings log

## 2026-10-27 baseline
- libcamera `cam` capture: 1928x1092, 18.78 fps (sensor PLLs tuned for 19.2 MHz, fed 12 MHz).
- ACPI (DSDT, \_SB_.PC00.I2C5.CAMF): _HID OVTI02C1, _CRS lists I2C 0x36 (sensor) AND 0x50
  (module EEPROM) at 400 kHz on I2C5 (Linux i2c-3). _DEP ICL0 (INT3472, GPIOs GPI5 pins 0x17/0x16,
  GPI0 pin 0x25). SSDB (108 bytes) has u32 12000000 at offset 0x56 = declared MCLK 12 MHz.
- Windows driver store: ov02c10.inf (Intel sensor driver, no sensor parameters in INF/registry),
  ov02c10_extension.inf "Surface Camera Front Extension" with OV02C10_MSHW0550_LNL.aiqb/.cpf and
  graph_settings_OV02C10_MSHW0550_LNL.bin; iacamera64 (IPU7 AVStream), iaisp64 (ISP, PCI 8086:645D).
- .aiqb (CPFF container, tools/cpff.py): general_data = 1928x1092, 10 bit. Records present:
  black_level, black_level_global, optics_and_mechanics, lens_shading_4x4 (+ratio),
  chromaticity_response, nvm_info, analog_gain_conversion, digital_gain, advanced_color_matrices,
  hdr, noise. Tuning project "MSFT_Lodgepole_LNL_OV02C10.IPU7X", IQStudio 24.40.
- graph settings blob: output streams NV12 1920x1080 @ 30 fps and 1280x720; sensor 1928x1092.
  => Windows uses the same sensor frame at 30 fps: the delta is purely the PLL for 12 MHz.
- Linux driver (7.2.11): PLL regs written: 0x0301=08 0x0303=06->05 0x0304=01 0x0305=e0->90
  0x0313=40 0x0316=90 0x031c=4f 0x3016=32 (2 lane); HTS 0x0474 VTS 0x0918 -> ~79.6 MHz SCLK @30fps.
  Measured 18.78 fps = 30 * 12/19.2 exactly, so the frame clock scales with MCLK (no fixed ref).

## 2026-10-27 PLL registers read back (dump_regs=1, after mode + 2-lane tables, 12 MHz MCLK)
    0x0300: 70 08 00 05 01 90 70 00
    0x0308: 00 10 00 05 01 68 00 05
    0x0310: 01 01 00 40 04 01 90 02
    0x0318: 03 01 01 00 4f 01 09 00
    timing: 3016=32 380c=04 380d=74 380e=09 380f=18 3808=07 3809=88 380a=04 380b=44 4800=64 4837=10
Both PLL feedback multipliers are 0x0190 = 400: PLL1 (MIPI) at 0x0304:0x0305, PLL2 (system/pixel
clock) at 0x0315:0x0316. Frame rate is governed by PLL2, which is why the earlier blind attempt on
0x0304/0x0305 alone changed nothing.

## Experiment 1: both multipliers 400 -> 640 (= 400 * 19.2/12)
    reg_override=0x0304=0x02,0x0305=0x80,0x0315=0x02,0x0316=0x80
Result: 30.05 fps (was 18.78), frames 1928x1092 SGRBG10 intact (no duplicated rows, coherent
image), only the usual single "Short packet discarded" at stream start. Same VCO frequencies as
the 19.2 MHz design, so link frequency (400 MHz) and all timing registers stay valid.
Implemented as ov02c10_pll_12mhz[] selected by clk_get_rate() in probe: ov02c10-12mhz-clock.patch.

## Module EEPROM (I2C 0x50, 16-bit addressing, powered via runtime PM 'on')
First 512 bytes: 16-byte header (01 06 00 00 0a 02 db 59 c0 67 0b 07 05 67 3d 28) then
shading-like planes: values ~0 at the optical centre rising to ~130 at edges, period 11 columns.
Full size/layout still to be read (eeprom 4096).

## Installed: driver with built-in 12 MHz PLL table -> 30.05 fps without any override parameter.
Module: ~/surface-sl7-patches/out/ov02c10.ko (also carries the reg_override/dump_regs debug knobs,
both off by default). Clean patch for upstream: ov02c10-12mhz-clock.patch (applies to v7.2.11).
EEPROM: >= 4096 bytes used (read ended mid-data), 16-byte header, shading-like region, 0xff gap,
second data region. Decode pending (needs 8192-byte read); only relevant for per-unit LSC tuning.

## 2026-10-27 colour tuning
- Stock libcamera 0.7.2 soft ISP: algorithms BlackLevel/Awb/Ccm/Adjust/Agc only, no lens shading,
  no CameraSensorHelper for ov02c10 (so AGC treats gain codes 16..248 as 16x..248x). Result: dark,
  flat, desaturated image (before.png).
- Tuning container (.aiqb, tools/cpff.py) decoded with own parser:
  * black_level: per-gain table 16378..16651 (16-bit units) = 64 DN at 10 bits -> blackLevel 4096.
  * advanced_color_matrices: 7 illuminants 2300/2745/2775/3606/4711/5929/6740 K, rows sum to 1.0.
  * lens_shading_4x4: header 46 B (u16 sets=6, channels=4, 63x47 at +16; set 0 chromaticity floats
    at +28), per set 4 grids Q5.11 (2048 = unity, min at centre) + 22-byte descriptor holding the
    next set's chromaticity. Channel order is the sensor's Bayer order Gr,R,B,Gb (grids 0 and 3
    agree to 0.015; red has the strongest falloff, corner gains R 4.2-5.2, G 3.9, B 3.7-4.0).
  * analog_gain_conversion record is empty; gain model taken from the kernel driver: code/16.
- Radial polynomial fit (libipa LscPolynomial, r normalised to frame corner, 16:9 geometry):
  RMS 0.02-0.04 gain units per channel. Generated tuning/ov02c10.yaml (tools/gen-ov02c10-tuning.py).
- libcamera patch (libcamera-0.7.2-lsc-ov02c10.patch): cschalle's soft-ISP lens shading + AWB
  8-bit statistics normalisation ported to 0.7.2 (4 hunks redone, 12P debayer variants added),
  plus CameraSensorHelperOv02c10 {blackLevel 4096, AnalogueGainLinear{1,0,0,16}}.
  RPMs: ~/rpmbuild (release 2.sl7). Install: tools/04-install-tuning.sh.

## Colour cast on first install (2.sl7): AWB disabled by double normalisation
First patched build gave R/G/B 127/129/56 (yellow-green) with IPASoftAwb logging gains 1/1/1 and
8890 K. Cause: cschalle's "Normalise statistics sums to 8 bits" fix is for 0.7.1; 0.7.2 already does
`sharedStats_->sum_ >>= sumShift_` in SwStatsCpu::finishFrame, so the ported hunk divided the sums a
second time, they fell below the black-level offset, were clamped and every gain came out 1.0.
Fix: dropped that part (swstats_cpu.cpp back to stock) -> build 3.sl7.
Also: LIBCAMERA_IPA_CONFIG_PATH is not an override in 0.7.2; use LIBCAMERA_SIMPLE_TUNING_FILE=<yaml>.

## 3.sl7: AWB works (R 1.05 / B 2.56, 3052 K) but LSC adds a blue-magenta cast + purple corners
Variants via LIBCAMERA_SIMPLE_TUNING_FILE: full 123/113/145, no-CCM 124/120/135, no-LSC 81/80/78
(neutral, darker). So the cast and the extra brightness come from LSC. Reason: the soft ISP takes
AWB/AE statistics from the raw frame (pre-LSC), so per-channel differences in the grids' frame means
re-shift the balance AWB already set, and the ~1.9x mean gain brightens past the AE target.
Fix in lsc.cpp (4.sl7): equalise each channel grid's mean to the green mean (keeps spatial colour
shading, leaves the global balance to AWB) and publish meanGain; agc.cpp maps histogram levels by
meanGain so exposure is judged on the corrected output.

## 4.sl7: blue cast persists; synthetic single-channel shading probes show the real bug
Flat / only-b / only-g / only-r polynomial sets (LIBCAMERA_SIMPLE_TUNING_FILE): channel isolation
is right (only-b moves only blue), but the applied gain is 3-7x too strong in linear terms, and
only-g lifts R and B at the image centre too. The soft ISP runs the GPU debayer here (Xe, EGL),
and the fuzzed shader hunk had put `rgb *= 1 + lsc` BEFORE `rgb = (rgb - blacklevel) / ...`, so
the pedestal was multiplied too; in a dim room (signal near black) that explodes the correction
and the mean-equalisation of R/B then shows up as a centre colour shift.
Fix (5.sl7): multiply after black-level removal, with a dedicated lscCoord varying (textureIn)
instead of the stride-scaled center.xy.

## 5.sl7 result (installed)
Synthetic probes now behave: only-b lifts only blue at the corners (x1.11 gamma-space over the
corner region), only-r only red, only-g green plus the intended uniform mean-equalisation on R/B.
Real capture: AWB R 1.06 / B 2.53 at 3077 K; centre B/G 0.96 vs 0.91 without LSC, corners B/G
0.92-1.10 vs 0.94-1.11 without LSC (no colour cast), corner brightness x1.6 (gamma space) =
the intended vignetting correction. Frame means 79/78/75 (neutral). Scene is dim: AE pinned at
exposure 2320 lines / gain 15.5x, so images stay dark and noisy in this room; the soft IPA does
not lengthen vblank to trade frame rate for exposure (same limitation the X1 project noted).
Installed: libcamera 0.7.2-5.sl7 (RPMs in ~/rpmbuild/RPMS/x86_64, version-locked),
/usr/share/libcamera/ipa/simple/ov02c10.yaml. Patch: libcamera-0.7.2-lsc-ov02c10.patch.

## 2026-10-28 low-light work (6.sl7)
Noise analysis in a moderately lit room: raw stream clean (120 frames, no drops/glitches/flicker),
AE at exposure max 2320 lines with ~10x analogue gain; corner crops show chroma speckle = gain
noise x LSC corner gain. Changes:
- simple pipeline: V4L2_CID_VBLANK added to DelayedControls (vblankDelay) so the IPA may set it.
- IPA: configure() reads the VBLANK range; frame length extendable to 2x default (30 -> 15 fps);
  exposure limit tracked as frameHeight + vblank - margin (margin from default range = 8 lines);
  processStats reads/sets VBLANK; FrameDuration metadata published.
- AGC order (dark): exposure -> gain to 4x -> frame length to 2x -> remaining gain. Bright: mirror.
  Exposure is never raised above the limit of the frame length already applied (the driver
  re-ranges the exposure control only when the new blanking takes effect).
- LSC: strength 1.0 up to 4x gain, fading linearly to 0.5 at max gain (recomputed on 0.05 change).

## 7.sl7: constant-brightness rebalance between gain and frame length
6.sl7 only extended the frame when the scene was too dark; a satisfied loop at 10x gain never
moved. 7.sl7 adds a rebalance at steady state: gain > 4x -> lengthen frame 8%/step and move the
gain into exposure (two-phase: frame first, exposure next frame once the driver re-ranges);
frame extended and gain < 4x/1.08 -> shorten frame and take the difference back as gain.
Result in the test room: 30 fps/10x -> 15.05 fps, exposure 4648 of 4656 lines, gain 4.75x.

## Magenta horizontal line in GNOME Camera (1920x1080 output): stock GPU debayer bug
Reproduced with cam at 1920x1080 (rows 240 and 720) and 1280x720 (row 400), also with LSC
disabled; absent at the native 1928x1092. In bayer_unpacked.frag the sample position (center.xy)
and the pixel index used for the Bayer phase (center.zw) are interpolated separately; with a
scaled output their rounding disagrees on some rows and the row is demosaiced with the wrong
phase. Fix (8.sl7): snap the sample position and the neighbour taps to the centre of the texel
floor(center.zw) refers to, using tex_step. Worth sending upstream on its own.
8.sl7 verified: no anomalous rows/columns at 1920x1080 or 1280x720; at native 1928x1092 only the
two rightmost columns (1923-1924) deviate slightly (border tap clamping, pre-existing, invisible).
Reminder: after `systemctl --user restart wireplumber`, wait before any cam capture or the libcamera
camera node is skipped ("no camera found") until the next restart.

## 9.sl7 (2026-10-28): GPU chroma denoise
Second render pass in DebayerEGL: the debayer shader renders into an RGBA8 texture at the output
size (SWAP_BLUE moved to the last pass), then shaders/denoise.frag writes the DMA-BUF: 7x7
bilateral in BT.601 YCbCr of the gamma encoded image; chroma weights = spatial x chroma distance
x luma guidance (guide sigma = max(3 luma sigma, 2 chroma sigma); with a 0 guide sigma the
filter silently became a pass-through, found via a passthrough tuning variant); luma gets its own
bilateral blended by lumaStrength. New IPA algorithm "Denoise" (algorithms/denoise.cpp) maps the
analogue gain to sigmas (piecewise linear in log gain; falls back to activeState.agc.again when
the frame context has no gain yet, which is the normal case at prepare() time), via new
DebayerParams.denoise and a denoiseEnabled flag in soft.mojom init -> SoftwareIsp -> Debayer::
configure (CPU debayer ignores it with a warning). Cost: 5.4 -> 8.3 ms/frame at 1920x1092 (Xe).
Tuning (gen-ov02c10-tuning.py): chroma 3/10/22 at gain 1/4/16, luma 0/2/5, lumaStrength 0.5.
Measurement (tools/noise.py <label> <frames>: temporal std per Y/Cb/Cr with per-frame mean removed,
spatial chroma high-pass std, 1:1 crops noise-<label>-{centre,corner}.png), static ceiling corner
at gain 5.5x: spatial chroma HP 5.26/3.92 -> 1.51/1.03, temporal Cb/Cr 6.19/4.84 -> 2.99/2.35,
luma 5.76 -> 5.35. Ceiling grid lines and centre detail intact.
Methodology trap: the build-tree libcamera (LD_LIBRARY_PATH to ref/libcamera-work/build) loads
src/ipa/simple/data/uncalibrated.yaml unless LIBCAMERA_SIMPLE_TUNING_FILE is set; always pin
the tuning file when comparing against the installed build.
Dev loop that avoids rpmbuild: ninja -C ref/libcamera-work/build, then run cam/noise.py with
LD_LIBRARY_PATH=$B/src/libcamera:$B/src/libcamera/base (the build tree's signed IPA is picked up).

## 10.sl7 (2026-10-28 evening): user report after 9.sl7 -> two pre-existing bugs, one install trap
User saw in GNOME Camera: green cast, worse colour noise, and after moving "a cascade of noise where
I was before that pulses and flickers before dying down". Journal showed Snapshot's PipeWire node
runs inside wireplumber, which still had the OLD libcamera 8.sl7 + old IPA mapped ("(deleted)" in
/proc/<pid>/maps): the denoiser was not even running. 04-install-tuning.sh now restarts wireplumber
for $SUDO_USER (and picks the newest RPM release when several coexist).
- Pulsing: tools/aetrace.py (per-frame exposure/gain/frame duration + mean Y of a static region +
  a banding metric) showed +5/-5 Y pulses at every gain<->exposure rebalance step: exposure landed
  one frame before the gain drop. The default sensor delays (exposure 2, gain 1) are wrong for the
  OV02C10; gain also takes 2 frames. Added an "ov02c10" entry to camera_sensor_properties.cpp
  (unit cell 1.116 um per OmniVision's OV02C brief, delays 2/2/2/2). Verified: steps now +-0.4 Y.
- Green cast: CCM rows all sum to 1, so it is AWB: grey world over the whole frame is biased by the
  person/warm objects and the CCM amplifies the residual (ceiling Cb/Cr -4/-9 at ~4300 K fluorescent).
  Stats now carry per-luma-bin colour sums (SwIspStats::binSum_[64], accumulated in the stats
  macros, merged/shifted in finishFrame); Awb gained tuning keys lumaWeight (exponent on luminance
  above black; 0 = old behaviour) and clipBins (top histogram bins excluded as clipped). Measured on
  the ceiling: plain -3.5/-10.7; w=1 -3.0/0.0; w=2 +3.5/-7.0; w=3 +3.8/-10.5 (higher exponents hand
  the balance to the fluorescent tube); w=1 + clipBins 16: -0.2/-0.4 -> chosen.
- Mains flicker (120 Hz) banding is measurable but small (band metric 0.5-2.5 vs ~4 at startup) and
  depends on exposure mod 8.33 ms; an anti-banding exposure quantisation would be the next AE step.

## 11.sl7: motion blur from the frame-length extension; threshold made tunable
With 10.sl7 in GNOME Camera the cast was better but "significant motion induced artifacts" remained.
aetrace + crops (AETRACE_SAVE=dir keeps 480x360 centre crops around brightness jumps) showed the AE
at 66 ms exposure / 15 fps in the user's room (gain ~6x > the 4x long-exposure threshold), with the
face visibly smeared on movement. Also the AE target (MSV 2.5 of 5 on the raw histogram, stock
libcamera) is bright: the ceiling sits at Y~195, so the AE keeps asking for more light.
Change: Agc tuning key longExposureGain (default 4.0 = previous behaviour); the OV02C10 tuning sets
12.0, so the frame stays at 33 ms/30 fps until 12x gain and only then lengthens. Gotcha found on the
way: IPASoftSimple::configure() does `context_.configuration = {}`, so tuning values read in init()
must be copied into the session configuration in the algorithm's configure(), not in init().
Verified by trace: exposure pinned at 33060 us, gain ramps 6 -> 12x over ~150 frames, frame length
untouched until the gain limit. Ideas left: lower/tunable AE target (MSV), faster convergence,
anti-banding exposure quantisation.

## 12.sl7: shading-aware white balance (from the adversarial code review)
A 5-lens review of the denoise change (workflow, 23 agents) confirmed three defects in the earlier
LSC work and one deployment trap:
- LSC texture name kept across stop()/start(): start() creates a new EGL context each time, so the
  grid silently stopped applying after the first reconfigure (GNOME Camera reopen). stop() now
  deletes the texture (11.sl7).
- The 8-bit grid encoding (gain-1)/scale clamped gains below 1 to 1.0 - the mean-equalised red grid
  was below 1 over the centre. Encoding is now (gain-min)/scale with an lscOffset uniform.
- The LSC gain fade and the Denoise gain lookup read frameContext.sensor.gain, which is 0 at
  prepare() time (processStats() fills it later); Denoise already fell back to activeState.agc.again;
  the LSC fade never engaged and is removed (the denoiser handles corner noise).
- Mean-equalising the per-channel grids to green keeps the frame-average colour but shifts the centre
  (face) by the centre/mean ratio of the relative colour shading. Replaced by making AWB evaluate the
  corrected image: SwIspStats now carries 8x8 zone x 4 luma-band colour sums + counts and the stats
  window position (the GPU path's stats window is now the real centred window, not the top-left
  corner); Awb weights each zone by the LSC gains at the zone centre (grids published in
  activeState.lsc) and each band by (band+0.5)^lumaWeight, excluding clipBins/16 top bands; LSC
  applies the polynomial grids as they are. Result: ceiling top -1.7/+1.7 Cb/Cr, centre +1.5/+0.7,
  30 fps at 9.5x gain in the evening room. The extreme corner keeps a warm residual (-7.5/+3.6) that
  is identical to before: colour shading set choice (CT estimate 3700 K vs ~4200 K light) or
  polynomial fit; next candidate for tuning.
Review findings judged not worth acting on: unsynchronised shared-params copy (pre-existing design),
IPA ABI without version guard (inherent), CPU debayer LSC grid stretched over the crop (CPU path
unused here), intermediate FBO completeness not propagated (logged by eGL already).
Correction to the 12.sl7 numbers above: noise.py/aetrace.py assumed R,G,B byte order; for XRGB8888
(what Snapshot negotiates) memory is B,G,R, so every XRGB measurement before this note had Cb/Cr
roles mixed and the crops showed a purple face. Fixed (format-aware). Re-measured, correct order,
1920x1080 XRGB: 12.sl7 tree top +2.8/-1.5, corner +5.6/-7.4, centre -0.1/+1.0; installed 10.sl7
top +3.2/-2.5, corner +6.0/-8.0, centre -1.2/+6.7. The corner keeps a cyan residual in both (the
generic aiqb shading tables under-correct this unit's corner colour; the per-unit EEPROM data is the
real fix). The centre differs because 10.sl7's equalised-then-clamped grids boosted red by ~15%
there; 12.sl7 applies the tables as designed. LscPolynomial samples are centre-normalised (centre
gain exactly 1, corner 5.1/3.9/3.95/3.83 for r/gr/gb/b at 2300 K), so the clamp only ever bit the
equalised grids.

## Review workflow outcome (62 agents, 5 lenses x 3 refuters per finding)
Confirmed (and status): LSC texture across stop/start -> fixed 11.sl7; LSC gain fade reads unset
frameContext.sensor.gain -> fade removed 12.sl7; Denoise reads the same unset field -> now takes the
gain of the last frame with statistics via Denoise::process() (activeState.denoise.gain), AGC request
as fallback; CPU debayer LSC grid normalised to the crop window instead of the sensor frame -> fixed
in tree (GPU path was already right: lscCoord spans the input texture).
Refuted by the verifiers: the 8-bit LSC encoding clamp (grids are centre-normalised >= 1, so only
the old equalised grids were affected; offset encoding kept anyway), mean-equalisation cast (removed
regardless in favour of shading-aware AWB), unsynchronised shared-params copy and IPA ABI versioning
(pre-existing design), FBO completeness not propagated (eGL logs it), intermediate bound while a
render target (not referenced by the debayer program; unbound anyway now), member destruction order.

## 14.sl7: YUYV output from the GPU software ISP (Zoom and other V4L2 clients)
Zoom (RPM) reads V4L2 directly; the IPU7 nodes are raw Bayer. With the pipewire-v4l2 bridge
(`pw-v4l2 zoom`, launcher override ~/.local/share/applications/Zoom.desktop -> tools/zoom-camera.sh)
Zoom lists the camera, negotiated 640x480 ARGB8888, and showed black: the bridge delivers real
frames (gst v4l2src through pw-v4l2 captured 1920x1080 XR24 with mean byte 182), so Zoom simply does
not render 32-bit RGB. The soft ISP only offered RGB formats. Added formats::YUYV to DebayerEGL:
pack_yuyv.frag is a final pass over the processed RGB intermediate (two source pixels per fragment,
BT.601, full or limited range from the stream's ColorSpace), rendering into the YUYV DMA-BUF imported
as a half-width ARGB8888 texture (so memory Y0 U Y1 V = .b .g .r .a). Chain: debayer -> intermediate
-> [denoise -> intermediate2] -> pack -> output. Verified with cam at 1280x720-YUYV/sYCC: 30 fps,
byte0/2 mean 154 std 16 (Y), byte1 131 / byte3 126 std 4-5 (U/V), decoded crop correct.
PipeWire maps YUYV to YUY2, pw-v4l2 to V4L2_PIX_FMT_YUYV; Firefox/WebRTC also accept YUY2.

## Root cause of the motion trails: IPU7 ISYS capture buffers are not cache coherent
User (Zoom and GNOME Camera): "flickering short horizontal lines left behind when my face moves".
Motion capture via cam (tools/motion.sh + tools/specks.py / frames2png.py) showed, in the direct
libcamera path too, 21-22 output px long runs of saturated garbage = exactly 64 bytes (32 sensor
pixels) of raw data. Raw path test (tools, chunk-level): ~300 live 64 B chunks per frame are
bit-identical to the frame exactly 4 back = the previous use of the same buffer (4 buffers in flight):
the camera DMA's new data is not seen for those cache lines. The staging IPU7 driver
(drivers/staging/media/ipu7/ipu7-isys-queue.c, kernel 7.2.11) maps each vb2 buffer once in
buf_init via ipu7_dma_map_sgtable (which clflushes once, and with DMA_TO_DEVICE for a capture
buffer) and never syncs again per frame: no clflush in buf_prepare or before vb2_buffer_done. The
IPU writes memory without snooping the CPU caches, so any line cached since the last DQBUF (CPU
stats, CPU debayer, or the GPU through the shared LLC) stays stale -> old-frame chunks, visible as
trails wherever the scene changed. Invisible on static scenes, hence missed by every earlier test.
Workaround in libcamera (Debayer::invalidateInputCache): clflushopt over the whole input buffer
before each frame is processed (GPU and CPU debayer), x86 only, disable with
LIBCAMERA_SOFTISP_NOFLUSH=1. Diagnostic: LIBCAMERA_SOFTISP_RAWCHECK=1 renders the input texture
unchanged and counts 64 B chunks that differ between the GPU's and the CPU's view of the frame.
Proper fix: kernel patch adding ipu7_dma_sync_sgtable() to buf_prepare (and buffer done) in the
ISYS queue; worth reporting upstream (linux-media, Intel IPU7 staging driver).
Refinement (same evening): LIBCAMERA_SOFTISP_STALECHECK=1 (Debayer::staleCheck) compares each input
buffer with its own previous content, as seen through the CPU cache, after clflushopt, and 15/30/60 ms
later. Typical static run: most frames 0; bursts such as seq 4: 7834 old chunks in the cached view,
442 in memory right after the flush, 278 still after 15 ms; seq 49: 1097 / 814 / 561. So two effects:
(a) CPU cache lines stale versus the IPU's non-snooped DMA (the bulk; fixed by the clflushopt before
each frame), and (b) a smaller, sporadic set of 64 B chunks the ISYS has not written to memory yet when
PIN_DATA_READY hands the buffer over, landing over tens of ms (IPU-side write buffering with no flush
at frame end). (b) can only be fixed in the IPU7 driver/firmware; a one-frame processing delay would
hide it. Also learned: on this machine the EGL dma-buf import of the raw input fails (DRM_FORMAT_RG88),
so the stock GPU debayer has always used the CPU upload path (glTexSubImage2D of the mapped buffer),
which is why the GPU output shows exactly the CPU cache staleness.

## 16.sl7: green flicker every 4 frames = LSC set / shading-aware AWB limit cycle
With 15.sl7 the user saw a regular green flash. tools/colortrace.py (per-frame ceiling colour + AWB
gains/ct + LSC set from the debug log) showed the ct estimate oscillating 3600 <-> 3680 K around the
3606 K set boundary: hard set switch -> colour changes (4711 set: ceiling Cr +3.9, 3606 set: Cr 0)
-> shading-aware AWB moves the estimate back -> switch again, every statistics period. Fix in lsc.cpp:
follow an IIR-smoothed ct (0.7/0.3) and blend the two neighbouring sets linearly in ct instead of
picking one (resample on >= 25 K change). Result: gains constant 1.28/2.20, ct 3620-3632 K, 0 set
changes, colour jumps 3/150 (startup only). Note this loop existed since 12.sl7 but only bites when
the light sits near a set boundary.

## Kernel-side fix: ipu7/ipu7-isys-coherency.patch (intel-ipu7-isys built out of tree)
After 16.sl7 the user still saw rare thin flashes = the ISYS handing over buffers before all writes
landed. Patch to drivers/staging/media/ipu7 (v7.2.11): (1) ipu7_dma_sync_sgtable (clflush over the
buffer) in buf_prepare and in a new buf_finish, both process context (QBUF/DQBUF), module param
isys_cache_sync; (2) deferred completion: ipu7_isys_queue_buf_ready parks the buffer on a new
aq->pending list; it is completed when the next buffer of the queue is ready (isys_defer_done=2,
default, +1 frame latency) or at the stream's next FRAME_SOF (=1); return_buffers() drains pending
on stop. Built with ipu7/build-isys.sh (fetches the staging dir from kernel.org for the running
kernel, Kbuild with obj-m for the isys module only; depends on the in-tree intel-ipu7 core via
Module.symvers). Activate: sudo ipu7/reload-isys.sh. Verify: LIBCAMERA_SOFTISP_STALECHECK=1 cam ...
should show memory 0 everywhere; latency +33 ms with mode 2.
Verified with the patched module loaded from /lib/modules/.../updates (isys_cache_sync=Y,
isys_defer_done=2): 150 frames at 30.05 fps, 146 checked, 0 old-content chunks in the cached view,
in memory, or after 15 ms; user confirms the motion flicker is gone in Zoom and GNOME Camera.

## Module EEPROM decoded (per-unit shading)
Layout of this unit's 24C64 (tools/eeprom_nvm.py): 13-byte header; 8 coarse 7x11 8-bit shading
planes (0 at centre, 90-134 at corners; 4 channels x 2 lights); misc block with 8 u16 values,
module info, a 55 aa marker, three 18-entry Q7 radial gain profiles (128 -> ~574 = 4.5x), optical
centres (960,545) and residual triplet grids; then at 0xa20 a 16-byte header, "02 11 0d" (version 2,
17x13) and 17x13 u16 planes of relative sensor response, 1023 at the optical centre: gain = 1023 /
value. Plane order R, Gr, Gb, B; two lights expected (planes 4-7 need the 8 KB read).
Against the aiqb: plane 0 matches the absolute R grid within 3 % rms (corner x1.02), the greens are
6-13 % stronger at the corners on this unit than on the golden module. The aiqb "ratio" record (33,
same layout as 28, values ~1.0-1.07) is Intel's per-unit multiplier: applied gain = ratio x (1023 /
NVM response); on this unit that gives ~20 % more corner gain than the generic grids in all channels.
Soft ISP side: LensShadingCorrection now accepts `type: grid` (width/height + per-channel value
lists spanning the full frame, bilinearly resampled to the 17x17 backend grid); validated by
resampling the polynomial sets to 17x13 grids (gen-ov02c10-tuning.py --grid-from-poly): identical
rendering. Generator mode --eeprom=<dump> emits the Intel-formula grids per aiqb set, choosing for
each set the EEPROM light whose colour shading matches the set's golden NVM (absolute / ratio).
Full 8 KB read (eeprom-20261028-164624.txt): both lights present; each light's 4 planes are
followed by a 2-byte checksum. Light 0 corner B/G ~1.08 (incandescent-like), light 1 ~1.00 =
the aiqb's golden pattern (absolute/ratio is the same colour pattern for all six sets, so the ratio
record is one golden flat-field's illuminant table). Camera comparison, corner minus top-of-frame
ceiling colour (Cb/Cr) and corner/top luminance, fluorescent room ~3650 K:
  generic polynomial (aiqb)         +1.9 / -7.3   0.88
  Intel formula ratio x NVM light 1 +1.6 / -7.1   0.90
  Intel formula ratio x NVM light 0 +2.4 / -6.7   0.91
  NVM light 1 alone (no ratio)      +2.7 / -2.0   0.92   <- chosen
The ratio record's illuminant adjustment (made with blackbody-like lamps) is what tints this unit's
corners under fluorescent light; the unit's own flat field under light 1 is the best match here.
tuning/ov02c10.yaml is now generated with --eeprom=<dump> --light=1 --no-ratio (one grid set);
variants/generic-polynomial.yaml keeps the previous tuning, variants/eeprom-intel*.yaml the others.
Open: under incandescent light, light 0 (or the Intel formula) may be the better set; untested.
Installed 17.sl7 + EEPROM grid tuning; user confirms the corners look clean.

## Touchpad (2026-10-28 evening): "intermittent detection problems" in scroll/swipe/hold
capture2.sh (now with a read-and-get-ready countdown per phase) + iptsd-replay + tools/hmstats.py:
no raw-node fallback, iptsd healthy, contact signal strong (dip ~115-125 vs threshold 24), noise
floor fine. Symptom = contact count flickering 2/1/2 (49 times) and 3/2/3 during two-finger scroll
and the two-finger hold: in those frames the two fingers (~3 cells = 14 mm apart) were spanned as
ONE long contact (major axis ~0.3), because the span on the blurred heatmap bridges the valley
between close fingers. 26 Oct capture had 0 such frames (fingers further apart then). Fixes
evaluated by replay: merge-before-padding code change alone 49 -> 49; DeactivationThreshold 30
-> 4; PeakSuppressionRadius 1 / Factor 0.5 -> 44; PeakSuppressionRadius 2 / Factor 0.3 -> 0 with
0 long contacts, 0 false splits on either capture, position shift median 0.07 mm. Config now sets
PeakSuppressionRadius = 2, PeakSuppressionFactor = 0.3 (iptsd commit 3ed74c8 also merges clusters
before padding). Lesson: replay frame index is not time (frames only arrive while touching).
User confirmed: close-finger scroll/hold fixed by PeakSuppressionRadius 2 / Factor 0.3 (installed).
Touchpad: TwoFingerMotionScale 0.45 added (separate from MultiFingerMotionScale 0.6 for 3+ fingers); user confirms scroll speed good.

## 18.sl7: fast AE convergence
User: at home under incandescent light the picture started very dark and the gain rose slowly.
tools/sensor-reset.py sets the sensor to exposure 4 lines / gain 1x (the driver keeps the last
session's values, so a normal restart starts where it left off). Dark-start traces (aetrace):
stock controller (0.04 proportional, 0.15 max step, one update per 4 frames) reached only 2 ms
exposure after 8 s; raising to 0.16 / 0.5 alone reached 22 ms after 8 s, because the MSV error
saturates (~0.7, the lscGain level mapping pushes a black frame into bins 1-2) so the step stays
~10 %. Fix: when |error| > 1 the step is the measured brightness ratio (target = middle of the
level range / mean level)^0.7, clamped to [0.25, 4] per update; the proportional law (now tunable:
Agc proportionalGain 0.16, maxStep 0.5) finishes near the target. Result: 57 us -> 33 ms by frame
20, gain 1 -> 9x by frame 28 (~0.9 s), no overshoot, steady afterwards.
User confirms (18.sl7 installed): camera comes up to brightness quickly under incandescent light.
Incandescent check (home, ct ~2700 K), corner minus top Cb/Cr and corner/top Y: light 1 alone (installed)
-0.3/+0.2 0.93; light 0 alone -0.1/+2.3 0.88; Intel ratio x light 1 -1.7/-1.9; Intel ratio x light 0
-0.1/-2.0; generic polynomial -1.4/-3.6. Light 1 alone stays the best under both lights; no change.

## 2026-10-29: deferral switched off (latency 58 -> 23 ms)
Capture-start to delivery (tools/latency.py, 1280x720): defer 2 58 ms; defer 0 23 ms. Stale-chunk
check with the kernel cache sync and defer 0: 596 frames idle and 1496 frames under 4 memory-
thrashing processes, 0 old-content chunks in memory at dequeue. The "late writes" seen before the
kernel patch do not recur with the kernel-side clflush, so isys_defer_done=0 is the default via
configs/etc/modprobe.d/intel-ipu7-isys.conf; ipu7/isys-param.sh switches it at runtime.
User confirms (2026-10-29): webcam delay much better with isys_defer_done=0 persistent.

## 19.sl7 (2026-10-29): anti-banding (mains flicker) in the soft IPA AGC
Mains lighting flickers at twice the line frequency (8333 us at 60 Hz, 10000 us at 50 Hz); with a
rolling shutter any exposure that is not a whole number of periods shows as horizontal bands drifting
through the picture. For a sinusoidal light component the ripple relative to the modulation depth is
about |E - nearest multiple| / E, so 33060 us (3.967 periods, this sensor's longest exposure at the
nominal frame rate) rings at 0.8 % of the modulation, while 12 ms (1.44 periods) rings at 22 %.
Implementation (agc.cpp, tuning key `Agc: flickerPeriod` in us, 0/absent = off; our ov02c10.yaml
sets 8333):
- quantiseExposure() runs inside store(): of the two neighbouring multiples of the period it takes the
  one that changes the gain the least while staying within the exposure range and [againMin, againMax];
  the product exposure x gain is kept. Below one period at gain 1 (bright light) nothing can be done;
  in the dark, when neither multiple is reachable at <= 15.5x, the light wins over the quantisation.
  2 % tolerance: when the nearest multiple is out of reach and the exposure is already within 2 % of it,
  the other multiple's gain cost is not paid.
- The control law now starts each update from the canonical split of the measured total (longest
  exposure, least gain), the state it converges to anyway. Without that the quantised exposure stayed
  below exposureMax forever, so the "exposure first, then gain to 12x, then frame length" ordering
  never reached the frame-length step and the gain ran to 15.5x in the dark.
- The satisfied (|error| <= 0.2) path now always ends in store(). Before, it returned the measured
  values untouched, so the quantiser only ran when the AE moved: steady frames stayed unquantised and
  the exposure flip-flopped 2320/2340 lines from one update to the next.
- Frame fit: at 30 fps the longest exposure (2320 lines = 33060 us) is 20 lines short of four periods
  (2340 lines). applyFlickerPeriod() raises the nominal vblank from 1236 to 1256 (frame 2348 lines,
  33459 us, 29.89 fps instead of 30.14) when the extension is <= 5 % of the frame, so the dim-office
  operating point is exactly four periods at the lowest gain (9.0x) rather than three periods at 12x
  or unquantised. updateExposure() lifts a vblank below the nominal one (sensor default) on the first
  update.
- Controls: AeFlickerMode (Off / Manual) and AeFlickerPeriod are advertised; Manual without a period
  uses the tuning value. Tested with a small libcamera client (scratchpad flicker-test.cpp): tuning
  60 Hz -> 33345 us (4 x 585 lines, 13 us residual from line rounding) gain 8.9, frame 33459;
  FlickerOff -> 33060 us gain 9.0 frame 33174; Manual 10000 -> 30010 us (3 x 702 lines) gain 9.9;
  back to Manual -> 33345 us. Dark start (sensor-reset.py) settles by frame 27 (~0.9 s), passing
  through 8336 us / 1.75x on the way. Line duration verified exact: cam measures 30.14 fps = 2328
  lines x 14.25 us.
Not measurable here: the band metric sits at the noise floor (0.55-0.6) with and without the change,
because the dim office already puts the exposure within 1 % of a multiple. The bright regime
(1-3 periods) is exercised only during convergence; a daylight/brighter-room check is still worth doing.
Generator: gen-ov02c10-tuning.py writes `flickerPeriod: 8333`. Patch regenerated, Release 19.sl7.
Installed 2026-10-29: system trace (installed library + /usr/share tuning) shows 33345 us / 9.7x / frame 33459 us; WirePlumber holds no stale mapping.

## 20.sl7 (2026-10-29): AE brightness target (exposure compensation) and tighter hysteresis
Stock soft-IPA target is a mean sample value of 2.5 on the linear, pre-gamma histogram, which after
the gamma curve puts a white wall at the clip: full-frame mean 166/255, 4.9 % of pixels at >= 250.
Implementation (agc.cpp): tuning `Agc: exposureValue` (stops, default 0) plus the standard
ExposureValue control (advertised -8..8, added to the tuned value). The AE judges the histogram levels
scaled by 2^-EV (same place as the lens-shading mean-gain mapping), so the MSV law, its band and the
far-from-target ratio step all stay consistent. Snapshots (snap.py, half-size PNGs in the scratchpad)
at EV 0 / -0.3 / -0.5 / -0.7 / -1.0: mean 166 / 158 / 147 / 135 / 128, clipped 4.9 / 1.1 / 0 / 0 / 0 %.
Chosen default -0.5: wall no longer clips, face natural; -1.0 already looks subdued.
Approach-direction spread: with the stock +-0.2 MSV band the AE settled at gain 5.50 from a dark start
but 6.75 from a bright start (23 % brightness difference, both "satisfied"). New tuning `Agc: hysteresis`
(default 0.2); at 0.1 the spread is 6.00 vs 6.69 (11 %) with no late wobble (0.1 of meanY), dark start
settled by frame 47, bright by 23. proportionalGain 0.3 was also tried: overshoot and wobble (2.5) from
the dark side, so it stays at 0.16. The last ~1 s of a dark start is a proportional crawl (gain 4.4 -> 6.0
over 30 frames) because the ratio step only acts at |error| > 1; left alone (ratio target is the
half-range mean, not the MSV target, so letting it closer risks fighting).
Runtime control test (scratchpad ev-test.cpp): tuning -0.5 -> gain 6.2; ExposureValue +1 -> 11.5;
-1 -> 3.2; 0 -> 5.8. Generator writes exposureValue -0.5 and hysteresis 0.1. Release 20.sl7.
Installed 2026-10-29 (20.sl7): system trace confirms the lower target with the installed library.

## 21.sl7 (2026-10-29): temporal denoise in the GPU software ISP
New pass after the spatial denoise: shaders/temporal.frag blends the previous output (kept in two
ping-pong history textures, units 4/5) into the current frame where the picture is static, and
renders into the other history texture; pack_yuyv.frag (YUYV) or the new copy.frag (RGB outputs)
writes the output buffer from there. Chain: debayer -> intermediate -> denoise -> intermediate2 ->
temporal -> history -> pack|copy -> output. Blue swap for XBGR stays in the denoise shader (the copy
pass never swaps). History is invalid on the first frame after start() and whenever the pass is off
(strength 0): that frame passes through. LIBCAMERA_SOFTISP_NOTEMPORAL=1 disables it for A/B.
Motion test: mean absolute RGB difference between frame and history over 3x3 (27 samples), compared
with sigma-scaled thresholds (smoothstep motionLow..motionHigh sigmas): full history weight below,
none above. Trails are bounded by the noise level by construction (an edge blends only if its
contrast is below a few sigma). Weight w gives noise x sqrt((1-w)/(1+w)).
Tuning (Denoise block): `temporal` curve {gain, sigma} = per-pixel temporal noise in 8-bit codes
measured with the new tools/tnoise.py (per-pixel std over 40 frames, binned by luma; static wall:
2.5 @1.3x, 2.8-4.4 @5.75x, ~6 @12x) -> {1: 2.5, 4: 3.5, 16: 6.5}; `temporalStrength` 0.75;
`temporalMotionLow` 1.5; `temporalMotionHigh` 3.5. Measured on the static wall (bin 160-175) at
gain ~6: off 2.82 -> 0.75: 1.07 (theory 0.38x: 1.07), 0.60: 1.53, 0.85: 0.79; thresholds 2.5/5.0
help only in the bins that contain the (moving) person. Chroma std drops the same way (2.60 -> 0.95).
GPU/CPU time per frame 7.58 -> 8.01 ms at 1080p. YUYV, XBGR8888 and XRGB8888 paths verified
(frames delivered, channel order right). Snapshot clean. Ghosting on real motion still to be judged
by the user (waving a hand in front of the wall is the test); 0.85 is the next step up if more
smoothing is wanted, lower motion thresholds if trails show.
User feedback on 21.sl7 (installed): "needs less smoothing, all motion looks a bit weird". The recursive
filter lets a slowly moving smooth surface show only (1 - w) of each change per frame while edges
update at once: at w = 0.75 that lag (4 frames) is visible in luma. 22.sl7: separate luma and chroma
weights in temporal.frag (YUV split, BT.601), tuning temporalStrength 0.5 (luma) and new
temporalChromaStrength 0.75 (chroma lag is hardly perceived, and colour blotches are what the pass
removes best), temporalMotionHigh 3.0. tnoise, static wall bin 160-175 at gain ~6: off sigmaY 2.90 /
Cb 2.72 -> luma 0.5 / chroma 0.75: 1.69 / 1.04 (0.58x and 0.38x, as theory); luma 0.4: 1.89; chroma
0.5: 1.59. Next steps if still weird: luma 0.3-0.4, or temporalStrength 0 with chroma only.
User confirms (2026-10-29, 22.sl7 installed): motion looks better with luma 0.5 / chroma 0.75.

## Upstreaming (2026-10-29): kernel patches prepared
upstream/media = linux-media `next` (sparse clone, head d7e7bca7 2026-10-09), branch sl7-upstream with two
commits: "media: staging/ipu7: flush capture buffers around each DMA" (minimal form of the coherency
fix: ipu7_dma_sync_sgtable in buf_prepare and a new buf_finish; no module params, no deferral; Fixes:
a516d36bdc3d) and "media: i2c: ov02c10: support a 12 MHz external clock" (rebased: next has CCI_REG24
chip id, v4l2_subdev_client_info pad-op arg, devm_v4l2_sensor_clk_get; context only). Kernel rules
(Documentation/process/coding-assistants.rst): assistant adds `Assisted-by: LLM`, must not add
Signed-off-by or send; so author is a placeholder until the user runs upstream/kernel/sign.sh with
their name (adds DCO sign-off, writes upstream/kernel/out/*.patch). checkpatch --strict: clean apart
from the expected missing Signed-off-by. ipu7 patch compile-tested against 7.2.11 headers with W=1 (the
file is identical in next). ov02c10 patch applies on next but cannot be compiled here (no next headers).
Maintainers: ipu7 -> Sakari Ailus + linux-media (+ linux-staging/Greg KH); ov02c10 -> Hans de Goede,
Bryan O'Donoghue (R), linux-media. Instructions: upstream/kernel/README.md.
iptsd upstreaming: all 8 local commits conflict with linux-surface/iptsd master (fork rewrote touch.hpp,
config.hpp, config-loader.hpp), so the PR goes to alex-lentz/iptsd (fork last pushed 2026-07-17, owner
merges PRs). upstream/iptsd/{README.md,PR.md,prepare.sh} (re-authors the "local <local@localhost>" commits
and creates branch sl7-touchpad; user forks, pushes, opens the PR). No gh CLI installed.
libcamera upstreaming: master = v0.7.2-202 (2026-10-29): soft IPA renamed src/ipa/softisp, LSC landed via
libipa (lsc_polynomial / lsc_table with ct sets), AWB/CCM on libipa algorithms, libipa agc_msv helper, no
vblank in the simple pipeline's DelayedControls, no zoned stats, no denoise/YUV passes in debayer_egl, no
flicker/EV in the soft AGC. Branch upstream/libcamera sl7-upstream: commits "ipa: libipa:
camera_sensor_helper: Add OV02C10 support" and "libcamera: camera_sensor_properties: Add OV02C10 sensor
properties" (delays 2/2/2/2). Build of master with them running; checkstyle via utils/checkstyle.py.
Order for the rest: simple pipeline VBLANK delayed control + IPA frame-length extension; AE law
(proportional + ratio step, tunables, hysteresis, ExposureValue); anti-banding; zoned stats + shading-aware
AWB; LSC grid on libipa lsc_table; denoise passes; YUYV pack. Tuning file: needs the user's decision
(aiqb/EEPROM-derived data).

## 2026-10-29 afternoon: first end-to-end run of install.sh on the laptop broke keyboard, camera and the new kernel
Symptoms after `sudo ./install.sh all` (running 7.2.11) and a reboot: a second kernel 7.2.13 appeared in the
boot menu on which nothing worked (no camera, no audio, patched modules "Unknown symbol"), and on both kernels
the internal keyboard, battery and power button were gone (`surface_serial_hub serial0-0: error -EINVAL:
failed to setup IRQ`, first seen in the 11:16 boot and in every boot since) while on 7.2.11 the camera also
died (`intel-ipu7: Direct firmware load for intel/ipu/ipu7_fw.bin failed with error -2` at 1.3 s).
Three independent causes, none in the patched code:

1. **Half-installed kernel.** `install.sh deps` installed `dkms`, which Requires
   `(kernel-devel-matched if kernel-core)`. dnf satisfied that with the newest available version (7.2.13) and
   pulled kernel-core + kernel-modules-core 7.2.13 along, but not kernel-modules / kernel-modules-extra / the
   `kernel` meta package (dnf history 35: 5 packages). Without kernel-modules there is no videodev, no v4l2
   core, no soundwire/sof, no Bluetooth; depmod produced empty dependency lists for ov02c10,
   intel-ipu7-isys and snd-soc-sdw-utils in that tree (`modules.dep`: `extra/ov02c10.ko.xz:` with nothing),
   hence "Unknown symbol ... (err -2)". The 118-package GNOME Software update at 10:34 only updated
   kernel-tools. Fix: `dnf install kernel-7.2.13 kernel-modules-7.2.13 kernel-modules-extra-7.2.13`;
   `install.sh deps` now asks for `kernel-devel-matched-$(uname -r)` explicitly and completes any kernel-core
   that lacks kernel-modules (complete_fedora_kernels); `status` reports such kernels.
2. **SAM in the initramfs before its GPIO controller.** Fedora's dkms runs `dracut --regenerate-all --force`
   after every transaction (/etc/dkms/framework.conf post_transaction). dracut's 70kernel-modules-extra
   module includes every module in the depmod search directories other than the kernel's own (updates/,
   and extra/ since our depmod.d search line), plus dependencies, and 11systemd-modules-load includes
   /etc/modules-load.d. So the regenerated initramfs carried surface_aggregator_registry + surface_hid and
   loads them via systemd-modules-load at 0.90 s, before udev's coldplug (1.07 s) has probed the Lunar Lake
   pin controller (pinctrl_intel_platform, INTC105D devices; gpio-keys appear at 1.31 s). In
   drivers/platform/surface/aggregator/controller.c ssam_irq_setup() does
   `gpiod_get(dev, "ssam_wakeup-int")`, and on *any* error (including -EPROBE_DEFER) falls back to
   `fwnode_irq_get(fwnode, 0)`, which for an ACPI node without an Interrupt resource returns -EINVAL. The
   probe fails for good: no SAM bus, so no keyboard, battery, AC, power button. Before, the modules-load
   file was not in the initramfs (stock images predate it), SAM loaded via udev after pinctrl, and it worked.
   Fix: `configs/etc/modprobe.d/surface-sam.conf`: `softdep surface_aggregator pre: pinctrl_intel_platform`
   (honoured by modprobe, systemd-modules-load and dracut-install; the pinctrl probe is synchronous).
   Upstream-worthy kernel fix: return early when gpiod_get() yields -EPROBE_DEFER instead of falling back.
3. **Camera driver in the initramfs.** Same dracut rule: intel-ipu7-isys (ours, in extra/) pulled intel-ipu7,
   ipu-bridge and the v4l2 stack into the initramfs; the IPU7 PCI driver probed there at 1.26 s, found no
   firmware (not in the initramfs), failed with -ENOENT and is never re-probed; ov02c10 then waits forever
   for its fwnode graph endpoint. Fix: `configs/etc/dracut.conf.d/surface-laptop-7-intel.conf` omits
   intel_ipu7_isys, intel_ipu7, ipu_bridge, ov02c10 and snd_soc_sdw_utils (surface_aggregator_registry stays,
   for LUKS keyboards). Verified by building a test initramfs as a normal user with `dracut --debug`: the
   70kernel-modules-extra instmods call listed all four extra/ modules.
Also: the old dev-tree installer had copied 7.2.11-built modules into the 7.2.13 tree (version magic
errors) at 11:12; it now refuses mismatched vermagic. install.sh installs the config files before DKMS
builds (so the dkms-triggered dracut run sees them), rebuilds the initramfs itself when dkms does not,
and `configs` rebuilds it too; uninstall.sh rebuilds after removing the files. Lesson: on Fedora any
out-of-tree module ends up in the initramfs after a DKMS build, with all consequences of early loading.
Still open from this day: the MOK key is enrolled (`mokutil --list-enrolled`) but the modules still log
"module verification failed" with Secure Boot off; check `sudo keyctl list %:.machine` before enabling it.

## 2026-10-29 evening: Secure Boot pre-flight
State: SecureBoot disabled, firmware in Setup Mode (PK/KEK/db cleared earlier), MOK list holds the Fedora CA and
the DKMS key (`mokutil --list-enrolled`), MokListTrustedRT present (MOK trusted for the machine keyring), no
pending MOK requests. All four modules for 7.2.11 and 7.2.13 carry a sha512 signature by "DKMS module signing
key". The persistent `module verification failed` log line with Secure Boot off is explained by
security/integrity/platform_certs/load_uefi.c in 7.2: `if (!arch_get_secureboot()) return 0;` before the
MokListXRT/MokListRT loading, so MOK keys are never loaded while Secure Boot is off (confirmed: no
"integrity: Loading X.509 certificate: UEFI:MokListRT" line this boot). Under Secure Boot the DKMS certificate
(CA:TRUE but no keyUsage extension; dkms 3.4.4 only adds extendedKeyUsage=codeSigning) fails Fedora's
CONFIG_INTEGRITY_CA_MACHINE_KEYRING(_MAX) restriction (restrict_link_by_ca needs keyCertSign) and falls back to
the .platform keyring (add_to_machine_keyring); Fedora's patch-7.2-redhat.patch makes mod_verify_sig() retry
with VERIFY_USE_PLATFORM_KEYRING, so the modules will verify. Fedora shim-x64 16.1-7 is dual-signed
(Microsoft Corporation UEFI CA 2011 and Microsoft UEFI CA 2023; read from the PE certificate table of the
RPM's shimx64.efi), boot entry Boot0005 = \EFI\fedora\shimx64.efi, swap is zram without resume= (lockdown's
hibernation block is irrelevant).
Plan: Surface UEFI > Security > Secure Boot > Change configuration > "Microsoft & 3rd party CA" (also
installs the default keys, leaving Setup Mode), then verify with `sudo ./install.sh status` (new line:
secure boot state + which kernel keyring holds the DKMS key) and `journalctl -kb | grep -iE 'Loaded X.509|verification|lockdown'`.
Result (2026-10-29): Secure Boot enabled via "Microsoft & 3rd party CA"; firmware left Setup Mode (PK/KEK/db/dbx
present, db carries the Microsoft 2011 and 2023 CAs), kernel lockdown = integrity, the MOK list was loaded
("integrity: Loaded X.509 cert 'DKMS module signing key: 45a13fe9...'"), all four patched modules load with no
verification failure, SAM up with 6 devices, camera and audio working. Only lockdown message: hibernation
restricted (zram swap only, not used). User confirmed everything keeps working.

## 2026-10-29 night: fresh-machine review of install.sh (Secure Boot on)
Gaps found by walking a fresh Fedora 44 + Secure Boot install through `install.sh all`: (1) nothing enrolled
the DKMS key, so on a Secure Boot machine every patched module would be refused after the reboot, and because
depmod points at extra/ the stock copies would not load either (camera, audio worse than stock); now
ensure_mok_key() before the builds (dkms generate_mok) and ensure_mok_enrolled() after them (mokutil
--test-key / --list-new; with Secure Boot on and a terminal: mokutil --import with a one-time password, final
message explains the MOK manager steps; off: prints how to prepare). dkms itself only modprobes quietly after
install, so an unenrolled key causes no error at install time. (2) deps lacked git (iptsd clone), libcamera +
pipewire-plugin-libcamera (cmd_libcamera refuses without libcamera installed), guidelines-support-library-devel
(iptsd otherwise downloads GSL as a meson wrap), mokutil/keyutils/openssl. (3) cmd_kernel aborted when the
running kernel had no headers although another installed kernel had them (typical right after `install.sh
deps` pulled a newer kernel); now builds for every kernel with headers and warns to reboot into one of them;
module-resolution check is per kernel with modinfo -k; the no-dkms path warns that unsigned modules are refused
under Secure Boot. dkms ships /usr/lib/kernel/install.d/40-dkms.install, so new kernels are built at package
installation (network present); the boot-time dkms.service is only the fallback. README gained a "Before you
start" list (external keyboard needed until the first reboot, network, slow libcamera build, MOK manager
steps). Not verified on an actual fresh machine; the dkms/MOK/mokutil pieces were checked individually here.

## 2026-10-29 evening: first run on a second, fresh Surface Laptop 7 (model 2108, Secure Boot on)
Outcome: everything installed except the kernel modules. tools/report.sh (new) made the cause obvious:
`fetch-sources.sh: line 75: I: unbound variable` in the DKMS pre_build. `I=drivers/staging/media/ipu7` was
defined inside the "fetch from kernel.org" branch but used after it for the Kbuild layout, so every run that
took the "using cached sources" branch died under `set -u`. The first run fetched and cached the sources,
then failed later for an unrelated reason (the machine was rebooted/updated in between), and all retries hit
the cache. Never seen here because this machine's cache was created after the first successful builds.
Fixed by defining I at the top; verified both paths: the cached path for 7.2.13 and a full kernel/build.sh
from the cache (four modules, vermagic 7.2.13). Everything downstream of the missing modules matched the
report: stock registry (no SAM devices, "dropping unexpected command message"), stock ov02c10 ("external
clock 12000000 is not supported"), stock sdw-utils (sof_sdw probe failed with a duplicate SmartMic
kobject), DKMS status "added" only. What did work on the fresh machine: deps (127 + 210 packages), MOK key
generation + mokutil --import + MOK manager enrolment (key in the .platform keyring under Secure Boot),
configs, iptsd (/usr/local/sbin/iptsd running), libcamera 0.7.2-2.sl7 RPMs, initramfs rebuild with the
softdep and the omit list (lsinitrd shows pinctrl-intel-platform + SAM, no camera modules). install.sh now
tracks a failed build for the running kernel and ends "all" with NOT DONE instead of "All done".
Result: with the fetch-sources.sh fix, `sudo ./install.sh kernel` on the second machine built and installed the
modules; after the reboot everything works there too (user-confirmed 2026-10-29). First successful end-to-end
install on a fresh Fedora 44 + Secure Boot machine: deps -> configs -> kernel (DKMS, MOK enrolment) -> iptsd ->
libcamera, two reboots (MOK manager, then normal).

## 2026-10-29 night: second fresh install lost Wi-Fi: dkms.service ordering cycle
Cause: Fedora's dkms.service is `Before=network-pre.target graphical.target`; the drop-in added earlier today
(`After=network-online.target`, so the boot-time autoinstall can fetch sources) closes a cycle
dkms -> network-pre -> NetworkManager -> network.target -> NetworkManager-wait-online -> network-online -> dkms.
systemd breaks it by deleting one job, and which one varies per boot: here the journal shows
network-online.target, network-pre.target, dkms.service and, in the 12:50 boot, NetworkManager.service
("Job NetworkManager.service/start deleted to break ordering cycle"). On the second machine that was the
resolution after the fresh install, hence no Wi-Fi. Fix: the drop-in now resets `Before=` (so dkms no longer
orders itself before network-pre.target and does not hold up graphical.target behind NetworkManager-wait-
online's timeout) and keeps After/Wants=network-online.target. Immediate recovery on an affected boot:
`systemctl start NetworkManager`. tools/report.sh gained a network section (NM state, cycle messages, rfkill,
iwlwifi log). Lesson: check `journalctl -b | grep 'ordering cycle'` after adding any unit ordering.
Follow-up (third clean install, 17:07 boot): Wi-Fi lost again and the report showed the cycle unchanged:
systemd.unit(5) states that dependencies (After=, Before=, ...) cannot be reset to an empty list in a drop-in,
so `Before=` did nothing. Replaced the drop-in with our own unit, configs/etc/systemd/system/
surface-laptop-7-intel-dkms.service (After/Wants network-online.target, ConditionPathExists on the dkms
tree, `dkms autoinstall --kernelver %v`, no ordering against graphical.target); install.sh removes the old
drop-in wherever it exists (enable_dkms_fallback, called from kernel and configs) and enables the unit;
Fedora's dkms.service is left untouched (it may fail early without network; the new unit retries).
Second finding from the same run: mokutil's "input password:" prompts never appeared because the user ran
`install.sh all | tee`; mokutil writes prompts to stdout, which is fully buffered on a pipe, while reading
the password from the terminal. ensure_mok_enrolled now prints the instructions to /dev/tty and runs mokutil
with stdin/stdout/stderr on /dev/tty (falls back to a message when no tty). report.sh shows NM/dkms/fallback
unit states, any leftover drop-in, and dkms.service ordering. Camera, speakers, SAM (battery, charger, fan,
platform profile), iptsd all fine on that machine.
Result: `install.sh configs` from the new tarball on both machines; user confirms Wi-Fi back and no ordering
cycle in the journal (2026-10-29 evening). Three clean installs on the second machine in total; the install
path is now considered validated including the Secure Boot / MOK flow.

## 2026-11-04: Fedora 44 -> 45 upgrade (kernel 7.2.15-300.fc45): touchpad back in the firmware's mouse mode
Report after the release upgrade: touchpad "no multi-touch, feels very twitchy", everything else seems to work.
What survived (same upstream kernel 7.2.15 as the last fc44 build, so nothing changed on the kernel side):
DKMS rebuilt the four modules for 7.2.15-300.fc45 during the upgrade transaction, all four load from
extra/ signed with the enrolled MOK; SAM up (6 devices: battery, charger, fan, platform profile, keyboard,
sensor hub); camera (IPU7 firmware authenticated, ov02c10 bound, "Built-in Front Camera" PipeWire node,
tuning file in place); speakers (sof-soundwire card with Speaker and Headphones sinks); Bluetooth; GPE 0xAB
masked; serial-hub wakeup enabled. libcamera stayed at 0.7.2-2.sl7.fc44 through the version lock; Fedora 45
ships 0.7.2-3 (same soname 0.7) and pipewire-plugin-libcamera 1.6.11-1.fc45 links libcamera.so.0.7, so the
camera stack is consistent and needs nothing.
Touchpad: no iptsd@ unit this boot. /dev/hidraw2 (quickspi-hid 045E:0C9F) exists and 50-iptsd.rules is in
place, but its PROGRAM, /usr/local/bin/iptsd-check-device, exits 127: "error while loading shared libraries:
libfmt.so.11: cannot open shared object file". The upgrade replaced fmt 11.2.0 -> 12.1.0 (libfmt.so.11 ->
.12) and spdlog 1.15.3 -> 1.17.0 (libspdlog.so.1.15 -> .1.17); the binaries built on Nov 1 linked both
dynamically. udev treats a failing PROGRAM as a non-match and logs nothing, so SYSTEMD_WANTS was never set
and the journal has no trace of the failure (the last iptsd@ start, 09:33:31, is in the fc44-kernel
offline-update boot that ran the upgrade transaction; it was stopped at 09:37:15 by the udisks2 scriptlet's
`udevadm trigger`, see the udev paragraph below; no boot on the fc45 kernel has one). The firmware
stayed in its native HID mode, served only by hid-multitouch's "quickspi-hid 045E:0C9F Mouse"/"Touchpad"
nodes: relative motion, no gestures, no palm rejection, none of the iptsd tuning, hence twitchy.
Fix: iptsd/build.sh now passes --force-fallback-for=fmt,spdlog,inih. iptsd's own meson build carries wraps
for the three and builds fallbacks with default_library=static, so the installed binaries depend only on
the toolchain's runtime, glibc, libstdc++ and libgcc_s (wrap versions fmt 12.0.0, spdlog 1.15.3, inih r62; the
wrap sources are cached in
iptsd/src/subprojects/packagecache, so later rebuilds need no network). First attempt failed at the LTO link:
with the library code now recompiled under the project's flags, GCC 16.2.1 reports a -Wstringop-overflow
false positive in fmt 12's write_fixed (fmt/format.h:1197, "writing 2 bytes into a region of size 0 ... at
offset [-13, -3]") and iptsd's werror=true turns it into an error; build.sh sets -Dwerror=false (LTO kept).
meson install would also have put libfmt.a, libspdlog.a, libinih.a, libINIReader.a, their pkg-config files and
the spdlog/inih headers into /usr/local (where /usr/local/include shadows the system headers for every other
local build), so install.sh iptsd installs with --skip-subprojects. install.sh iptsd rebuilds a tree that is
missing, still linked dynamically, whose libraries are gone, or that meson would refuse because another
meson major.minor configured it (Fedora rebases meson at every release; the configuring version is read from
meson-info/meson-info.json and compared with `meson --version`; a first attempt used `meson introspect` as the
probe, which only reads that JSON and never checks the version, caught by the review), retries the install
after a rebuild if it still fails, installs the resume unit too,
checks that both installed binaries start, restarts a running instance, triggers the hidraw add event, and
reports whether an iptsd@ unit is running and the IPTSD Virtual Touchpad exists; `status` says CANNOT
START / NOT RUNNING with the reason; tools/report.sh prints the ldd state and the touchpad input nodes.
The resume unit's ExecStart is now a single `systemctl restart 'iptsd@*.service'`, with the `-` prefix so a
failed restart does not fail the unit (systemd, 259 on Fedora 44
already and 262 now, logged "Ignoring unknown escape sequences" for the `\$1` in the sh -c line every time
the unit was loaded: boot, daemon-reload, suspend; the unit worked regardless; systemctl's glob matches
loaded units and exits 0 when none match, verified with the user manager).
Result: build.sh succeeds (24 -Wstringop-overflow warnings, all in fmt), ldd of every binary in iptsd/src/build/src
lists only libstdc++.so.6, libm.so.6, libgcc_s.so.1 and libc.so.6; iptsd and iptsd-check-device start; iptsd
1.13 MB (was 0.78 MB dynamically linked). Installed with `sudo ./install.sh iptsd` at 13:14 (after the review
below, so with patch 0009): udev's database for hidraw2 now carries CURRENT_TAGS=:seat:systemd: and
SYSTEMD_WANTS=iptsd@dev-hidraw2.service, the unit started at once ("Running in Touchpad mode", IPTSD Virtual
Touchpad 045E:0C9F as input32), `status` reports it running with the virtual touchpad present, and /usr/local
holds no subproject headers or libraries. No reboot was needed. A suspend/resume a minute earlier (13:13) had
shown the old resume unit one last time: with no iptsd@ instance loaded its `[ -n "$units" ] && ...` exited 1
and systemd logged the oneshot as failed; the new ExecStart exits 0 in that case.
Review (54 agents: 4 lenses, 3 refuters per finding, 2 independent audits of the machine) found a second,
independent way to lose the touchpad: iptsd's 50-iptsd.rules matches ACTION=="add" only. udev rewrites a
device's database entry from the rules that match each event, so after a "change" event on the hidraw node
the entry has neither the systemd tag nor SYSTEMD_WANTS; systemd (CURRENT_TAGS check since v247) then treats
dev-hidraw2.device as gone, BindsTo= stops iptsd@dev-hidraw2.service, StopWhenUnneeded lets it be
garbage-collected, and nothing starts it again until the next "add" (boot, or the sleep hook after resume).
A bare `udevadm trigger` is a "change" for every device, and the udisks2, nvme-cli and qatlib-service
scriptlets run one at every update of those packages: the journal of the upgrade boot shows exactly that
(09:37:15 `Upgrading udisks2` -> boltd "device changed" -> `Stopping iptsd@dev-hidraw2.service`, no start
afterwards). Reproduced read-only for the ACTION match: `udevadm test --action=change /sys/class/hidraw/hidraw2`
yields CURRENT_TAGS=:seat: and no SYSTEMD_WANTS, `--action=add` yields both (udevadm test skips PROGRAM=
execution and treats it as a match with an empty $result, so it shows `iptsd@.service` and proves nothing about
iptsd-check-device; the real database is `udevadm info`). Fixed in iptsd patch 0009: the rule
matches `ACTION!="remove"`, so the tag and the Wants= are re-applied on change and systemd leaves the
active unit alone. Running iptsd-check-device on change events while iptsd holds the node is harmless: it only
constructs the Runner (open, HIDIOCGRAWINFO/HIDIOCGRDESC, a get-feature of the metadata report) and never
calls run(), the only place that sends the mode-setting feature report (src/core/linux/runner.hpp). The same
patch makes iptsd's system-sleep hook exit 0 in the "pre" phase (its only command
was `[ "$1" = post ] && udevadm trigger ...`, so systemd-sleep logged a failure at every suspend) and passes
the configure_file() results to install_data() by reference (meson warned this becomes an error in Meson 2.0,
which would stop build.sh once the distribution ships Meson 2.0). Manual recovery for an iptsd stopped this way:
`sudo udevadm trigger --action=add --subsystem-match=hidraw`; never a bare `udevadm trigger`.
Also from the review: tools/tpcheck.sh matched the first "quickspi-hid" input node, which is one of the
three UNKNOWN nodes that never report, so its raw-node counter always read 0; it now samples the Mouse
and Touchpad nodes. The post-install start check in install.sh re-ran the failing binary in a pipeline,
which under set -e/pipefail would have aborted the script on the diagnostic path (fixed with || true).
A second round (42 agents) over patch 0009, install.sh and the docs found no defect in the rule, the hook, the
resume unit or the install order; it corrected the dead `meson introspect` probe, the `udevadm test` hint in
install.sh's warning (udevadm test never runs PROGRAM=, so it passes in exactly the broken state; the hint and
the README now point at running iptsd-check-device by hand and at `udevadm info`), and nine wording errors here
and in the README.
Noted, not acted on: two `power_supply BAT1: driver failed to report present/status: -110` SAM timeouts at
106 s and 115 s into the current (fourth) fc45 boot, during GNOME session start-up (first ever; battery reads
fine since); the RTC is kept in local time (timedatectl warns), which makes the kernel's early-boot journal
timestamps appear 5 h early; tap-to-click not working is a GNOME setting (off on this unit), not an iptsd
symptom, so the README's hint to enable it stands.
Lesson: anything built locally against the distribution's C++ libraries breaks silently at a release
upgrade, and a udev PROGRAM failure is invisible. Link such helpers statically (or against nothing but the
toolchain), make `status` check that they start, and run `status` after every release upgrade. A udev rule
that tags a device for systemd must match change events as well as add, or the first bare `udevadm trigger`
takes the bound service down.

## 2026-11-04 evening: second laptop, same upgrade: `install.sh all` never got past deps
The second machine (model 2108) went 44 -> 45 the same afternoon and came back with the touchpad in the
firmware's mouse mode as above. The difference: the user had run `sudo ./install.sh all` from a fresh clone
at 48ab800 at 16:39, still on the fc44 kernel, before the upgrade, and again at 17:19 on fc45, and believed
the static iptsd was in place. It was not: the binaries in /usr/local were still the Oct 29 ones (dynamic,
libfmt.so.11 and libspdlog.so.1.15 "not found"), 50-iptsd.rules still matched ACTION=="add", and no iptsd@
unit existed. Both `all` runs had lasted about 17 s. /var/log/dnf5.log has the reason for each: after the
`dnf install` of the dependency list, cmd_deps ran `dnf builddep -y --enablerepo=fedora-source,updates-source
libcamera`, which ended with "Failed to parse some inputs" at 16:39:51 and 17:19:56, the second the sudo
session closed. Under set -e that took configs, kernel, iptsd and libcamera with it, and nothing said so:
the terminal output ends with dnf's "No package matched libcamera".
Cause: the version lock cmd_libcamera adds (libcamera, libcamera-ipa, libcamera-tools at 0.7.2-2.sl7.fc44,
/etc/dnf/versionlock.toml, Oct 29 17:00) hides every other libcamera package from dnf, the source package
included: `dnf repoquery --srpm libcamera` returns nothing, with `--setopt=disable_excludes='*'` it returns
libcamera-0.7.2-3.fc45.src, and that lock is the only exclude on the machine (no exclude= in dnf.conf or any
repo file). `dnf download --source libcamera`, which libcamera/fedora-rpm.sh uses, is not affected (it prints
the same source URL with and without the bypass), so only the builddep needed a change. install.log from
Oct 29 17:04 on this machine ends with the same error, so `all` has failed this way on every re-run since
the first install, on every machine that completed one; the first install works because the lock does not
exist yet when deps runs. The upgrade-survival work in the previous entry assumed `all` was re-runnable.
Recovery was `sudo ./install.sh iptsd` at 17:28:58: the static build took 25 s, udevadm trigger started
iptsd@dev-hidraw2.service at 17:29:24 ("Running in Touchpad mode", IPTSD Virtual Touchpad 045E:0C9F as
input32), no reboot. Everything else had survived on its own, as on the first machine: DKMS built the four
modules for 7.2.15-300.fc45 at 17:17:02 inside the upgrade transaction, all ten files under configs/ are
byte-identical to what is installed, the sl7 libcamera RPMs are in ~/rpmbuild so cmd_libcamera would not
rebuild. The offline-upgrade boot (17:10-17:17) also showed the udisks2 case from above a second time:
iptsd@dev-hidraw2 started 17:10:09, "Stopping" at 17:13:55 with no restart. The "Ignoring unknown escape
sequences" lines at 17:18 and 17:19 were the old resume unit; the new one arrived with the iptsd step.
Fix (97009ae): the builddep passes --setopt=disable_excludes='*' and a failure is a WARNING ("needed only
to rebuild libcamera"); the build dependencies must never stop the kernel, configs and iptsd steps.
Verified without root: the new command resolves to "Nothing to do", exit 0, where the old one failed.
Lesson: under set -e every step of "all" is a gate for the steps after it, so a step may only be fatal when
the later steps cannot do without it. Package-manager excludes apply to source packages too, and a dnf5
"Failed to parse some inputs" on a name that plainly exists means a lock or exclude is hiding it.

## 2026-11-05: touchpad scrolling far too fast in Ptyxis only
Report: touchpad right everywhere, but in Ptyxis "scrolls much too fast". Not the touchpad: libinput/iptsd deltas are
global. Ptyxis 50.1 (VTE 0.84.1, GTK 4.24.1) sets VTE's scroll-unit-is-pixels and disables fallback scrolling, so the
shell scrollback is scrolled by a GtkScrolledWindow in pixels: delta x MAGIC_SCROLL_FACTOR 2.5, the same as every GTK4
app. The fast path is programs that capture the mouse: Widget::event_scroll (GTK4) passes the GtkEventControllerScroll
deltas straight to Terminal::widget_mouse_scroll, and GTK4 reports touchpad deltas in GDK_SCROLL_UNIT_SURFACE, logical
pixels, so one pixel of finger travel = one accumulated unit = one button 4/5 press (mouse tracking) or
ceil(rows/10) fake Up/Down keys (alternate screen with mode 1007). VTE issue 2720 (open since 2024-01, same in master);
Ptyxis issue 340 was closed for lack of information. On this machine the program in question is Claude Code's
fullscreen TUI ("tui": "fullscreen" in ~/.claude/settings.json): it draws on the alternate screen, enables mouse
reporting (the binary carries ?1000h/?1006h/?1049h/?1007h) and scrolls its own view.
First attempt (Claude Code side, Ptyxis only): ~/.bashrc.d/claude-ptyxis-scroll exports CLAUDE_CODE_SCROLL_SPEED
(0.15, then 0.1) only when PTYXIS_VERSION is set, plus wheelScrollAccelerationEnabled=false. Verified the running
claude process had the variable (/proc/PID/environ). Still too fast, and reading the wheel handler in the binary
explains why: for terminals it classifies as "native" (not xterm.js, not Windows Terminal, not JetBrains; Ptyxis is
one) every path returns Math.max(1, Math.floor(mult)), i.e. at least one line per wheel event, and the default base
there is already 1 (acceleration up to 6x). Fractional speeds only accumulate on the "decay curve" path for
xterm.js-style terminals. So in Ptyxis the floor is one line per VTE wheel event, roughly one line per pixel, 35-40
lines per centimetre, whatever the setting. Disabling the mouse (CLAUDE_CODE_DISABLE_MOUSE) would route the same
pixel stream through VTE's alternate-scroll mode as arrow keys. The only lever left is the number of events per
centimetre, which only VTE controls.
Fix: a nine-line patch posted on vte#2720 (samar, 2026-10-29) divides SURFACE-unit deltas by the cell width/height
in Widget::event_scroll, so one wheel unit is one text line of travel (what the GTK3 build effectively got from GTK's
old divide-by-10). It applies unchanged to Fedora 45's vte291 0.84.1 (spec: inline %autorelease, pre-generated
changelog, %autosetup -p1, no existing patches). New repo component, Fedora only and optional: vte/fedora-rpm.sh
(download the SRPM, add Patch0, Release 1.sl7, rpmbuild -ba --nocheck, like libcamera/fedora-rpm.sh),
install.sh vte (installs the twelve missing build dependencies with dnf builddep, builds as the user, installs
vte291/vte291-gtk4/vte-profile, version-locks them, reminds that terminals must be restarted), status and report
lines, uninstall hooks. iptsd-check-device is unaffected (it is a hidraw consumer, not a terminal).
Result: `sudo ./install.sh vte` installed the eleven build dependencies, built vte291 0.84.1-1.sl7.fc45 (about
three minutes; eleven RPMs including debuginfo) and then failed at the install step: the glob
`vte291-gtk4-*.sl7*` also matched vte291-gtk4-devel-debuginfo, the release string came out as
`devel-debuginfo-0.84.1-1.sl7.fc45` and dnf was handed two debuginfo packages ("nothing provides
vte291-debuginfo"). Fixed with `vte291-gtk4-[0-9]*` (the version follows); the second run installed vte291,
vte291-gtk4 and vte-profile 1.sl7 at 21:02 and version-locked them; Ptyxis restarted at 21:03 maps the new
libvte-2.91-gtk4.so.0. Scrolling in Claude Code was then too slow: one wheel event per text line of travel
and Claude Code's default of one line per event (the 0.1 drop-in floors to the same) gives 1:1, while GTK
scrolled windows move 2.5 lines per line of travel. The Ptyxis-only drop-in now exports
CLAUDE_CODE_SCROLL_SPEED=3 (acceleration still off); with sane event counts the knob finally does what it says.
Lesson: fix the event source, not the consumer; and never match RPM files with `name-*`, the sub-packages share
the prefix.

## 2026-11-10: second laptop did not come back from a lid-close suspend (hard reset)
Report: closed the lid, the laptop never recovered, hard reset. Journal of that boot (Nov 9 10:04 to
Nov 10 10:04, 7.2.15-300.fc45): `Lid closed` 10:04:20.614, `PM: suspend entry (s2idle)` 10:04:21.927,
`Filesystems sync: 0.018 seconds` 10:04:21.942, end. Next boot 13:18:04. That says nothing about where it
died: journald is frozen right after the sync, so everything the kernel prints during a cycle (freezing,
device suspend, resume) is written only after a successful resume, as the twenty good cycles of the same
boot show. No crash record is possible either: no pstore backend is registered
(/sys/module/pstore/parameters/backend is "(null)") and this firmware has no BERT table (the upstream
reporter's 2107 unit has one and found PMC crashlog records in it).
History on this machine: 50 `PM: suspend entry` in the journal since Oct 29 (boots of Nov 2, Nov 2-4, Nov 6
and Nov 9-10; kernels 7.2.14-200.fc44 and 7.2.15-300.fc45), 48 `suspend exit`, no aborted suspend. Of 17
finished boots, 15 end with "Journal stopped" and two end at a suspend entry: Nov 4 07:29:17 and today.
Nov 4 was not a hang, although I first counted it as one: UPower's history (GetHistory on the battery's
D-Bus object, readable without root, about a week deep; /var/lib/upower is root-only) has 25% at 23:19 on
Nov 3 and 6% at 07:28:53 on Nov 4, when the machine woke with the lid closed and re-suspended 24 s later,
and the next boot at 15:18 starts at 10%, charging. 19% in 7.9 h is 1.5 W asleep (63.6 Wh full), so 6% lasts
two and a half hours: the battery ran flat, which leaves the same journal as a hang. Today the battery was at
57% at 09:58:31 and charging (59% at 09:59:46), and at 85%, charging, at 13:18:10. So today's is the only
hang up to this point, 1 in 49.
Outcome: a second suspend hung the same afternoon (14:25:36, kernel 7.3.3, battery full). Both hangs
involved the same external device, which is being retired; the other 48 suspends all resumed, and the
matter was not pursued further. That second suspend was the hook's first run under systemd-sleep (see
Changes): its `pre` line was written and synced, so the SELinux transition described below holds in
practice, and `status` reported 1 suspend, 1 never resumed.
The model's known intermittent s2idle hang is linux-surface #2263. Its reporter (2107, the same
BIOS 18.106.143 and microcode 0x128) counted 12 hangs in 23 suspends on 6.19.8-surface-3 and 0 in 12 on
7.2.13-1-surface, and on Oct 31 withdrew the SAM UART interrupt storm as the cause (a patched 8250_dw did
not stop the hangs); the README still named that storm. 48 clean cycles here on Fedora's 7.2.14 and 7.2.15
agree with 7.2 being free or nearly free of it. His warning about counting applies: a hang before the
kernel's first PM printk leaves `entry == exit`, so count with a marker that is synced before the suspend.
Also found, not solved. Self-wakes: with the lid closed from Nov 9 14:56 to Nov 10 09:58 the machine woke 16
times between 02:45 and 09:58, every 25 to 53 min (none in the 7.6 h before that), and logind suspended
it again 21 to 26 s later each time; Nov 3 had at least 11 between 19:16 and 23:33 and then none until 07:28.
Not battery messages, which was my first guess because BAT1 is a wakeup source (25 events in the first nine
minutes of this boot, charging) and 90-surface-sam-wakeup.rules arms the SAM UART for wake: the charge went
98% -> 74% between 19:08 and 02:45 without one wake. Every cycle spends 2.85 to 3.06 s in device suspend,
and every resume re-enumerates the RTS5261 card reader behind the wake-enabled hotplug port 00:1c.4
(`retraining failed`, `Card not present`, `Card present`, `PM: parent 0000:00:1c.4 should not be sleeping`);
a candidate, unverified. Drain: 24% in 7.6 h (2.0 W) and 16% in 7.1 h (1.4 W) asleep, against well under
1 W for a machine that reaches S0ix; suspend_stats are per boot, so the residency of those nights is gone.
Changes. configs/usr/lib/systemd/system-sleep/sl7-suspend-log.sh: `pre` appends a line to
/var/log/sl7-suspend.log (kernel, battery, number of Thunderbolt devices, interface:driver list)
and syncs it; `post` appends the time away, last_hw_sleep (S0ix), the
battery, /sys/power/pm_wakeup_irq with its name from /proc/interrupts, and the wakeup sources and ACPI GPEs
whose counters moved since `pre`; the log is cut to its last 4000 lines above 1 MB. It records and changes
nothing. Tested as a user with SL7_SUSPEND_LOG/SL7_SUSPEND_RUN pointing at a scratch directory: 62 ms for
`pre`, 55 ms for `post`, a `post` without a `pre` prints `fired=?`, state files removed. Not yet run by
systemd-sleep on a real suspend. Whether it may write the log there was the question: the upstream hook
writes /var/log on Ubuntu, and on Fedora systemd_sleep_t may neither create nor open var_log_t files (only
append to an inherited descriptor). Queried in the binary policy with python3-setools (TERuleQuery, no root
needed): `type_transition systemd_sleep_t bin_t:process unconfined_service_t`, so a hook labelled bin_t,
which install(1) gives it in that directory, runs unconfined; that is also why the modprobe in
btintel-pcie.sh works. install.sh: the hook is made executable; `status` prints the number of suspends, the
number that never resumed (a `pre` followed by a `pre` or by nothing) and the last resume, checked against a
synthetic log with both shapes. tools/report.sh: the log's tail and the journal's unclean boot endings.
README: "Not fixed" rewritten (the hang with the upstream numbers and without the UART claim; sleep that is
neither deep nor quiet), a Troubleshooting entry (empty battery first, how to read the log).
Open: one night with the hook names what wakes the machine.
Lesson: an unresumed suspend in the journal is not yet a hang; read the battery history first. Count hangs
with a synced marker, not with printk pairs. Before copying a hook from another distribution, ask the
policy what a confined process may do.

## 2026-11-10 afternoon: kernel 7.3.3 on the second laptop, and a cleared version lock
The kernel packages on this machine had been locked by hand on Nov 5. To move to 7.3: `sudo dnf versionlock
clear` (13:48), `sudo dnf upgrade` (250 packages), reboot, `sudo ./install.sh all` (13:52), reboot. Asked to
check that nothing was left behind.
`versionlock clear` removes every lock, so the same upgrade that brought kernel 7.3.3-300.fc45 (and removed
7.2.14, bluez 5.87 -> 5.88) also replaced libcamera 0.7.2-2.sl7.fc44 with the distribution's 0.7.2-5.fc45.
`all` put that right: its libcamera step found the sl7 RPMs in ~/rpmbuild, `dnf install` downgraded to them
(transaction 21, action D, 6 packages) and re-added the three locks at 13:55:34. vte kept its build only
because 0.84.1-1.sl7.fc45 sorts above the distribution's 0.84.1-1.fc45, and its three locks stayed gone: vte
is optional and not a step of `all`. Nothing said so; `status` printed the sl7 package as before. Found by
reading `dnf versionlock list`; the locks were re-added by hand. The next vte update would have replaced the
build, and between the upgrade and `all` status would have shown libcamera-0.7.2-5.fc45 without comment.
The kernel side went by itself. DKMS built for 7.3.3 inside the upgrade transaction (sources for v7.3.3
cached at 13:49), so the first 7.3.3 boot at 13:51, before `all`, already loaded the out-of-tree registry
module from its initramfs and had inherited acpi_mask_gpe=0xAB. `all` rebuilt for the three installed
kernels at 13:53: four times "patched", "all patches applied", exit 0, only the pahole and BTF notes, so
port-patches.py's edits still match the 7.3.3 sources. All four modules load from extra/, signed with the
DKMS key. The other steps: deps (builddep libcamera vte291 through the lock bypass, nothing to install), the
eleven config files identical to the repo, initramfs regenerated for all three kernels at 13:55, iptsd's
static binaries of Nov 4 kept, no "Command returned error" in dnf5.log, no failed unit.
On 7.3.3: SAM with six devices, battery and AC, keyboard, iptsd@dev-hidraw2 with the virtual touchpad,
sof-soundwire with the Speaker and Headphones sinks, Wi-Fi, Bluetooth, GPE 0xAB masked with a count of 0, no
interrupt storm. Camera: `cam -l` lists it and 75 frames run at a steady 29.80 fps (the anti-banding frame
fit; the unpatched driver gives 18.8). Kernel warnings against the 7.2.15 boot of the same morning: nothing
new but USB enumeration retries on external hubs, of the kind 7.2.15 logged too. `csi2-0 error: Short
packet discarded due to errors` comes once per stream start (GNOME Camera at 13:56:31, my capture at
14:01:46) and is in four 7.2.x boots as well; libcamera's "Failed to retrieve the sensor crop rectangle" is
in every boot. selinux-policy was not updated and bin_t hooks still transition to unconfined_service_t;
sl7-suspend-log.sh is installed with that label and works on 7.3.3 when run by hand. No suspend on 7.3.3
yet. Not checked (root only): the initramfs contents and the boot entries of the older kernels.
Residue: /lib/modules/7.2.13-200.fc44.x86_64 and 7.2.14-200.fc44.x86_64 still exist with four stock modules
each (156K). When DKMS removes its build for a kernel it puts the "original modules" back, after the kernel
package has already removed the rest of the tree. Harmless; nothing cleans it up. The source caches for
v7.2.13 and v7.2.14 (776K each) stay too.
Change: `status` now prints `NOT VERSION-LOCKED: <names>` with the `dnf versionlock add` command under
libcamera and vte when an installed sl7 build has no lock (`dnf versionlock list`, 0.05 s, no root; one
query per run; dnf 4's NEVRA-pattern list is recognised too), a "version lock unknown" note when the
versionlock command is missing, and marks an rpm libcamera that is not the sl7 build as `DISTRIBUTION
BUILD` (the vte line already did): once an update has replaced an unlocked build there is no sl7 package
left for the lock check to speak about. Tested by running the function from install.sh under set -euo
pipefail with stubbed rpm and dnf: all locked, vte locks gone, one of three missing, no locks, versionlock
unavailable, dnf 4 output, distribution build, no rpm; and on the machine, where everything is locked again
and status is unchanged. README: a Troubleshooting entry for the two messages.
Lesson: `dnf versionlock clear` is not "unlock the kernel"; `dnf versionlock delete <names>` is. A lock
that only an optional step restores needs something that says when it is missing.

## 2026-11-12: second laptop (15") loses a third of its battery asleep: the microSD reader, not the wake rule
Report: "lost an excessive amount of power with the lid closed again". UPower: 69% at 22:36 on Nov 11, 31% at
14:46 on Nov 12, 38% of 63.6 Wh in 16.2 h, 1.5 W. sl7-suspend-log.sh had 58 cycles by then, 40 of them in that
night: `s0ix=0s` in every one, and every wake `irq=14` (the pin controller) with a BAT1 event. Cross-checks
without root: /sys/devices/system/cpu/cpuidle/low_power_idle_system_residency_us was 0 after about 25 h
asleep and low_power_idle_cpu_residency_us (package C10) 114 s. The 40 wake cycles of that night kept the
machine awake 17 minutes in total, a tenth of the loss at most; the rest is 1.4 W of sleeping without deep idle.
The wakes: /proc/interrupts names the line, `intel-gpio 40 ssam_wakeup`, the SAM's wake signal, which
90-surface-sam-wakeup.rules arms. They come every 20 to 50 minutes, about once per percent of charge, and the
battery's wakeup source counts an event in every cycle, but it does so after RTC wakes too (the EC sends the
battery state at every resume), so "battery state messages" is the likely trigger, not a proven one. On
Nov 10 I had ruled battery messages out because one 7.6 h stretch had no wake; that was wrong.
What it was not, each checked: the cores (intel_idle with the ACPI states; C3_ACPI holds 97967 s of s2idle
time per CPU, all of the sleep); graphics (gt0 and gt1 report gt-c6); PCIe ASPM (L1.2 enabled for the NVMe
and the reader); the firmware's LPI constraints (with pm_debug_messages on, no "Constraint not met" line;
the LPS0 _DSM sequence runs); Bluetooth and the sensor hub (driverless in D0 during sleep, the first because
btintel-pcie.sh unloads the driver, but neither is a requirement in pmc_core's table); the two touch host
controllers (THC0 has no driver because nothing is attached to it and intel_quicki2c's probe fails, THC1 is
the touchpad; both show as "not D3" in s0ix_blocker, and parking THC0 in D3hot through vfio-pci clears its
row, but the measured sleep power did not move: 0.10 against 0.11 W).
pmc_core, for the next time: package_cstate_show before and after a sleep is the first thing to read; here
the package sat in C2 for 70 of 72 s, so S0ix was never even attempted, and substate_requirements and the
latched status say nothing useful in that case. The s0ix_blocker counters only run while the package is in
C10, at about 32.8 kHz (27302 in 0.8 s of C10 awake, 0 in a sleep without C10, 2.44 million in 74 s): a
cumulative reading mostly describes the awake moments. Under Secure Boot lockdown the read-only debugfs
files remain readable by root; lpm_latch_mode and ltr_ignore are not.
The wrong turn. A probe with four RTC-timed sleeps, each adding a change, gave: as-is 0% C10, then with
both wake attributes of the SAM rule disabled 86% C10 and 41.6 s of S0ix in 48.6 s, and 91% in the two after
it. I told the user the wake rule was the cause and suggested switching it off. They wanted to keep waking the
laptop with the keyboard, and reported that their 13.8" laptop, with the same repository installed, does not
drain; its counter read 296667 s of S0ix with both attributes enabled. So the rule could not be it. The
probe had changed something else between its first sleep and the others without my noticing: the first
started after minutes awake, the others 5 to 8 s after a resume. The device-suspend times in my own output
said so (3.0 s, then 0.46, 0.74, 1.0 s) and I had read past them.
The cause: the microSD reader of the 15" (Realtek RTS5261, 0000:a2:00.0 behind the hotplug-capable root port
00:1c.4). With runtime power management on it powers down about 10 s after it is detected and drops its
link. When the port goes down with it, the reader stays listed in D3cold; at system suspend the kernel
resumes port and reader to suspend them, and the link does not come back: `removing 2.5GT/s downstream link
speed restriction`, `retraining failed`, `Data Link Layer Link Active not set in 100 msec`, `pciehp: Slot(4):
Card not present`, all before `PM: suspend devices took 2.9 seconds` (rtsx_pci's pci_pm_suspend alone takes
2.2 s under pm_print_times). The package then stays in C2 for the whole sleep. All 58 suspends of the Nov 11
boot took that path. When the port is still awake as the link drops, pciehp removes the reader from the bus
instead, and a suspend in that state is clean. At every resume the port reports the card not present and
then present, and the reader is enumerated anew.
The test that varied only the reader, wake rule enabled throughout, on battery, 60 s sleeps:
as-is after the reader had powered down: 2.97 s device suspend, 91% C2, 0 s S0ix, 0.55 W (RAPL psys);
reader kept active (power/control=on): 0.91 s, 92% C10, 58.8 of 63.8 s S0ix, 0.10 W;
rtsx_pci unloaded: 0.91 s, 92% C10, 31.2 of 33.9 s (ended early by a SAM wake), 0.11 W;
reader removed from the bus: 0.89 s, 96% C10, 58.6 of 61.4 s, 0.07 W.
The psys figures are RAPL over a minute including the seconds awake at both ends; the battery's own figure
for a night is still to come.
Fix: configs/etc/udev/rules.d/90-surface-sl7-card-reader.rules sets power/control=on for 10ec:5261 on `add`
and on `bind`. Both, because the reader is a new device after every resume and rtsx_pci's probe allows
runtime power management after the add event. `udevadm verify` passes; `install.sh configs` makes the same
setting at once for a reader that is on the bus. Keeping the reader active was chosen over unloading the
driver (same result, and the slot keeps working) and over removing the device (best figure, but it returns
at the next resume). Cost not measured: the reader stays in D0 while the machine is awake. Not yet seen: the
rule applying by itself across a night of resumes; the probe made the setting by hand for one sleep.
The wake rule stays as it is. README: a row in the table, a Troubleshooting entry (`s0ix=0s` in every post
line, how to recognise the reader), "Sleep is neither deep nor quiet" reduced to the wakes. The probes were
scratch scripts and are not in the repository.
Lesson: consecutive test cycles differ in more than the setting changed between them; whatever decays with
the time since the last resume is a hidden variable, so hold the interval fixed or vary one thing with the
rest pinned. When a second machine with the same configuration behaves differently, the shared configuration
is not the cause; ask for that comparison before proposing to change it. And read all of your own output: the
3 s against 0.5 s was on the page.

## 2026-11-13: the first night after the reader fix; the hook's s0ix figure wrapped
`sudo ./install.sh configs` at 21:34 on Nov 12, lid closed at 21:36 on battery. UPower: 67% then, 63% at 07:56,
4% of 63.7 Wh in 10.3 h, 0.25 W against 1.5 W the night before. Two unattended wakes (04:27, 07:25) against
40. Every device suspend took 0.75 to 0.96 s and no retraining message appeared.
The hook's own figure disagreed: `s0ix=3162s` of 24657 and `s0ix=2073s` of 10672 for the two long sleeps,
13% and 19%, though 1776 of 1779 for the short one after them. The figure was wrong, not the sleep.
/sys/power/suspend_stats/last_hw_sleep comes from intel_pmc_core, which hands the residency over as 32 bits
of microseconds, so it wraps every 4295 s (71.6 minutes): 3162 + 5 x 4295 = 24637 and 2073 + 2 x 4295 =
10663, 99.9% of each sleep. The firmware's LPIT counter (low_power_idle_system_residency_us, 64 bits)
agrees: 618 minutes gained over 618 minutes asleep. The `s0ix=0s` readings before the fix stand; the LPIT
counter was 0 then as well. sl7-suspend-log.sh now stores the LPIT counter at `pre` and reports the
difference at `post`, and uses last_hw_sleep only where that counter is missing. Tested with the paths
redirected: no sleep gives 0 s, the night's first sleep replayed gives 24637 s where the old code gave
3162 s, a `post` without a `pre` and a machine without the counter fall back to the kernel's figure.
The rule did not produce this night. The reader had left the bus at 21:22:43, after the probe's cleanup: it
dropped its link ten seconds after being detected while its port was awake, and pciehp removed it. No resume
since then has detected it again, and `echo 1 > /sys/bus/pci/rescan` does not bring it back either (the port
stays in D3cold and the kernel logs nothing). So the night measures sleep without the reader's bad state,
which is what the rule is meant to guarantee, but the rule itself has still not run on a reader. A boot
detects the reader; that is the test.
Not looked into: the package C10 residency MSR gained 62 minutes over the same 618.
Lesson: a duration the kernel passes on as u32 microseconds is good for 71 minutes. Check a derived figure
against an independent counter over a long interval as well as a short one; the one-minute probe sleeps
could not have shown this.
Confirmed the same morning, after a reboot at 08:05 with the fixed hook installed. One minute after boot the
reader was on the bus in D0, runtime active, power/control=on, and the port had logged no link event; without
the rule it was gone within ten seconds of being detected. Then two sleeps with the lid closed, on battery:
08:06:53 to 09:26:47, 0.72 s in device suspend, `s0ix=4789s` of 4794; 09:27:15 to 10:47:17, 0.46 s, 4794 s
of 4802. Both are longer than the 71.6 minutes at which the old reading wrapped. The reader was detected
anew at the 09:26 resume (`Card not present`, `Card present`, `Link Up`, rtsx_pci probe) and was still
active 28 s later when the machine suspended again, so the rule applies to the new device as well; a minute
after the 10:47 resume it was again in D0 with power/control=on. The retraining messages now come only after
`PM: suspend devices took`, on the way out of sleep. One unattended wake in the 2 h 40 min, through the SAM
wake signal. Battery 61% before and after. Still not measured: a whole night with the reader on the bus, and
what the reader costs in D0 while the machine is awake.

## 2026-11-13 afternoon: the reader kept on costs 1 W awake; a sleep hook replaces the udev rule
Asked what keeping the reader active costs while the machine is awake. I had guessed tens of milliwatts and
written "cost not measured" in the log. Measured on battery, lid open, screen on at the same brightness,
idle inhibitor held, nobody touching the machine; four phases of 45 s settling and 120 s of the battery's
power reading (BAT1 power_now, a slow average, 60 samples each), with RAPL and the package C-state counters
across the same window:
reader on, first:      2.866 W battery, 1.655 W psys, package C2 36%, no C10;
reader down, first:    1.791 W, 0.543 W psys, package C10 36%;
reader on, second:     2.832 W, 1.643 W psys, package C2 40%, no C10;
reader down, second:   1.828 W, 0.584 W psys, package C10 30%.
The repeats agree to 0.04 W; the difference is 1.04 W, 57% on top of an idle machine. The reader does not
draw a watt itself: with it in D0 (ASPM L1, L1.1 and L1.2 all reported enabled) the package never enters
C10 while awake either, the same block as in sleep. So 90-surface-sl7-card-reader.rules, committed the day
before, bought a deep sleep with 1 W of every idle hour awake. "Down" in these phases was the listed-D3cold
state, the one that breaks a suspend.
Switching the reader back on from that state takes 1.2 s and goes the way a resume does: `broken device,
retraining non-functional downstream link at 2.5GT/s`, `retraining failed` a second later, `Card not
present`, `Card present`, `Link Up`, the reader enumerated anew, rtsx_pci probed.
The user chose to keep the slot working over removing the reader from the bus on detection (one line, best
sleep figure, slot dead; no card has been used in this machine since Oct 29). So: the udev rule is removed,
and a sleep hook, configs/usr/lib/systemd/system-sleep/sl7-card-reader.sh, does at `pre` what the rule did
all day: writes `on` to the reader's power/control (which resumes it), waits for the device that the kernel
detects again to be bound and active (0.5 s, then up to 5 s in 0.2 s steps, looking the device up afresh
each time), writes `on` to that one too so that it cannot power down before the system is asleep, and at
`post` writes `auto`. A reader that is not on the bus, or already active, costs the hook nothing. install.sh
configs removes an installed copy of the rule (and the initramfs it rebuilds no longer carries one, which
matters: udev in the initramfs would pin the reader on at every boot) and sets a reader on the bus back to
`auto`. README and report.sh follow.
Tested against a fake device tree (the hook's device directory can be redirected): active reader pinned in
30 ms, `post` back to auto, a powered-down reader that becomes active 1.3 s later handled in 1.4 s, one that
never comes back given up on after 6 s with exit 0, no reader and other arguments are no-ops. Not yet run by
systemd-sleep: the real sequence, the hook's 1.2 s and what the sleep after it looks like, are still to be
seen.
Lesson: a fix that holds a device in one power state has to be measured in the other state before it is
called done, and "probably milliwatts" is a guess until the meter says so; the user's "let's find out" was
the right instinct and mine was not.
The hook's first evening, 2026-11-13, installed at 16:40 with `install.sh configs` (which also removed the
rule and its copy in the initramfs). Seven suspends by 19:32, all clean: 0.45 to 0.55 s in device suspend,
the retraining failure and the new detection always before `PM: suspend entry`, 2.60 of 2.62 h asleep in
S0ix (99.2%). After each resume the reader was back in D3cold with power/control=auto within half a minute,
so the watt it cost awake is gone.
The price is time before the machine sleeps. The hook's write makes the kernel try to resume the reader,
wait about 1.1 s for its link, give up and remove it (`retraining failed`, `Card not present`). In five
suspends `Card present` followed 0.02 s later and the suspend started 4.3 s after logind's request; in two
(16:42:30 and 19:00:12) it followed 6.68 and 6.72 s later and the suspend started after 10.7 and 9.6 s.
Before the hook a lid close reached `suspend entry` in about 1.3 s. The kernel's messages of slow and fast
suspends are identical up to the removal, and how long the reader had been down does not tell them apart
(2 min and 13 s for the slow ones, 52 s to 4.5 min for the fast ones). My reading, not traced: pciehp looks
for presence and link right after handling the removal; usually the reader's link is up by then, having
needed just over the second the kernel allows, and sometimes it comes up seven seconds later, which is the
reader's own link start-up. Not pursued, by the user's decision: tracing the hotplug and runtime PM events,
and a report upstream about the link not retraining when this reader resumes from D3cold, which is the
defect that makes the hook necessary at all.
One change from it: the hook's wait had been 0.5 s plus 25 polls, each of which searched the whole bus for
the reader, about 7 s in practice, and it had caught both slow detections with half a second to spare. It
now polls the reader's own path (the new device has the same address) for up to 12 s. Tested against a fake
device tree in which the reader disappears just after the hook has found it: back after 0.02 s, the hook
returns in 0.5 s; back after 6.7 s, in 7.0 s; never back, it gives up after 12.7 s with exit 0. My first run
of that test removed the fake reader before the hook started and so tested nothing; the hook exited at
once, correctly, having found no reader.

## 2026-12-04: touchpad still "twitchy" at touch-down and lift-off; what the pipeline does there
Report after a month of use: the pointer jitters at initial contact and at lift-off, precise start and stop points
are hard; Apple's trackpads as the reference. Nothing changed yet; this entry is the analysis and the recorder.
What Apple does, as far as it is visible: the private MultitouchSupport framework reports each contact with a
state of eight stages (not touching, starting, hovering, making, touching, breaking, lingering, leaving; names from
the OpenMultitouchSupport wrapper) plus ellipse and total signal. A fingertip's centroid moves as the pad flattens
on landing and rolls off on lifting; a stack that knows "making" and "breaking" from "touching" can keep those
phases away from the pointer. Their filtering is unpublished.
Three mechanisms in ours, found by reading the patched iptsd (fffa8fc):
1. contacts/stability/stabilizer.hpp, stabilize_position: a per-frame move below [Contacts] PositionThresholdMin
(fork default 0.04 cm, divided by the pad's diagonal and applied to the normalised vector, so about 0.33 mm
horizontally and 0.22 mm vertically on a 12 x 8 cm pad) is discarded, `current.mean = last.mean`, and the held
position is what the next frame is compared with, so the output stays put until the finger has travelled the
threshold and then jumps the whole way. A harness around the real class (constant speed, 120 frames/s): 3 mm/s
gives a 0.35 mm step every 118 ms, 10 mm/s a 0.33 mm step every 34 ms, 30 mm/s a 0.5 mm step every second frame;
vertically 0.225 mm steps. Everything below about 40 mm/s is a staircase. The Oct 28 note that "the gaussian
fit on 8-bit heatmaps steps in ~0.3 mm increments on alternate frames at slow speeds" described this filter, not
the fit; PositionSmoothing 0.5 was added to soften it.
2. Patch 0004 keeps a contact that has disappeared moving at its last velocity for LiftGraceMs (50 ms), so that a
flick keeps its momentum. The velocity is a 0.5/0.5 low-pass of frame differences, and on a deliberate stop the
last frames are the lift-off roll: the pointer is carried on after the finger has left.
3. A new contact is emitted from the first frame in which the blob crosses ActivationThreshold, and that sample
seeds the smoothing ("so touch-down position is exact"): the landing drift goes straight through. libinput needs
four samples before it emits motion (TOUCHPAD_MIN_SAMPLES), 33 ms, which hides only the start of it.
libinput has a size-based make/break of its own: with AttrTouchSizeRange a touch stays "hovering" until its major
axis passes the upper bound (motion history reset: "avoid jumps when landing a finger") and ends below the lower
one, with the last point restored ("ignore motion when ... touch size fell below the threshold"). Whether iptsd's
fitted size moves enough during landing to drive that is a question for the data.
Plan: replace the deadband and the fixed smoothing by a speed-adaptive low-pass (1-euro filter); gate position
change while a contact's signal is rising or falling fast (in iptsd, by amplitude; or libinput's size range);
extrapolate at lift only for real flicks and multi-finger scrolls. Each to be evaluated by replay first.
Recorder: tools/capture-feel.py (root). tools/capture2.sh would not do: iptsd-dump runs Runner::run, which sets
the device to single-touch mode when it stops, and the daemon sets multitouch only once at its start, so after a
dump the touchpad is in the firmware's mode until iptsd restarts (read from the code, not tested); and the dump
has no timestamps, replay assumes 120 frames/s. The new script opens the hidraw node next to the running iptsd,
sends nothing but the get-feature for the metadata report (id 0x06, 119 bytes; iptsd-check-device does the same
at every udev event), and writes every report with the monotonic time: a .bin in iptsd-dump's layout
(hidraw_devinfo, u32 descriptor size, descriptor, then u64 size + bytes for the metadata feature and for each
read), an .idx with ordinal, time, size, report id, the report header's own 16-bit timestamp and the offset, the
events of the touchpad's six input nodes with the kernel's monotonic stamps, phase markers, and a .meta.json
with the configuration. Thirteen prompted phases, 157 s of gestures: land-hold-lift normal and light, hold still,
slow horizontal, vertical and circular drags, real targeting, normal use, press-to-click, scroll flicks, slow
scrolls, taps. The report ids come from the descriptor by iptsd's own rules (touch data: 0x07 0x08 0x0a 0x0b 0x0c
0x0d 0x12 0x1a 0x1c, 63 to 7487 bytes), read from sysfs without root.
Tested without root: the ioctl numbers against the kernel headers; the descriptor walk against the real
descriptor; and end to end with a SEQPACKET socket standing in for hidraw and a pipe for evdev, synthetic IPTS
reports (a metadata frame, then HeatmapDimensions + HeatmapData frames with a drifting gaussian blob): the real
iptsd-replay read the .bin, printed the planted metadata, produced one frame per recorded report (240 of 240) and
a contact in exactly the 200 frames that had the blob, moving in the right direction; .idx offsets and sizes
match the .bin to the last byte. Heatmap polarity for the record: touch lowers the value (255 is no signal).
Not testable without root: the three ioctls and the non-blocking reads on the real nodes.

## 2026-12-04 night: the recording, what it showed, and the motion conditioning (iptsd patches 0010-0012)
tools/capture-feel.py ran first time on the real nodes ("Looks complete", firmware nodes silent): 13330 reports,
13328 heatmap frames (id 0x0a, 999 bytes; two reports of id 0x0c exactly 120.0 s apart carry no frame), 37532
events on the virtual touchpad. The pad is 12.00 x 8.00 cm, the heatmap 18 x 26 cells (4.6 mm pitch), neutral
about 180 of 255, a finger takes it down to about 63. The reports' own timestamp counts 80 units of 100 us per
frame: 8.0 ms, 125 frames/s, not the 120 that the replay tool and the config comments assumed. After a lift the
device sends 15 more empty frames (120 ms), which is what lets the daemon time its lift grace at all.
Raw fit (replay with the stabilizer's lower thresholds at 0), finger deliberately still, 13 touches:
- at rest the centre is steady: 0.02 mm (std) in firm holds, 0.04 to 0.06 in a light 6 s hold, 0.3 mm peak to peak;
- landing: the first frame is 0.20 mm (median, 0.68 at p90) from where the finger settles, 0.10 after 80 ms, 0.06
  after 160 ms; the signal summed over the blob starts at 0.71 of its settled value and reaches 0.94 after 120 ms;
- lift: the last frame sits 0.26 mm off (median; 0.92 and 1.58 mm in the two worst of eight) with the signal at
  0.49; the frame before, 0.07 mm (1.17 at worst) with the signal at 0.92;
- the fitted size stays within 0.97 to 1.03 of its settled value throughout, so libinput's AttrTouchSizeRange,
  which I had put forward, has nothing to work with. Amplitude and summed signal do move.
What iptsd emitted: in 4 of the 8 still lifts the position moved after the finger had gone, 0.72 to 2.36 mm in 7
or 8 updates over the 64 to 72 ms until the lift event, from raw last-frame jumps of 0.29 to 0.67 mm: patch 0004
extrapolating the lift-off wobble. In the real pointing phase 10 of 16 lifts did it, 0.49 to 1.30 mm. Landing: 0.2
to 0.9 mm of emitted creep in the first 300 ms in 11 of 13 touches.
Other measurements that shaped the design: speed in the 50 ms before the last two frames is 0 to 16 mm/s for
pointing, slow drags, slow scroll stops and taps (one pointer flick at 92) and 193 to 483 mm/s for scroll flicks;
slow scroll stops were carried on by 0.1 to 0.4 mm as well. Slow drags as this user makes them run at 7 to 22
mm/s; at that speed the deadband plus smoothing emits an update nearly every frame, but of uneven size (0.025 to
0.24 mm, p10 to p90). 31 contact frames (0.23%) were marked unstable, every one because the fitted orientation of
a nearly round blob (aspect 1.12) turned by more than 15 degrees, 23 of them in scroll flicks at about 350 mm/s:
the daemon skips such a frame.
Design, each part scored by simulation before any C++ (pointer motion through a model of libinput 1.32's touchpad
path: elliptical hysteresis with the fuzz as margin, per-update deltas, the low-speed deceleration of
touchpad_accel_profile_linear, 11.68 px per mm times min(0.9, 0.1 v + 0.3); "current" is the recorded evdev
stream through the same model):
- gate on the change of the summed signal over 40 ms: separates the last two frames (0.40 median) and landing
  (0.12) from slow drags (0.018, p99 0.084) but not a click press (0.032, p90 0.062), and holds back only half the
  landing creep; as a drop against the maximum of the previous ten frames it catches 98% of last frames and 82% of
  the ones before at 0.5% of mid-contact frames (threshold 0.15);
- a lock on the landing position (120 ms or 0.6 mm) removed the landing creep but took 4% of all travel, 0.6 mm
  from every touch that lands moving; discarding only motion slower than 8 mm/s for 150 ms keeps 99%;
- 1 euro filter: 2 Hz + 0.6 Hz per mm/s, derivative cutoff 5 Hz. With 1 Hz and the paper's 1 Hz derivative
  cutoff the lag at speed was 13 ms and only 47% of the first 100 ms of travel arrived (current: 60%);
- libinput's hysteresis margin: 0 lets 3 px/s of creep through at rest, 0.12 mm 0.25 px/s, 0.25 mm 0.1 px/s.
Result of the chosen set on the recording, current -> new (C++ output): lift after pointing 4.2 / 10.5 / 18.7 px
(median / p90 / max) -> 0.0 / 1.0 / 1.3; still lift at worst 27.0 -> 4.5 px; landing at worst 4.7 -> 1.9 px;
creep while holding 0.34 -> 0.24 px/s; unevenness of slow drags (rms deviation of per-frame travel from its
9-frame mean, relative) 0.56 -> 0.15; lag above 30 mm/s 17 -> 5 ms (median, from the simulation); share of the
first 100 ms of travel delivered 0.60 -> 0.78; net travel 0.999 -> 0.995. Scroll flicks coast 4.9 to 12.1 mm
(recorded today: 4.3 to 14.7), slow scroll stops not at all.
Implementation: 0010 adds Contact::strength (sum of the heatmap above neutral over the fitted cluster's bounds;
correlation with the Python figure 0.989). 0011 adds core::ContactFilter (src/core/generic/contact-filter.hpp)
and the [Touchpad] keys FilterMinCutoff, FilterBeta, FilterDerivativeCutoff, SettleMs, SettleSpeed, BreakDrop,
BreakSpeed, CoastMinSpeed; touch.hpp runs it per contact in millimetres before the motion scaling, and a held
contact continues with the filter's velocity from eight to three frames before the end, times the motion scale,
zero below CoastMinSpeed. Everything defaults to off and to the old code path. 0012 makes iptsd-replay use 8 ms
frames and print z, fx/fy and, per frame, the contacts the daemon would lift with their coast velocity. Checked
against the Python reference on the recording: positions agree to 0.0002 mm (the print resolution), coast
velocities to 0.002 mm/s at 20 lifts. Config: PositionThresholdMin = 0, OrientationThresholdMax = 180 (no more
skipped frames), PositionSmoothing dropped, HysteresisMm 0.25 -> 0.12, the eight new keys. install.sh iptsd now
also rebuilds when a patch or build.sh is newer than the built binary: after a pull, the old binary with the new
configuration (no deadband, no smoothing, old coasting) would be worse than either.
Not addressed: pressing to click moves the centre by 0.46 mm (median, 0.85 max) while the signal rises by 17%,
and releasing moves it back; the signal change is too close to that of an ordinary slow drag to gate on, and
libinput pins the finger only from the button event on. The slow roll of the centre in the 50 to 80 ms before
some lifts, while the signal is still full, is only damped by the filter. The libinput stage is a model; the
numbers are for comparing variants on one recording of one user, not predictions of pixels.
Lesson: three earlier readings were wrong and all three were checkable: the frame rate (assumed, never measured:
the reports carry a timestamp), the 0.3 mm steps (blamed on the fit, produced by a filter one stage later), and
the helpfulness of patch 0004 (written for flicks, never looked at on a deliberate stop). Record the gesture that
is complained about and look at what was emitted before theorising; and score a filter on the user's own data
through the next stage's logic, not on the raw trace.
Result: installed with `sudo ./install.sh iptsd` on Dec 4 at 23:17 (no rebuild; the installed binaries are
identical to the build tree and the configuration to the repository's) and in daily use since, across the update
to kernel 7.3.8. User, Dec 9: "everything feels great".

## 2026-12-09 to 10: thin, tinny speakers; Microsoft's tuning found in the driver pack and run in PipeWire

Complaint: the speakers work but sound thin and tinny next to other premium laptops.
What the stock path is (read from the running system, nothing changed): one RT1320 stereo smart amplifier
on SoundWire link 0 drives both speakers; the "second amp" in ACPI is the same chip under a second class id.
The amplifier runs without the DSP firmware and tuning it gets on Windows (`rt1320-sdw` asks for
`realtek/rt1320/rt1320_<vendor>_<product>_<sku>.dat` and `rt1320_RAE_*.dat`; linux-firmware has neither).
The SOF function topology `sof-sdca-1amp-id2` puts three things on the speaker path: a 2nd-order 100 Hz
high-pass, a pass-through FIR and an enabled compressor with threshold -30 dB, knee 20 dB, ratio 10:1 and
+13.7 dB make-up (10.7 dB from the curve's own rule plus 3 dB post gain, read from `master_linear_gain` in
the blob). So a quiet signal is amplified by 13.7 dB and a full-scale one comes out at -4.1 dBFS: the stock
path never puts more than that on the amplifier. PipeWire did the volume in software in front of it; the
speaker sink stood at 16% (-47 dB), so in practice the user listened to an uncorrected speaker with a
100 Hz high-pass. UCM (`Intel/sof-hda-dsp/dsp.conf`) only switches the compressor on in its BootSequence
and can load other blobs per product from `blobs/sof/user_configs/<vendor>/<product>.conf`; not used here.

Where the manufacturer's tuning is: a Windows VM would not help (the audio drivers need the physical
amplifier), and is not needed. Microsoft publishes the drivers as one MSI, Download Center id 108014
(id 106120 is the Snapdragon model): `SurfaceLaptop7withIntel_Win11_26100_26.114.42377.0.msi`, 0.9 GB. 7z
extracts its streams; the two cabinets hold 782 files under MSI keys, and the names come from the File,
Component and Directory tables (string pool plus column-major tables; `audio/fetch-tuning.py` decodes just
that). Audio parts: Intel SST and SoundWire drivers, Realtek SDCA (`RtkSdcaXuSRF`, with `RTKDAT_*.dat`),
Dolby DAX3 (`dax3extrtk`, one XML per subsystem, among them `SOUNDWIRE_MAN_025D_FUNC_1320_SUBSYS_307210EC`)
and Microsoft's own `apoextension/SurfaceAPO_3072.json` and `_3074.json`. This machine's audio controller
has PCI subsystem 10ec:3072, so 3072 is the 13.8" and 3074 presumably the 15" (same dynamics, a different
correction EQ). The Realtek `.dat` files carry no recognisable header (not the `0x0a1c5679` / "AFX"
container the Linux driver loads), so no amplifier firmware comes out of the pack. Dolby's XML was only
skimmed: in its first profile the speaker optimizer and bass enhancer are off. Not analysed further.

The JSON is readable. `R/EFX` (endpoint effect, 48 kHz) is a chain: VolumeControl, MainEQ, VolumeDepLS,
VolumeDepPN, VolumeDepHS, VolumeDepMBDRC4, Crystal1, Crystal2, OutputLimiter; `R/MFX/<mode>` holds one EQ
per stream category. Biquads are `[b0 b1 b2 a1 a2]` with the denominator `1 + a1 z^-1 + a2 z^-2` (the other
sign would be unstable). Channel layout is my reading: stages times channels with the channel innermost.
Evidence: in every bank the coefficients come in pairs that are identical except in three MainEQ stages and
one mode-EQ stage, and the channel-major reading would give one channel two high-passes and the other none.
What the numbers say, 13.8":
- static EQ, per speaker: about -5 dB from 400 Hz to 1.25 kHz, a notch of -11 dB at 5 kHz, the right
  speaker 3 dB lower around 540 Hz and different above 5 kHz; high-passes at 75 Hz (endpoint) and 50 Hz (mode);
- volume-dependent sets, one per 2.5 dB (2.75 dB) of volume: a low shelf from 0 dB at full volume to +20 dB
  below 100 Hz at -20 dB and lower, a notch at 60 Hz growing to -20 dB with it, a high shelf growing to
  +10 dB. The shelf gain is the attenuation plus 1 dB: the bass stays where it is at full volume while
  everything else is turned down;
- 4 bands split at 120, 800 and 6750 Hz: thresholds -8/-6/-6/-7 dB, ratios 2/1.7/1.5/1.5, pre-gain
  +4/+5/+1/+1 dB at full volume falling to +2/+3/0/0, attack 10/10/1/1 ms, hold and release 100 ms;
- "Crystal": seven narrow-band limiters, centre / width / limit: 135/130 Hz at -6 dBFS, 310/190 at -18,
  440/180 at -26, 540/170 and 620/170 at -28, 700/170 and 800/170 at -26;
- output limiter at -0.5 dBFS with 10 ms look-ahead.
The volume is the first block, so the compressor and limiters work on the level actually sent to the
amplifier and are idle at normal listening volume. That is the reason the sink volume has to reach the
processing instead of being applied before or after it.

Implementation (`audio/`): `gen-tuning.py` writes Microsoft's numbers into a header; `sl7_speaker.c` is a
LADSPA plugin, about 500 lines, compiled with that header. Considered and dropped: a graph of PipeWire's
builtin filters (no compressor; a level-dependent chain from primitive nodes would be large and untestable
outside PipeWire) and LSP plugins (need two packages and still have neither the volume-keyed sets nor the
narrow-band limiters). Ours, not Microsoft's: the crossover (Linkwitz-Riley 4th order, all-pass aligned so
the bands sum flat; the JSON has only the frequencies), peak detectors with hold and exponential release,
the narrow-band limiter as `x - (1 - g) * bandpass(x)` in series, a sliding-minimum look-ahead limiter with
a hard clamp behind it, and blending between neighbouring volume sets instead of switching (both sets are
stable and the stable region is convex, so the blend is). Set k is reached at the volume where Microsoft
first uses it, so the lift is never below theirs and at most one step above within a step.

PipeWire and WirePlumber, found by reading the installed files and trying against a null sink:
- filter-chain's `capture.volumes` hands the sink's channel volumes to control ports and stops applying
  them to the signal (`softVolumes` stays 1.0). One entry per channel; with a single entry the last channel
  wins. Mute is still applied by the stream. Hence `Volume L` and `Volume R`; the tables follow the louder.
- an absolute LADSPA path needs the `.so`; a relative name gets it appended and is searched in /usr/lib64.
- WirePlumber 0.5.19 ships `node/software-dsp.lua` (not in the default profile: `node.software-dsp =
  required`): `node.software-dsp.rules` with `create-filter { filter-path, hide-parent }` loads the
  filter-chain when the matching node appears and takes the raw node away from every client. The file
  named by `filter-path` must begin with `{`; comment lines before it make WirePlumber report "Unable to
  load filter graph" and still hide the raw sink.
- WirePlumber saves the volume of a virtual sink under `Audio/Sink:media.name:<media.name>`, not under the
  node name. My first seed used the node name and the new sink came up at 100% (harmless then: the raw sink
  was still at 16%).
- the newer `node.filter-graph.rules` (a graph inside the sink's own converter) was not used: whether the
  volume reaches such a graph could not be established from the installed files.

Levels and safety, in the order they were decided:
- The DSP compressor has to be off (it would pump on the lifted bass) and with it goes its 13.7 dB of
  make-up. The DSP speaker volume is set 4 dB down (`Post Mixer Speaker Playback Volume` 43; 45 is 0 dB,
  2 dB a step): the plugin's ceiling of -0.5 dBFS then arrives at -4.5 dBFS, under the stock path's
  -4.1 dBFS. The amplifier has no protection firmware here, so this is the one number not to raise blind.
- The DSP's 100 Hz high-pass stays for the same reason. Cascading Microsoft's 50 and 75 Hz high-passes on
  top would lose more of 60 to 100 Hz than Windows does, so the plugin skips them while `DSP highpass` is 1
  and uses one 35 Hz high-pass for the sub-bass slope. Against Windows that is about 3 dB less at 63 to
  80 Hz and 1.8 dB less at 100 Hz.
- `Bass limit` and `Treble limit` are 15: the lift follows the volume 15 dB down (about +15 dB of bass,
  +6.5 dB of treble) instead of Microsoft's 20, until the speakers have been measured.
- The raw speaker sink is kept at 0.064 (WirePlumber's default for a new route, so a lost state changes
  nothing) and the plugin's `Output gain` of 23.88 dB undoes it in floating point. First version had the
  raw sink at 1.0; writing the troubleshooting entry showed what that meant if the plugin ever failed to
  load: full-level unprocessed sound from a sink no application can see or turn down. Now that case is quiet.
- A user unit, `sl7-speaker-mixer.service`, sets the two mixer values at each login: `alsactl` re-runs
  UCM's BootSequence (compressor on) whenever the card's control list changes with a kernel or firmware
  update, and its daemon had not yet written the new values to `asound.state` minutes after the change.

Verification, all without sound from the speakers:
- `tests/check.py`, 50 checks on the compiled plugin against a reference computed from the JSON: response
  of the whole chain, both channels, nine volume and trim combinations, worst deviation 0.022 dB; each
  compressor band on its static curve within 0.03 dB; each narrow-band limiter holds its band at or under
  its limit (0.02 to 0.35 dB under; the neighbours overlap) and within 0.21 dB of the series-chain reference;
  ceiling exactly -0.5 dBFS under four two-minute hostile runs (full-scale squares, 4x over-range, NaN and
  infinity injected, volume jumps, in-place buffers, random block sizes). Cost: 0.8% of one core.
- in PipeWire: a private filter-chain process feeding a null sink, tones recorded from its monitor at 30%
  volume: 100 Hz, 1 kHz, 8 kHz on both channels equal the reference to 0.00 dB; repeated with the null sink
  at 0.064 and the output gain, same numbers, and a full-scale tone at 100% volume matches the offline
  harness (-5.76 dBFS) while the link carries +21 dBFS in between.
- deployed: digital silence played to the default output runs application, `sl7_speaker`,
  `sl7_speaker_out`, hidden raw sink, and `pcm2p` goes RUNNING at S32_LE 48 kHz; it closes again when idle.
  `./audio/install.sh remove` and a reinstall were both run.
Mistakes on the way: the first test harness returned its instance by value while the plugin held pointers
into it (controls read from dead stack; the first "pass" was meaningless); the compressor blob was first
decoded 20 bytes early (the blob has a size word and four reserved words before the parameters).

Open: nobody has listened to it yet at the time of writing, and nothing has been measured acoustically.
A USB microphone sweep should settle the channel order, how much bass lift is clean (then `Bass limit` 60)
and whether the DSP high-pass can go lower. The Dolby layer is unread. The 15" is untested: its file
parses and differs only in the correction EQ, but `audio/install.sh` has not run there.
State: installed for this user on the 13.8" (output "Surface Laptop Speakers" at 35%).

## 2026-12-10 evening: the speakers measured with a microphone

Setup: Audio-Technica AT2020USB+ (USB, 16 bit, 48 kHz, capture gain at 0 dB), one position in front of the
laptop, uncalibrated, an ordinary room (floor -57 dBFS broadband, mostly below 100 Hz). Plugging the
microphone in made its headphone jack the default output, as any USB audio device does; the measurement
plays to `sl7_speaker` by name. `audio/measure.py` plays stepped tone bursts (0.16 to 0.4 s, raised-cosine
edges) after a sync burst and analyses each by projection on the fundamental and harmonics 2 to 5 over
whole cycles; harmonics 6 to 40 together are the "buzz" figure. Stepped tones instead of a sweep: the
questions were about distortion at known levels as much as response, and no FFT is needed. The raw path is
the plugin with `Enable` 0 (volume only), so "amplifier level" below is tone level plus sink volume minus
the 4 dB DSP trim, before the DSP's 100 Hz high-pass. The tool restores volume and `Enable` in a `finally`.
Pitfall: `pw-record` with `node.dont-fallback` is dropped by WirePlumber 0.5.19 ("defined target not
found") after a few milliseconds; without it the named target works.

Raw response, 72 tones per side at -22 dBFS amplifier level, third-octave bands, both sides averaged,
relative to 500 Hz to 2 kHz: 100 Hz -33 dB, 125 -30, 160 -25, 200 -23, 250 -18, 315 -15, 400 -6.5; flat
within 2.5 dB from 500 Hz to 3.15 kHz; 4 to 6.3 kHz +6 to +7; 10 kHz -7, 16 kHz -14. That is the complaint
in numbers: nothing below 400 Hz and a peak at 5 kHz.
Processed at the user's 35% (-27.4 dB), same tones 6 dB hotter: 100 Hz -16, 125 -11, 160 -6, 200 -5,
250 to 400 within 4, 500 Hz to 5 kHz within 3, 6.3 to 12.5 kHz 0 to +4, 16 kHz -3. Spread from 160 Hz to
12.5 kHz: 31 dB raw, 10 dB processed. Processed minus raw against the filter model: within about 1 dB from
160 Hz to 8 kHz on both sides (a constant +0.4 dB or so); larger differences only below 140 Hz, where the
tones are at the room's noise, and above 9 kHz, where single-position comb effects move between runs.

Channel order, the open point of the tuning's layout: the two speakers differ in the way Microsoft's two
channels do. The left speaker has an 8 dB dip at 2.4 to 2.6 kHz and only channel 0 has a +3.5 dB filter at
2.5 kHz; the left's 5 kHz peak is stronger and lower in frequency (5.35 against 5.66 kHz) and channel 0's
cut is deeper and lower (-8 dB at 4.9 kHz against -6 dB at 5.2 kHz); the right is 4 to 6 dB hotter at
635 to 713 Hz and only channel 1 has the -3 dB at 541 Hz; the right is 11 to 17 dB weaker at 10 to
12.7 kHz and channel 1 has the larger treble boost. Channel 0 is the left speaker, as assumed.

Distortion against level on the raw path, both speakers, 0.3 s bursts:

| amplifier level | 100 Hz | 126 Hz | 159 Hz | 200 Hz | 252 Hz | 318 Hz |
|---|---|---|---|---|---|---|
| -12 dBFS | 2.0% | 1.0% | 2.0% | 1.9% | 2.0% | 1.5% |
| -9 dBFS | 1.8% | 2.4% | 3.1% | 3.1% | 2.7% | 2.1% |
| -6 dBFS | 2.7% | 3.5% | 7.2% | 5.4% | 3.2% | 2.0% |

Buzz at most 1.1%; the fundamental follows the drive within 0.2 dB from -12 to -6 dBFS, so nothing is
running out of travel. -6 dBFS is 1.5 dB under the most this setup can send (-4.5 dBFS). Lower levels read
the same or are limited by room noise. 440, 540 and 700 Hz were taken to -18 dBFS only, 8 to 10 dB over
Microsoft's narrow-band limits there: 0.4 to 0.8%. So harmonic distortion at this position does not
explain those limits; they may guard something a microphone in front does not hear (the chassis, the
palm rest) or assume a hotter amplifier than Linux runs. The plugin keeps them.
Below 160 Hz at equal amplifier level (-14 dBFS after the high-pass, tones pre-boosted to cancel it):
159 Hz -58.2, 126 -61.1, 100 -65.1, 80 -68.9, 63 -73.1 dBFS at the microphone, 12 dB per octave, clean. At
100 Hz the speakers give about 31 dB less than at 500 Hz for the same drive.

Decisions:
- `Bass limit` 60 (was 15): Microsoft's full low shelf. Against 15 it adds 3.4 dB at 100 Hz and 2.6 dB at
  125 Hz at this volume and takes off half a dB between 250 and 400 Hz.
- `Treble limit` stays 15. The processed treble measured 0 to +4 dB over the midrange with it; the full
  shelf would add 2.4 dB at 8 kHz and 3.5 dB at 12.5 kHz. The microphone is not calibrated up there and the
  complaint was tinny sound, so the brighter setting is left to taste.
- The DSP's 100 Hz high-pass stays. Matching Windows would gain 2 to 3 dB between 50 and 100 Hz, in a
  region that ends up about 22 dB (80 Hz) to 40 dB (63 Hz) under the midrange even with the full lift;
  Microsoft's own 60 Hz notch takes most of it out again.
Not done: a second microphone position, anything above -18 dBFS in the midrange, the 15". Captures and
plans are in `captures/audio-20261210/` (not in the repository).
Result: user, Dec 10, after listening with the full bass lift: "Sounds better. I think we're at the limit of
the hardware."

## 2026-12-10 night: the haptic press is "a bit stiff"; the click force cannot be set, the tick strength can

Request: lighten the press of the haptic touchpad a little.
What decides a click: the pad's firmware. iptsd gets the button as a bit in one of the firmware's button
reports and the firmware plays the haptic tick itself, also in the raw heat-map mode iptsd puts it in.
The pad's report descriptor (readable in sysfs) has the two settings Windows documents for haptic
touchpads, both feature reports in the Precision Touchpad collection: report 136, Button Press Threshold
(Digitizer page, usage 0xB0), logical 1 to 3, physical 110 to 190 g, two bits; report 135, Haptic Intensity
(Haptics page, usage 0x23), 0 to 100. Microsoft's haptics guide: the lowest step is the lightest, a device
that has been told nothing uses a default of its own, and Windows sends both at enumeration and after a
reset. Nothing on Linux sent either. Kernel 7.3.8 has CONFIG_HID_HAPTIC, but hid-multitouch only drives
pads with host-triggered feedback (auto and manual trigger reports), which this one does not have.

First attempt, a root tool on the hidraw node: set report 136 to 1. The pad acknowledged it (the QuickSPI
driver waits for SET_FEATURE_RESPONSE and would have returned a timeout otherwise; nothing in the kernel
log), the value read back as 2, and the user felt no change.
Why, from Microsoft's driver pack: Windows does not use the firmware's Precision Touchpad collection at
all. `SurfaceTouchPadProcessorUpdate.inf` registers `TouchPenProcessor0C9F.dll` (19.7 MB) as
`Heat\SoftwareProcessor` on the pad's heat-map collection: Windows runs the pad in the same raw mode as
iptsd, and that processor has its own click logic. Its strings name it: ClickLogic, AdaptiveClickThresholds,
"Click Press Threshold" and "Click Release Threshold", six force channels and a total force, press-force
and threshold histograms in grams from under 50 to over 600, five haptic intensity levels, a handler
`HandleTouchpadFeatureSetGet`, and a command channel to the firmware ("Cnm") whose report is chosen by
buffer length, which matches the pad's vendor feature reports 41 to 45 (15 to 510 bytes).

Second attempt, a prompted probe run by the user (transcript in captures/, not in the repository):
- raw mode, strength 100 and then 10: the tick was clearly weaker. The setting works.
- native mode (iptsd stopped), click force 3 and then 1: no difference in the force needed. Back in raw
  mode: no difference either. The setting does nothing in either mode.
- reads are worthless. Report 135 answered 0x32 (50) every time, also right after 100 and 10 had been set
  and felt. Report 136 answered 0x32, 0x15 and 0x00 at different moments, which are the bytes other
  reports had just returned (135 holds 0x32, 130 and 131 hold 0x15): the firmware does not fill the
  answer. Report 96 likewise ends in the bytes of the metadata report read earlier. The first tool's
  "was 2, now 2" was a masked leftover byte and meant nothing.
The dump of all feature reports gives no readable threshold: the vendor reports (9, 17, 95, 96, 102)
hold opaque bytes. None of them was written to.

Result:
- iptsd patch 0013 adds `[Touchpad] HapticIntensity`, sent after the mode switch at every start, limited
  to the descriptor's range, never fatal, no read-back. A first version also had `ClickForce` and logged
  the previous values; both were removed after the probe. Tested with a fake HID device against the pad's
  real descriptor (report 135 with the right value, clamping) and by a full rebuild of all 13 patches.
- `tools/haptic.py N` sets the strength live for trying values. The configuration leaves
  `HapticIntensity` commented out until a value is chosen.
- The click force stays the firmware's. Changing it would mean doing what Windows does: find the firmware
  commands the processor uses (its thresholds, or host-triggered clicks with the firmware's own click
  switched off) in a 19.7 MB binary, and send vendor commands to a firmware that cannot be read back.
  Not started.
Lessons: a setting in a report descriptor is a claim, not a behaviour, and on this firmware neither is a
read; ask the finger. And look at what the other operating system actually loads before assuming it uses
the standard path: the same raw mode that made iptsd necessary also moved the click logic to the host.

## 2026-12-11: the click force after all: the firmware takes its thresholds from the host; the adaptive logic of Windows ported; `sl7-touchpad`

Request, after the dead end above: reverse engineer Microsoft's processor and get control of the click
force. Then, once a fixed force worked: the same adaptive behaviour as Windows, and an easy tool for
click weight and haptic strength.

How it was read: `TouchPenProcessor0C9F.dll` from the driver pack (PE32+, 19.7 MB, no symbols), with
capstone and pefile from a Python venv and a handful of scripts (strings and cross-references, an
annotated linear listing of the click-logic module). The names come from the binary's own TraceLogging
event descriptors, which sit three bytes before each name and are what the code references. Ghidra was
not used. Nothing of Microsoft's is in the repository; the scripts and listings stay in `~/.cache`.

What Windows does. The processor does not decide clicks. It picks a press and a release threshold in
grams for what is on the pad and sends them to the firmware whenever they or its palm state change, in
the vendor feature report with usage 0xFF00:0xC9 (report 9 here, 63 bytes):
`8E A8 <press u16> <release u16> <gesture flag> <palm state>`. 0x8E marks host feedback, 0xA8 is the
command. The firmware compares its own force measurement with them, moves the button and plays the tick.
Every frame carries the firmware's side of this in a report of type 0x96 (48 bytes): force in grams,
six force sensors as floats, the button, and the press and release thresholds it is using. In the
recording of Dec 4 that block says 150/95 throughout, and the button went down at 157 g and up at 89 g:
150/95 is what the firmware uses when nobody tells it anything.
The table (press/release in grams, for the three levels of the Windows setting, registry
`TouchpadForcesensitivity`): one finger 110/55, 150/95, 190/135; two fingers 160/87, 200/127, 240/167;
three and more 310/201, 350/227, 390/253; click held with the finger at rest 110/20, 150/20, 190/20;
click held and dragging: release 0; two-finger drag 160/55, 200/95, 240/135; one finger moving fast, or
several fingers moving: 32767 (no click); only a palm: 32766. The situations come from small state
machines: a drag is a click plus more than 5 mm of travel, "at rest" is under 5 mm/s and "dragging" over
8 mm/s; fast one-finger motion starts above 20 mm/s after 5 mm and ends under 8 mm/s or when the speed
falls to 0.6 of its mean over 15 frames for 3 frames; several fingers count as moving when all travelled
5 mm. On top: a release threshold that follows the force when a finger is added during a press, and a
press threshold raised by a third of the force that built up while clicks were blocked. A fourth
detector (two fingers moving in parallel, which would set the gesture flag) is off by default.

First test on the pad (user, `sudo tools/haptic.py click 110` and `click 190`): "The clicks feel
different and I like the lighter setting."

The port: `core::ClickLogic` in iptsd (patch 0013, which replaces the HapticIntensity-only version of
the night before). Inputs are iptsd's own contacts and the 0x96 block, which the parser now hands out.
`[Touchpad] ClickForce` (grams for one finger; 110, 150, 190 are the Windows levels, 80 to 210 accepted
by continuing the table in a straight line), `ClickAdaptive` (default true), `HapticIntensity`. The
thresholds go out from a thread of their own, newest only, so frames never wait for a feature report;
on stop the one-finger pair is put back. The three settings are applied again when a configuration
file changes (looked at about once a second while frames come in, and on the first frame after a
pause). Different from Windows: the contacts and the palm verdict are iptsd's, not Microsoft's; the
accessibility-mode rows of the table are not ported; the gesture flag is always 0.

Checks, all without the pad:
- A Python transcription of the disassembly is the reference. The C++ port against it on the Dec 4
  recording (13,330 frames; 215 messages) at all three levels: no difference in situation or message.
- The same on random pad situations (fingers, palms, speeds, forces, button; 6 seeds of 200,000 frames at
  7 levels from 80 to 210 g, every row of the table reached): no difference in 8.4 million frames.
- iptsd's real runner and application over the recording with a stand-in device that records feature
  reports, while the configuration changes: 16 checks (first message before the first frame, blocking and
  unblocking, a new force and strength within 128 frames, switching off puts 150/95 and 50 back, fixed
  mode never blocks, plain thresholds left on stop).
- The same with the real `sl7-touchpad` changing the settings file during the run: 9 checks.
- That test found a bug: file times in libstdc++ count from the year 2174 and are negative today, and
  "newest" started at 0, so no change was ever noticed.
- Full rebuild from the 13 patches; contact output of `iptsd-replay` on the recording unchanged.
Not checked: the reference against Windows on this hardware. The reference is one reading of a
disassembly; two models that agree can share its errors.

On the pad, after `sudo ./install.sh iptsd` (Dec 11, 10:22). User: "Click behavior and the tool are all
great. I can't tell if the pointer behavior has changed." From the journal of that run:
- the firmware's own report follows what is sent: "The firmware reports click thresholds of 110 g (press)
  and 55 g (release)", and 150/95 a quarter of a second after the tool chose medium.
- a feature report is quick: the log lines before and after sending thresholds, or thresholds and
  strength, carry the same millisecond; and the 32 frames counted after each of six setting changes took
  254 to 255 ms, which is the 8 ms schedule. No warnings.
Whether the pointer path changed: patches 0001 to 0012 and the libinput quirks are untouched, the
installed configuration differs from the committed one in the two click lines only, patch 0013 rewrites
two existing lines (the runner keeps the configuration it passes on; the parser's test for the button
report became an else-if), no file of the daemon's own output code is in it, and `iptsd-replay` with the
installed build and configuration gives the same 13,328 lines (contacts, conditioned positions, lift
velocities) as the build from before the click work. Not measured: the pointer's output on the live pad
while threshold messages go out, which they do when a finger starts and stops moving fast.

`sl7-touchpad` (installed to /usr/local/bin by `install.sh iptsd`): `click light|medium|firm|<grams>`,
`haptic off|low|normal|high|max|<0..100>`, `adaptive on|off`, `reset`, `show`; with no arguments a
single-key screen to adjust while pressing the pad. It writes `/etc/iptsd.d/99-zz-touchpad-settings.conf`
in place (root:wheel, 664; read after the repository's file), so no sudo and no restart. The
repository's default is ClickForce 110, adaptive, HapticIntensity unset. `tools/haptic.py` stays as the
root tool that talks to the device directly.
Lesson: the setting that a descriptor advertises and the firmware ignores (110, 150, 190 g) was a true
description of the feature and a false description of the interface; the numbers were the lead.

## 2026-12-11 afternoon: code review of the whole repository; a flat thumb that cannot click, a pointer that dies under a resting palm

Request: a code review of all the work in this repository. Four passes (the click commit; the speaker
commit; the touchpad work before it; installer, kernel, camera, terminal), 60 findings, 30 marked
important, none fixed by the review itself. The two that asked for a test on the pad were tested first.

User, on the pad (110 g, adaptive): "A fully flat thumb indeed doesn't click properly, or click-drag.
Pointer movement while palm is resting on pad is intermittent. The more palm, the more likely it doesn't
work, but it's not 100% consistent."

Recording: `sudo tools/capture-feel.py palm` (new: twelve prompted phases with thumbs and palms, about
three minutes), made with `sl7-touchpad adaptive off` so that everything clicks. 12,054 reports.
What the contact finder sees (length of the contact, its long axis):
- thumb tip, clicking: 1.2 to 1.8 cm. Accepted throughout.
- thumb laid flat: 1.9 cm at rest (60 g), 2.0 to 2.3 cm pressed (up to 570 g), 1.1 to 1.4 cm wide, always
  more than 2.5 cm from the left and right edge. The validator rejects it once it passes SizeMax = 2.0 cm,
  and the rejection sticks until it lifts: 70 to 97 % of the frames of a press.
- heel of the hand: 2.4 to 15 cm, often two contacts, sometimes one degenerate blob of 40 to 70 cm that
  counts as unstable and is therefore not checked at all. Small parts of it measure 1.7 to 2.4 cm like a
  thumb, and those sat within 0.8 cm of the left or right edge in 90 % (typing) to 100 % (palm with a
  clicking finger) of their frames.
- force: typing with the palms where they fall reached 94 g at most; leaning on a palm, 700 g.
- contacts blink: 70 times a contact was gone for one to five frames and came back under its index,
  nearly all of them palms. None in the Dec 4 recording.
- the firmware has a habit of its own: when a contact joins others it reports thresholds of 32767/0 for
  exactly two frames (64 times here, 14 times on Dec 4 before anything was ever sent to it), a button
  freeze of 16 ms. The Dec 4 entry's "150/95 throughout" overlooked those.
- the pad keeps sending empty frames for 110 to 210 ms after the last contact left, then pauses.
  (An analysis script of mine had the frames one report early for a part of the recording, which made
  it look as if the stream stopped with a contact still down. The first report of a recording has no
  heatmap; frames have to be paired with the reports after it.)

Pointer under a palm. From the evdev side of the recording, per phase, the share of reports in which the
number of open slots disagreed with BTN_TOUCH or the finger count announced in BTN_TOOL_*:
thumb resting, finger pointing 30 %; palm resting 43 %; a little palm and a finger pointing 99.6 % (one
slot open, BTN_TOUCH released, no finger announced); a lot of palm 98.6 % (the same, or three to five
fingers announced for one slot); palm and clicking finger 96.5 %. libinput has no pressure axis on this
device and goes by BTN_TOUCH and the announced count: no BTN_TOUCH leaves every touch hovering, three
fingers are a swipe, two are a scroll or move at the two-finger scale (0.45).
Cause, in the daemon's touch output (patches 0001 and 0005 added to it, the base had the count already):
BTN_TOOL_* and the motion scale counted every contact including rejected ones, and a rejected contact
that was the singletouch contact kept that role, because the check that preserves the state during the
lift grace also matched a contact that is present and lifted.
Fix, iptsd patch 0014: the touches that are reported are a set of their own, and BTN_TOUCH, BTN_TOOL_*,
the singletouch position and the motion scale follow it, emitted once per frame. When the singletouch
contact goes, the next takes over in the same frame. BTN_LEFT is not released with the touches anymore:
it is the firmware's button, and it is down while a rejected thumb holds it.
Check: a simulator (the daemon's real touch.hpp with a uinput stand-in that drops unchanged events, and
the recording's own clock) reproduces the recorded evdev state per phase with the old code, and gives
0.0 % disagreement in every phase with the new. On the Dec 4 recording old and new differ in 46 of 9,742
reports, all where the first finger of a multi-finger gesture lifted first: BTN_TOUCH used to drop for
all touches at once, now the remaining finger carries on.

Click with a flat thumb. Cause: the click port took the validator's verdict for "palm", and "only a palm"
means no click. A thumb that landed small clicked and was let go when it flattened past 2.0 cm; one that
was flat before it pressed never clicked. Rule, from the numbers above: for the click a palm is longer
than 2.5 cm, or longer than 1.7 cm with its centre within 1 cm of the left or right edge; it stays a palm
until it leaves; everything else is a finger (`ClickPalmSize`, `ClickPalmEdge`, `ClickPalmEdgeSize`).
A contact that blinks is kept for LiftGraceMs. iptsd patch 0015.
Check, closed loop on the recording (reference model, a simulated firmware that clicks with the model's
thresholds; recorded clicks at fixed 110/55 against clicks with the adaptive thresholds at 110 g):
thumb tip 6/6; flat thumb 7/7, held 2.46 s/2.49 s; flat thumb holding while a finger drags 4/4, held
11.99 s/11.99 s, as a two-finger drag; palm alone, resting 3/1 (16 ms) and leaning 3/0; palm with a
clicking finger 6/6; typing 0/0, 79 % of its frames "palm only". The two clicks recorded while a flat
thumb rested and a finger pointed do not happen (the pair needs 160 g), nor four of the five clicks
recorded while a finger was moving the pointer next to a palm, which is the point of those rows.
Open loop, C++ against the reference on both recordings at 110, 150 and 190 g: no difference in
situation or message (25,384 frames per level), now including the palm and drag rows on real data.

Also in 0015, from the review: the one-finger thresholds of a settings change go through the sender
thread (sent directly they could be overtaken, and after ClickForce was switched off nothing corrected
that); a changed configuration is told from name, time and size of every file (the newest time alone
missed a change next to a file dated later; tested with a file dated 2031); the files are looked at
before they are read at start; thresholds and HapticIntensity only go to touchpads; the sender thread is
joined however run() ends and does not take SIGTERM/SIGINT.
`sl7-touchpad`: the screen fits 80 columns and is cut to the terminal's width, an arrow key no longer
quits, the save leaves a readable file at every moment, /etc/iptsd.conf is read too and names without
regard to case, `a` switches adaptive on when no weight was set. The installer gives the settings file to
wheel or sudo, whichever exists. `capture2.sh` creates its directory, lost a stray line, and restarts
iptsd at the end; `metrics.py` assumes 125 frames per second; `capture-feel.py` keeps the finished phases
of an interrupted recording.
All checks repeated on a build from the fifteen patches: reference comparison, touch simulator, the two
stand-in device tests (16 and 9 checks).

Not fixed, from the review. Touchpad: speed measured from processing time, so a scheduling stall can make
a lift look like a flick; a fast finger that blinks is not re-attached; the motion-scale offset can
saturate at the pad edge after a two-finger gesture; LiftGraceMs = 50 delays every lift; coasting also
applies to one-finger pointer flicks. Speakers: an interrupted driver-pack download counts as complete;
a stored default sink can bypass the plugin; a failure between stopping and starting WirePlumber leaves
it stopped; re-running the installer resets the tuning file and the volume; 18 of the 50 offline checks
pass on empty output. Installer: on other distributions `cp -a` of the staged libcamera hands / and /usr
to the sudo user; the Secure Boot message appears with the key enrolled (mokutil exits 1 under
pipefail); patched libcamera and VTE builds are reused forever and can lose their version lock; kernel
sources of x.y.0 kernels fall back to the previous series. Camera patch: the zoned AWB statistics on the
GPU path all land in row 0; buffers of a previous session are flushed after a restart; two defects in
the CPU fallback.
On the pad after `sudo ./install.sh iptsd` and `sl7-touchpad adaptive on` (user, Dec 11): "Feels good."

## 2026-12-11 evening: the rest of the review

Request: "Fix everything else you found in the review in the order you think is best." Order taken: what
can damage a system or mislead first (installer, packaging, kernel sources), the camera patch (its build
runs long), the touchpad motion items, the speaker installer. Nothing here needed the pad or the camera
to write; what could not be checked without them is listed at the end.

Installer and packaging.
- `install.sh libcamera` on other distributions copied the staged tree with `cp -a`, which puts owner
  and mode of the stage's directories on the existing ones: /, /usr, /usr/lib ended up owned by the
  user who ran sudo. Now `tar --no-same-owner --no-overwrite-dir`. It also checks that the loader
  resolves libcamera.so.0.7 to the staged copy before it installs the tuning file, which the stock
  library rejects; `source-build.sh` no longer guesses `lib` when pkg-config has no libcamera.pc.
- Secure Boot: `mokutil --test-key` exits 1 when the key IS enrolled, and with pipefail the pipe into
  grep made every re-run say that the key must be enrolled and ask for a reboot into a MOK screen that
  never came. The output is captured and matched instead. Tested with a stand-in mokutil in its three
  states. `status` no longer stops where mokutil is missing.
- Patched libcamera and VTE packages were reused once they existed: this machine still ran the Fedora 44
  build of libcamera on Fedora 45 (0.7.2-2.sl7.fc44, Fedora has 0.7.2-6). The fedora-rpm.sh scripts now
  decide: up to date means a package of Fedora's current source release that is newer than a copy of the
  patch in SOURCES with the same content (file times of the repository say nothing after a checkout).
  They refuse to build when the patch line did not get into Fedora's spec, and add it after the last
  Patch line as Patch9000. `install.sh` installs with `disable_excludes` and replaces the version locks
  only after the installation, reinstalls a rebuilt package of the same version, and falls back to the
  newest build when a rebuild fails. A first bug of mine in this: `ls | head` under pipefail ended the
  script when there was no package yet.
- Kernel sources: for an x.y.0 kernel whose tag check failed, the fallback walked into the previous
  series (v7.3 to v7.2), and any curl failure counted as "no such tag". Now series and patch level are
  split properly, only a 404 means missing, and the walk stays inside the series. Checked against
  kernel.org: 7.3.8 gives v7.3.8, 7.3.0 gives v7.3, 7.9.0 stops with a message.
- Smaller: GRUB without grubby or update-grub no longer ends `all`; `uninstall.sh` runs depmod for every
  kernel it removed modules from; the DKMS fallback unit finds dkms through PATH (Debian has it in
  /usr/sbin); `CLEAN` is gone from dkms.conf (ignored with a warning by dkms 3.1+, run between PRE_BUILD
  and make by older ones, where it would delete the fetched sources); the Bluetooth sleep hook reloads
  the driver only if it unloaded it; `iptsd/build.sh` applies the patches with commit signing off;
  `deps` installs 7zip and alsa-utils for the speaker installer.

Camera patch (`libcamera-0.7.2-sl7.patch`, regenerated from a tree of upstream 0.7.2 plus the patch).
- The zoned AWB statistics set the zone row only in the line-by-line path. The GPU debayer, the default,
  takes statistics for a whole frame (`processBayerFrame2`), where every sample went into row 0: the
  shading-aware white balance weighted the whole frame with the gains of the top edge. The row is now
  set there too.
- The mappings for the per-frame cache flush are keyed by fd number and outlived a streaming session;
  the next session's buffers get the same numbers. They are released in both debayers' `stop()`.
- CPU debayer: for BGR output formats the Bayer order is flipped and the "blue" argument carries red, but
  the shading rows were not swapped; and for packed 10/12 bit input the row index counted source bytes,
  which reads past the row (1928 px wide, index up to 2409). Rows and black levels are swapped, and the
  index is the pixel (`x - x / 5`, `x - x / 3`).
Compiled without warnings in a plain meson build, then as RPMs: libcamera-0.7.2-6.sl7.fc45.

Touchpad motion (iptsd patches 0016 and 0017, configuration).
- Time. Frames were stamped when they were processed. The pad's reports carry a 16 bit counter: exactly
  10,000 counts per second in both recordings, 78/80/82 between frames, in step with the recorder across
  every pause. `core::FrameClock` uses it after it agreed with the host's clock over 32 ordinary
  intervals, keeps the host's clock for a device whose counter does not, and lets the host bridge pauses
  beyond the counter's 6.5 s. Unit test: stall of 35 ms and a burst of four frames is 32 ms of sensor
  time; wrap; counter stuck at 0; counter in other units; no header.
- Tracker. A lost contact is also looked for where it was heading (velocity over five frames). Unit
  test: a finger at 350 and 600 mm/s that is gone for two or three frames keeps its index, which the old
  tracker fails in every case; a resting finger as before. The Dec 4 recording comes out identical; in
  the palm recording 772 frames have other indices (palm fragments that are re-attached).
- Coasting only for the fingers of a gesture, while there are two. A first version put a held contact
  back to where it was last seen when its partner lifted first, a jump backwards of 3.7 mm that the
  simulator showed as more travel in the scroll-flick phase, not less; it now advances step by step and
  stops where it is. Simulated on the Dec 4 recording: one-finger travel in the last 60 ms before a lift
  5.0 mm to 0.5 mm in the "normal" phase; two-finger flicks coast as before while both are held.
- The motion-scale offset is cut back at the pad edge. Direct test: after a 40 mm scroll, with the
  reported position pinned at the top edge, 5 mm back down are reported as 5.0 mm.
- `MotionScaleMaxSize = 1.68` (cm, libinput's palm size from the quirk): a longer touch is not a
  gesture finger for the motion scales. Direct test: a resting 1.9 cm thumb and a finger moving 20 mm
  reports 9.0 mm without it and 20.0 mm with it. In the palm recording the flat thumb was rejected
  outright most of the time, so the recording shows no difference.
- `LiftGraceMs` 50 to 30. Taps in the Dec 4 recording lasted 144 to 232 ms on the pad and 192 to 280 ms
  for libinput, whose limit is 180 ms. 30 ms still bridges three missing frames, the longest blink
  measured for a finger. Tap-to-click is off on this machine, so this was never felt here.
- `91-iptsd-keep-fuzz.rules`: libinput's fuzz rule drops LIBINPUT_FUZZ_* on a second event, as its own
  comment says; the rule takes them back from the device's database. `status` warns when the property
  is missing while HysteresisMm is set.
All earlier checks repeated on the build from seventeen patches' source: reference model on both
recordings at three levels (no difference), stand-in device tests, touch state 0.0 % inconsistent in
every phase of both recordings.

Speaker installer and plugin.
- The ceiling behind the DSP's high-pass. The plugin's ceiling (-0.5 dBFS, -4.5 with the DSP trim)
  holds in front of the DSP's 100 Hz high-pass, and a high-pass lets the peaks of clipped bass grow
  again. Modelled in the harness (the firmware's stock blob `highpass_100hz_0db_48khz` decodes to the
  same Butterworth section as the model): with processing on, hostile signals reached -3.5 dBFS behind
  the filter, 0.6 dB over the stock path's -4.1; in bypass (`Enable 0`) a full-scale 100 Hz square
  reached +2.7 dBFS, which is full scale at the amplifier. The claim "never more than the stock path"
  was wrong for those. `hp_guard` in the plugin runs a copy of the filter on its own output and moves a
  sample just far enough that the copy stays under the ceiling. New check 5: 96 hostile signals, at
  most -4.50 dBFS behind the filter. The other 50 checks pass unchanged, so ordinary signals are not
  touched.
- `audio/install.sh`: everything between stopping and starting WirePlumber is guarded by an EXIT trap,
  and the filter is written after the raw sink's volume is lowered, not before; running it again keeps
  the controls that were changed in the tuning file and the volume (it reset the volume to 35 % whenever
  it was above 60 %, and this machine's is 76 %); a stored default sink that names the raw sink is
  rewritten, and the default is set to the new sink if it still points there; only this card's Speaker
  route is edited; paused streams do not block; `set` refuses unknown controls and reports failure;
  tools are checked first; assignments that could end the script before its own message have fallbacks.
- `fetch-tuning.py`: downloads into a `.part` file and renames it, so an interrupted download is
  continued instead of taken for the pack; a cached pack that 7z cannot read is removed with a message;
  7z is looked for before the download; packs on the page are ordered by the numbers in the file name.
- `check.py` fails a response check when the harness exits non-zero or prints too few lines.
- README and comments: the bass was measured clean at -6 dBFS, 1.5 dB under the maximum, not at it.
All of it tested on copies and with stand-ins (state files, a stand-in curl and systemctl); the
installed speaker setup was not touched and nothing was played.

Not done: the feedback report is still matched like upstream matches its mode report (exact usage or a
range that covers it); with the touchpad check in front of it nothing else can be reached.
Not checked, needs the hardware: the camera after the four fixes (colour, restart); the motion changes
by feel (scroll ends, flicks, a resting thumb); the udev rule after a real `udevadm trigger`; the
installer steps as root on this machine; the speaker installer's real run; anything on Debian or Arch.
On the machine (Dec 11, afternoon): the user ran `install.sh iptsd`, `libcamera`, `kernel` and
`audio/install.sh` and reports "Everything has been run and seems to be working." Seen afterwards: every
installed file equals the repository's, libcamera 0.7.2-6.sl7.fc45 installed and version-locked with its
two subpackages, the speaker plugin rebuilt with 51 checks passed and the volume still at 76 %, the
touchpad node carries its four LIBINPUT_FUZZ properties, and the daemon's log has the firmware reporting
110/55 g and no warning but the usual one about the stylus.

## 2026-12-11 late afternoon: slow two-finger scrolls start late

User: "when I'm using multi-finger gestures like scrolling, if I'm moving very slowly, it takes a bit
before it actually starts to scroll. Single finger slow movements don't have this issue and move
immediately, even slowly."

Cause, from libinput's source (1.32.0, taken from Fedora's source package; the project's GitLab refuses
automated fetches): `tp_gesture_detect_motion_gestures` decides nothing while both touches have moved
less than 1 mm, has a shortcut by timeout only for fingers within 7 mm of each other along the pad and
40 mm across, and otherwise waits until both have moved `min_move` = 1.5 mm from their positions at the
start of the gesture (0.5 mm more per further finger). The scroll handler then works on per-frame
deltas, so the travel up to that point is not scrolled later. `scroll.threshold` is 0 for touchpads:
nothing else delays the start. One finger has no such threshold, only the hysteresis.
The user's fingers in the Dec 4 recording are 10 to 23 mm apart along the pad, so the shortcut never
applies. And iptsd scaled two-finger motion by 0.45 from the first frame (patch 0008, November), so
libinput saw 1.5 mm after 3.3 mm of finger travel. Not new today, but today's review did not see it.

Fix, iptsd patch 0018: the fingers of a gesture are reported unscaled until what has been reported of
each is past libinput's distance plus 0.5 mm, then scaled. A gesture begins when the number of gesture
fingers changes. `GestureStartScale` (default 1) is the scale of that first stretch.
Direct test (the daemon's touch output with synthetic contacts): two fingers at 2 mm/s are reported 1.5 mm
on after 3.3 mm of travel (1.66 s) with the old code and after 1.5 mm (0.75 s) with the new; three fingers
2.0 mm after 3.4 mm before and 2.0 mm now; the second 20 mm of a 40 mm scroll are reported as 9.0 mm
either way. Simulated on the Dec 4 recording, whose "slow" scrolls ran at 16 to 24 mm/s: recognisable
after 192, 112, 160, 120 ms before and 144, 96, 104, 80 ms after; scroll travel in that phase 103 to
111 mm; one-finger phases and the palm recording unchanged; touch state consistent throughout.
What is left for two fingers is libinput's own 1.5 mm, 0.75 s at 2 mm/s.

User, after installing that: "The problem is solved for two-finger scrolling, but three-finger swipes
still exhibit the slow behavior."
A swipe has a second threshold behind libinput's. libinput's swipe handlers send updates at once, but
GNOME Shell 51 (`swipeTracker.js`, read out of libshell's resources) collects the unaccelerated deltas
of a swipe and starts to follow it only at `DRAG_THRESHOLD_DISTANCE` = 16. libinput's unaccelerated
touchpad deltas are 1000 dpi units times 0.9 times 0.2968, 10.5 per millimetre, so that is 1.52 mm. For
three fingers: 2.0 mm for libinput, then 1.52 mm for the Shell, 3.5 mm on any touchpad. Here it was
5.9 mm with everything scaled by 0.6, and still 4.2 mm with the first version of patch 0018, which
stopped the unscaled stretch at libinput's distance.
Patch 0018 now has a start travel and a start scale each for two fingers and for three and more
(`TwoFingerStartTravel` 2.0, `MultiFingerStartTravel` 2.5 by default, `...StartScale` 1). The
configuration here sets `MultiFingerStartTravel = 4.0` (both distances and a margin) and
`MultiFingerStartScale = 2.0`. Direct test, three fingers at 2 mm/s until the Shell would follow:
4.2 mm (2.1 s) with libinput's distance only, 3.5 mm (1.8 s) with both at the real motion, 1.8 mm
(0.9 s) with both at scale 2; the 20 mm after that are reported as 12.0 mm in all three, the swipe
scale of 0.6. The scale of 2 is a choice, to bring a swipe near what a scroll needs; it halves what
three resting fingers have to shift before a swipe starts. Two-finger output is the same events as
before this addition on both recordings. There is no recording with three fingers.
The test files in the session's scratch directory were lost to a reboot; the direct test now lives in
~/.cache/sl7-re/scripts (touchunit.cpp, unit.sh).

User, after installing the swipe values: "Much better. I'm still noticing a bit of hitching with quick
flicks with either two, or three fingers. This is certainly in how I'm flicking with my fingers, since
when I'm careful, motion is smooth. Is there a bit more smoothing that can be done with multi-finger
flicks to make it a bit more tolerant to janky human fingers?"

Not smoothing: what a flick that is not clean looks like, and what the daemon made of it. The eight
two-finger flicks of the Dec 4 recording (160 to 230 ms each):
- the second finger came down 0 to 32 ms after the first, which had moved up to 2.3 mm by then;
- the fingers left 8 to 24 ms apart in all eight, at 170 to 450 mm/s.
The end. Each finger was held for the lift grace and coasted, but the one that left first was lifted
first, and since this morning's patch 0017 ("only while there are two") the other one then stood still
until its own grace ran out. libinput (`tp_gesture_update_finger_state`) debounces a change of the
finger count for 100 ms while a scroll or swipe runs and carries on with the touches that remain, so
every flick ended on a finger that had stopped: in the simulator all eight flicks have the fingers
lifted in separate reports and the last one after a report without motion. That change was mine, made
for the review's finding about one-finger flicks, and I had judged the remaining finger's coasting
irrelevant because I assumed that libinput ends the scroll when the first finger goes. It does not.
The start. With patch 0018 the first frame or two of a flick were reported at the start scale and the
following ones at the motion scale: 0.2 0.6 0.9 0.5 0.6 0.7 mm per report, in all eight.
Patch 0019:
- the fingers of a gesture are lifted together (one whose grace has run out waits for the others that
  have gone since, for at most another grace period); whether a held contact coasts is decided when it
  disappears; the gesture's finger count follows the fingers up at once and down after 100 ms, so a
  finger that outlasts its partner keeps the scroll's scale for as long as libinput keeps the scroll;
- the start scale applies in full up to 20 mm/s; above that the reported speed stays what it was at
  20 mm/s until the motion scale has caught up. A first version faded the scale linearly between 20
  and 60 mm/s, which cannot be monotonic (the reported speed fell by 13 % and 36 % from one frame to the
  next in the test of an accelerating flick).
Checks. Direct test: fingers that leave 8, 16 and 24 ms apart are lifted in the same frame with no frame
in which a held one stands still; one that leaves 56 ms early leaves the other at 0.44 to 0.46 mm per
mm-frame and coasting when it goes; after 300 ms alone it is a pointer finger (1.00, no coasting); two
and three fingers accelerating from rest are never reported slower than the frame before (0 % and 3 %).
Simulated on the recording: 16 of 16 fingers lifted together and none after a still report (before:
0 of 16 together, 8 after one); the starts read 0.1 0.3 0.4 0.5 0.6 0.7; the slow scrolls of the other
phase are recognisable 16 ms later than with 0018, at 16 to 24 mm/s; one-finger phases and the palm
recording unchanged; touch state consistent.
Not looked at, for lack of data: three-finger flicks (there is no recording of any), and what libinput
does with the uneven start, where one finger moves alone for up to 32 ms (pointer motion first), and
with three fingers perhaps a scroll before the third is down, which libinput would then keep for
100 ms. `tools/capture-feel.py flick` records flicks as they come and with care, and libinput's own
events next to them when libinput-utils is installed.

User, after installing that: ran `tools/capture-feel.py flick` with libinput-utils installed (20 natural
and 7 careful two-finger flicks, 23 natural and 9 careful three-finger swipes, 4 slow starts; libinput's
events of the virtual touchpad next to the raw frames).

What libinput made of the natural ones (`liflick.py` lines its events up with each touch episode):
- 17 of 20 scrolls and 16 of 23 swipes are clean: scroll or swipe from the first event, ended right
  after the last motion. An uneven start does no harm: the fingers came down up to 32 ms apart and
  libinput still began every swipe as a swipe (in its UNKNOWN and POINTER_MOTION states a change of the
  finger count takes effect at once); twice the pointer moved by a few units before a scroll.
- 2 scrolls and 6 swipes ended 39 to 72 ms after their last motion. In all eight the fingers left more
  than a grace period apart (32 to 80 ms), and the last finger was not resting: raw speeds of 110 to
  430 mm/s to the end, with a fading signal, a finger that drags on as the hand leaves.
So the last patch was built on a wrong reading. libinput does not carry on with the fingers that
remain while a finger-count change is pending: `tp_gesture_post_events` returns before posting anything
("Don't send events when we're unsure in which mode we are"). The gesture falls silent for up to 100 ms
or until all fingers are up, and ends late. For a swipe GNOME Shell judges the end by the velocity of
the last 150 ms. The simulator agrees one to one: the gestures in which the daemon (patch 0019 as
installed) lifts the fingers in separate reports are those eight.

Patch 0019, second version: a finger of a gesture that has gone is kept while the gesture is in flight
(another finger of it on the pad at 60 mm/s or more) and while others that went after it are within
their grace period, for at most 150 ms; all are lifted in one report. Meanwhile it moves by what was
reported for the fingers that are still there, and continues at their speed afterwards (its own last
velocity was that of a faster moment). Distances between the first and the last finger leaving, from
the raw frames: two fingers 0 to 32 ms, three fingers 0 to 80 ms natural and 0 to 48 ms careful.
Checks: direct test (three fingers at 300 mm/s, one gone 80 ms and one 64 ms before the last: never
fewer than three reported, the kept fingers' steps equal the real one's, all lifted 32 ms after the
last went; a finger that leaves while two swipe on is kept 144 ms; one that leaves a slow scroll
24 ms). Simulated on the flick recording: fingers lifted in one report in 20 of 20 natural scrolls
(18 before) and 23 of 23 natural swipes (17 before), 9 of 9 careful swipes (7 before); the Dec 4 and
palm recordings as before; touch state consistent in all three.
Left as it is: the one slow three-finger start in which libinput's log shows a step in speed, where
the start scale of 2 hands over to the swipe scale of 0.6 after 2 mm of travel.
Not known until the next recording: whether libinput now ends those eight right after their last
motion. The simulator says the finger count no longer changes, which is what silenced it.

## 2026-12-11 evening: the speaker volume slider is on the wrong curve

User: "I suspect the volume range is set to the wrong taper, because anything under half-way is too
quiet/silent."

He is right, and the tuning file says so itself. The sink's volume reaches the plugin as PipeWire
means it, the cube of the slider's position: -18 dB half way, -36 dB at a quarter, -60 dB at a tenth.
Microsoft's volume-dependent stages (low shelf, notch, high shelf, compressor) have ten sets each, 2.5 or
2.75 dB apart, down to -22.5 and -24.75 dB: the tuning expects the useful range of the slider within
the top 25 dB. On PipeWire's curve that is the top fifth of the slider (above 39 %).
The curve of Windows is not published ("the curve hasn't exposed to users and the shape of the curve
might change", Microsoft Q&A), but it has been read out: a table from IAudioEndpointVolume on Windows 10
(software volume, range -96 dB) gives -1.60 dB at 90 %, -5.41 at 70, -10.51 at 50, -20.40 at 25, -34.75 at
10, -48.28 at 4, and a Windows 11 machine with a range of -63.5 dB reports -10.30 dB at 50 %. That is
position^1.75 within 0.7 dB everywhere (the exponent that fits each point is 1.71 to 1.75). On it the
tuning's sets span the slider from 23 % up.
The old stock path hid this: its compressor added 13.7 dB to everything quiet, so the lower half of
the slider was loud enough. The plugin has no such make-up, on purpose.

Fix: a `Taper` control in the plugin. The slider's position is taken back out of the volume
(cube root) and raised to the taper, 1.75; 3 is PipeWire's curve again. The volume-dependent stages
follow the resulting gain, as they did before. `audio/install.sh` writes it to the tuning file, keeps a
value that was changed there, and on the run that changes the curve moves the slider so that the
loudness stays what it was (76 % becomes 62 %, 50 % becomes 30 %), saying so. A first installation
starts at 17 %, the -27 dB that 35 % used to be. `audio/measure.py` converts its levels with the
installed taper.
Checks: new section 6 of `check.py` (the gain at 90, 70, 50, 25, 10 and 4 % of the slider is that of
position^1.75 within 0.05 dB and within 1 dB of the Windows table; taper 3 leaves the volume alone);
58 checks pass, the other 51 unchanged because the harness runs them at taper 3. The installer's part
on copies: default for a tuning file without the control, a changed value kept, the slider conversion.
Nothing was installed or played by me.
Not known: the volume range and curve of this laptop's own endpoint under Windows 11.
On the machine (user, after `./audio/install.sh`): "Much better".

## 2026-12-11 afternoon: a window for all settings (`sl7-settings`); iptsd applies its whole configuration while it runs

Request: "a gui app for all of the adjustable settings and controls that are a part of this project so I
have easy access to them all. What's the best way to go about it?"

What is adjustable, and where it lived: 30 keys of the iptsd configuration (root's file, restart of the
daemon to apply, except the three click keys), 5 controls of the speaker plugin (the user's graph file,
`pw-cli` for the running filter), 8 values of the camera tuning (root's file in /usr/share). A window on
top of that as it was would have needed root for two of the three, and every touchpad change would have
taken the pad away for a second or two. A setting for how the pad feels is judged with a finger on the
pad, so that was the part to fix first.

iptsd, patch 0020: the whole configuration is taken over when a file changes, not only ClickForce,
ClickAdaptive and HapticIntensity.
- `TouchDevice::configure()` holds what the constructor read; contacts on the pad stay where they are
  reported (the motion scales work on the motion of a frame; the per-contact filters get the new
  parameters and keep their state).
- Contact detection needs a new finder, HysteresisMm a new input device (libinput reads the fuzz when the
  device appears). Both wait for a frame without a contact, or happen at once when the last frame had none.
- The files are looked at before the first frame after a pause, no longer after it: a change made with
  nothing on the pad holds for the whole next touch.
- The device is only told about the click when the click settings changed, and while frames come in the
  plain thresholds are not sent ahead of the adaptive ones. Otherwise every reload would have sent
  thresholds without the held-click rule for a frame: a slider is dragged with the button held.
Checked: `iptsd-replay` prints the same for the three recordings as the build before (26659, 24108 and
8848 lines); the 23 cases of `touchunit` pass; `reconfig` (8 cases, new): a device configured to B before
the first touch, or between two touches, emits the same 22062 events as one made with B; the scroll
scale changed during a scroll moves nothing; filter settings changed under a finger at 30 mm/s give steps
of 0.125 to 0.263 mm for the finger's 0.24, none backwards; `livereload` (9 cases, new): runner and daemon
on the Dec 4 recording with a stand-in for uinput and IPTSD_CONFIG_FILE rewritten at chosen frames: a
tuning value applied 34 frames later and nothing else; HysteresisMm applied at once and the device made
again 638 frames later at the first frame without a contact; ActivationThreshold likewise for the finder;
a change before a 320 ms pause applied before the next frame is processed; a broken file changes nothing
and warns once; of 8 reloads only the two click changes tell the device anything; HysteresisMm changed and
changed back makes no device. All 20 patches apply and build from scratch (`iptsd/build.sh`).
Test sources: `~/.cache/sl7-re/scripts/{reconfig,livereload,touchunit}.cpp`, built by `unit.sh`.

The window, `gui/`: Python with GTK 4 and libadwaita, both already on the machine (PyGObject 3.58,
GTK 4.24, libadwaita 1.10), so no new dependency and nothing to build.
- `schema.py` is one table of every setting: key, title, explanation, range, step, unit, how it is shown.
  The window and the tests are generated from it. Its fallback defaults are compared with iptsd's
  `config.hpp` by a test, its key list with the shipped configuration (30 of 30).
- `touchpad.py` writes `/etc/iptsd.d/99-zz-touchpad-settings.conf`, the file `sl7-touchpad` already had.
  It only holds what differs from the other files; a value put back to the default leaves it. Lines it
  does not know are kept. `tools/sl7-touchpad` used to rewrite the file with its three keys only and would
  have deleted the window's values: it keeps everything else now.
- `speakers.py` rewrites one value in the graph file (comment and layout kept, `audio/install.sh` still
  finds it) and sends it to the running filter from a thread. Changing the volume curve moves the sink's
  volume so that position^taper stays the same, and takes the quieter of the two steps first: 1.75 to 3
  at 40 % sets the curve and then goes to 59 %; back, the slider goes down first.
- `camera.py` changes single values of the tuning in place and notes each at the end of the file with
  the value it replaced (`# sl7-settings: Agc.exposureValue = -0.2 (default -0.5)`), in front of the
  document's end mark. That note is what makes a reset possible and what lets `install.sh libcamera`
  carry a change into a newer tuning (`install_tuning`, `sl7-settings --keep-camera`): changed values
  stay, unchanged ones follow the repository, a change that equals the new default stops being one.
  A text that PyYAML cannot read, or reads differently, is not written. Reset gives the repository's
  file back byte for byte.
- When the camera reads the tuning: `SoftwareIsp`'s constructor, which runs when the pipeline handler
  matches, so once per libcamera process. `wireplumber` has libcamera mapped here and `pipewire` has
  not, so for desktop applications it is WirePlumber's start. The page offers that restart after a
  change. (The README said "close and reopen the camera application"; that holds for `cam`, not for
  applications behind PipeWire. From the source, not tried: I did not open the camera.)
- Root is asked nowhere. `sudo ./install.sh gui` installs to /usr/local (launcher, package, desktop entry,
  icon) and makes the camera tuning writable for the administrators' group, as the touchpad's file is.
- Sliders and number fields take scroll events for themselves in GTK, so two-finger scrolling a settings
  page changes whatever passes under the pointer. Their scroll controllers are switched off (not the
  scrollbars', which are ranges too: the first version caught those).
- Ranges stop where the pad would stop being usable for putting the value back: activation threshold 12
  to 48, peak suppression factor from 0.1 (it multiplies the neighbours; 0 would leave single cells).
- The files are watched: `sl7-touchpad click firm` in a terminal shows up in the open window.
Checked without a screen: `gui/tests/test_model.py`, 33 checks on copies in a temporary directory
(defaults, sections, constraints, unknown lines kept, both tools on one file, in-place shrinking,
read-only files reported, one-line diffs of the graph, loudness kept across the curve, YAML structure
equal but for the changed scalars, carry-over into a newer tuning). `gui/tests/smoke.py`, 15 checks: the
real window on GTK's Broadway backend, driven through its own widgets, with pictures of every page that I
looked at (Broadway without a browser does not always lay out or paint, so the pictures are drawn from the
widgets directly). The window on this machine's real files, touching nothing: it shows 110 g, adaptive,
feedback 75, the speaker and camera values as installed, the banner that the installed iptsd only applies
the click settings, the banner that the camera tuning is not writable yet, and the 20 lines of
`install.sh status`; the three files had the same checksums afterwards. The installer's part in a
throwaway prefix: the files land, the launcher starts from there, a tuning with two changed values is
reinstalled with both kept and the rest equal to the repository's.
Not checked: the window on the real screen and under a finger (pictures only, light style); anything
sent to PipeWire or the pad by it (the tests run dry); patch 0020 on the pad; `sudo ./install.sh gui` and
`iptsd` themselves; the camera after a change; other distributions.
On the machine (Dec 11, 15:50, after the user ran `install.sh iptsd` and `install.sh gui`): the installed
iptsd is the build with patch 0020 and the installed window equals `gui/`; the camera tuning is writable
for wheel. The journal has 18 reloads from the window in one minute, each "Settings changed: applied":
ClickForce to 80 g and back to 110, HapticIntensity through 100, 0, 20, 100, 80, 75 to 80, then six
changes of tuning values that say nothing about the click, as intended. No warning or error from iptsd
since its start, and no touch device made again. The settings file holds what was left changed
(HapticIntensity = 80). The user asked for the commit after that; no verdict on the look was given.
Still not checked: a camera change with its restart, the volume curve moved from the window.

## 2026-12-16: firmware updates from Microsoft's driver pack through fwupd (`sl7-firmware`)

Start: a folder of fwupd archives made on another machine from the driver pack 26.114.42377.0, with a
staging script. Here its dry run showed two updates (System Aggregator 0x0b00678b to 0x0b012d8b, UEFI
0x12006a8f to 0x1200708f, the other nine components up to date) and fwupd 2.1.10 refused the first one:
"firmware or metadata signature missing or not trusted; set OnlyTrusted=false in /etc/fwupd/fwupd.conf".

Why: the archives hold the capsule and a `firmware.metainfo.xml` and nothing else. fwupd wants its own
signature file in the archive, made with a key in `/etc/pki/fwupd` (the two LVFS certificates here). The
pack has signatures, but of another kind: 119 Windows catalogs (`.cat`), one per driver package, signed
by "Microsoft Windows Hardware Compatibility Publisher". fwupd does not read catalogs, would not trust
that signer, and the metainfo is ours in any case, which no signature of Microsoft's can cover. So the
pack cannot make fwupd trust the archive, and the only way through fwupd is `OnlyTrusted=false`.
What the catalog is good for: `SurfaceSAM.cat` contains the SHA-256 and the SHA-1 of the capsule, so
"this is the file Microsoft's package lists" can be checked.

What fwupd 2.1.10 does, read in its source at that tag (through a helper that quoted the lines; not run):
- `fu_engine_check_trust` refuses when OnlyTrusted is set and the release lacks the trusted-payload or
  the trusted-metadata flag. The daemon calls it after the GUID match and the version check, so a
  machine without the device never gets that far, which is why the folder looked fine where it was made.
- OnlyTrusted is "intentionally NOT writable at runtime" through `fwupdmgr modify-config`. The daemon
  watches its configuration file and reloads it; its D-Bus property `OnlyTrusted` returns the same
  value the check reads (`busctl --system get-property org.freedesktop.fwupd / org.freedesktop.fwupd
  OnlyTrusted`, readable without root: "b true" here).
- A capsule whose first 16 bytes are the FMP capsule GUID (6dcbd5ed-...) is written to the ESP as it
  is; anything else that does not start with the ESRT GUID gets a made-up header in front. All 18
  capsules of the pack are FMP capsules (header 0x20 or 0x1c bytes, one payload, addressed to the ESRT
  GUID of their `.inf`), and the header's size field equals the file size.
- Staging writes `EFI/<os>/fw/fwupd-<guid>.cap`, the variable `fwupd-<guid>-<n>` under
  0abba7dc-e516-4167-bbf5-4d9d1c739416 and BootNext. A daemon restart before the reboot leaves them:
  the clean-up runs only when the boot time in the history differs from the current one ("service
  restarted, but no reboot has taken place"). Several capsules may wait for one reboot unless the
  hardware has the `no-coalesce` flag.
- The ESRT devices have the version format "number" (fwupd shows 184575883), and a bare number as the
  release version fails here with "->convert_version not implemented" (seen with `fwupdmgr
  get-details`). A dotted string is taken as it stands, so the metainfo says `<number>.0`. fwupd then
  still refuses a lower number; an equal one it would take, so "newer than installed" is this
  program's own comparison of the raw ESRT numbers.
- Without the charger fwupd marks every capsule device `updatable-hidden` with the problem
  `require-ac-power` (seen: the charger was unplugged in the middle of this).

`firmware/sl7-firmware` (Python, standard library; needs `7z`, `fwupdtool`, `fwupdmgr`):
- The pack is read directly. An `.msi` is a compound file with database tables and cabinets; the
  program reads the container, the string table and the tables File, Component, Directory and Media
  itself, so it knows every file's name and directory, and uses 7-Zip only to take files out of the
  cabinets (LZX), where they are stored under their File keys. First all `.inf` files (119), then the
  capsules and catalogs the firmware ones name.
- A firmware package is an `.inf` with FirmwareId, FirmwareVersion and FirmwareFilename in one AddReg
  section; `SurfaceUEFI.inf` has two (two board variants). `SurfaceNullCapsule.inf` only names
  components (no file) and is passed over. Name from the model line with `UEFI\RES_{guid}`, date and
  dotted version from DriverVer.
- A capsule is used only if it is addressed to the GUID of its `.inf` and its digest is in the
  package's catalog. Otherwise it is left out and `check` says why.
- One archive per capsule with `fwupdtool build-cabinet`, in `~/.cache/sl7-firmware/<pack>/` with a
  manifest; made once per pack (11 s), found again by the pack's SHA-256 (0.6 s). Under sudo the
  unpacking runs as the user who called sudo: the pack is a download, and 7-Zip has no business
  reading one as root.
- `check`: ESRT (root) or fwupd's device list (anyone) against the manifest; `stage`: the same, then
  the warning, the question, and for each newer capsule `fwupdmgr local-install --no-reboot-check`.
- The switch. Before `fwupd.conf` is touched, a note and a root-only copy of the file go to
  `/var/lib/sl7-firmware`. The file is replaced in one step (new file with the old one's owner, mode
  and SELinux label, renamed over it), so fwupd and a power cut see one version or the other. Then the
  running fwupd is asked until it reports the check as off; if it has not followed after 4 s it is
  restarted. Signals (INT, TERM, HUP) during staging end in the same `finally` as everything else, and
  are held off while the file is put back. Putting back: the copy, if the file is still what we wrote;
  otherwise only our line is undone. Then fwupd is asked until it reports the check as on. A note that
  is still there at the next start means a run was cut off: root puts it back first, a user is told.
  An `OnlyTrusted=false` that was there before is the administrator's and stays.
- What counts as staged is the EFI variable, looked at after the check is back on, not fwupdmgr's
  exit status.

Checked:
- The 18 archives against the folder made by hand on the other machine: same GUIDs, ESRT versions,
  capsule SHA-256, dates, driver versions and names, 18 of 18.
- `fwupdmgr get-details` (no root) on the archives in the cache: System Aggregator and UEFI `_1` each
  match their device with no error and release 184626571.0 and 302018703.0; UEFI `_0` has no device
  here.
- `check` and `status` on this machine without root: 11 components, two updates, and "fwupd will not
  stage it now: the charger is not connected" after the charger was unplugged.
- `firmware/tests/check.py`, 125 checks with the pack: the parsers; a truncated pack and a file that
  is no `.msi` (messages, no traceback; the first run of this found a traceback); and whole runs
  against a stand-in for fwupd and the machine: both kinds of daemon (follows its file, needs a
  restart), a refusal, a daemon that does not follow, fwupd that cannot be asked, the administrator's
  own setting, a file edited meanwhile, a file that cannot be put back, the three signals, signals
  during the way back, SIGKILL followed by `status`, `check`, `restore` or `stage`, the lost copy, two
  runs at once, no charger, an archive changed after it was built, fwupd saying yes with nothing
  staged, a restart that drops what was staged, `--only`.
- Whether those checks would notice: the program broken in 20 places, one at a time (the file not put
  back, signals not caught, a daemon that does not follow ignored, the mode of fwupd.conf lost, the
  lock, the question skipped, a capsule for another component accepted, ...): the checks failed for
  all 20. The first pass let four through; the checks for those were added.
Not checked, because it needs root, the charger and a reboot, which are the user's: `stage` on the real
fwupd (the step from sudo down to the user for unpacking, the real daemon following its file, the two
capsules being taken), and the flash itself. Nothing was staged or flashed by me, and
`/etc/fwupd/fwupd.conf` was not touched. Other packs and other Surface models: none tried.
The folder made on the other machine (`~/SurfaceLaptop7-Intel-firmware-26.114.42377.0`) is left as it is.

## 2026-12-16 later: the first real updates; fwupd wants the bare number; the touch firmware offered again

On the machine (the user ran it; from fwupd's history and the journal): `stage` at 09:45 staged the System
Aggregator and UEFI capsules, the reboot flashed both (BIOS 18.112.143, System Aggregator 0x0b012d8b). The
`check` after that reboot offered a third one, Surface Touch 6.8.3.15 (e4f2414d-..., 0x0608030f), which was
staged at 09:52 and flashed at the next reboot. Now all 11 components are up to date, fwupd's signature
check is on and nothing is staged.

The touch firmware was not newer: 0x0608030f is what the ESRT had for it before the first round. fwupd's
history has the device at version 0 when it was staged, so after the first flash the firmware reported
no version for it, and against 0 the pack's capsule counted as an update. The touchscreen itself
(MSHW0554, 04F3:4384) was found by the kernel in that boot as in every other. After the second flash the
ESRT says 0x0608030f again.
Not known: which of the two updates did it (both were flashed in one reboot; UEFI builds the table), and
whether the firmware drops the number on purpose so that the capsule is sent again or lost its record of
it. There is one observation. The number is the firmware's own and nothing on the Linux side writes it;
the EFI variables visible from here have nothing for it (the only Surface or capsule names are
`SurfaceSmbiosType03SkuNumber` and `CapsuleMax`). So there is nothing to repair from here: sending the
capsule again is what puts the number back. The next UEFI update will show whether it happens every time.

fwupd's history marks all three updates as failed: "failed to run update on reboot: expected 184626571.0
and got 184626571" (and the same for 302018703 and 101188367). The firmware took them; the label is from
the `.0` this program put behind the version, and the conclusion in the entry above that a bare number
does not work was wrong:
- "->convert_version not implemented" came from `fwupdmgr get-details`. That command loads the release
  against a generic copy of the device (`fu_engine_get_result_from_component`: `fu_device_new` and
  `fu_device_incorporate`), which has no conversion. Installing uses the real capsule device, whose
  `convert_version` is `fu_version_from_uint32(raw, format)`: for the format "number" the decimal number.
- After the reboot fwupd compares the device's version with the release version of its history
  (`fu_version_compare(...) == 0`). "184626571" against "184626571.0" is not equal; hence "failed".
- A way to see what the install path does without installing: as a normal user and with OnlyTrusted on,
  `fwupdmgr local-install` loads the release and checks the version before it gets to the signature (and
  before polkit). The System Aggregator archive with the bare number: "Specified firmware is already
  installed '184626571'". The same with `.0`: it passes the version check and stops at the signature.
  So with `.0` fwupd would also have taken the installed version as an upgrade; only this program's own
  comparison stood in the way.
Changed: the metainfo carries the bare decimal number; the format of the archives is 2, so the cached
ones were rebuilt. Checked on the real fwupd with that probe, all 18 archives: the 11 for this machine
are "already installed" with the number fwupd shows for the device (11650497, 65784, 119734533,
33554433, 184626571, 2147552516, 2703295242, 33557249, 101188367, 117572609, 302018703), the other 7 "No
supported devices found"; nothing was staged by it. `firmware/tests/check.py` with the pack: 126 checks.
Not checked: an update through the new archives (there is none to make), so the history line of a real
update is still to be seen. The three entries in fwupd's history keep their label.

## 2026-12-17: iptsd comes from a fork of our own; Alex Lentz's four commits checked and replaced

The patch directory had outgrown itself: 20 patches, +3,212/-152 lines in 27 files, on a base of about 11,200
lines of C++. `build.sh` cloned alex-lentz/iptsd at build time, a repository we do not control, whose master
has not moved since 2026-07-16 and which GitHub does not list as a fork of linux-surface/iptsd (no pull
request can go upstream from it). linux-surface had moved on to v3.1.1 (2026-10-18: ten commits of linter
fixes, meson warnings, new wraps, CI). `sl7-settings` and `sl7-touchpad` depend on what only the patches
provide.

Now: https://github.com/floopflop/iptsd, a GitHub fork of linux-surface/iptsd. Its `master` is upstream's;
the work is on branch `sl7`, 22 commits on upstream 9c7a554, and `iptsd/build.sh` builds the commit it names
(0e17523). `iptsd/patches/` is gone from this repository.

First the 20 patches were put on upstream master with Alex's four code commits below them (three conflicts,
all against upstream's formatting pass; old tree to new, file by file, is exactly upstream's own change).
Then his commits were looked at one by one, on the three recordings in `captures/` (feel, flick, palm):
- Click (0x94 report, bit 1 of byte 2, to `on_button`; and a route for a HID button report of its own). The
  0x94 bit equals the `pressed` byte of the 0x96 block, which patch 13 parses, in all 29,808 frames (83
  transitions). The other route matches report 128, the Mouse collection of the descriptor: the firmware's
  mouse mode. In 29,809 reads with iptsd running it never arrived.
- Sleep hook (`udevadm trigger --action=add` after resume) and `Restart=on-failure`. What brings the pad back
  after a suspend here is this repository's `iptsd-resume.service`, which restarts the instance that is still
  running; an add event does nothing to an active unit. 86 resumes since Dec 1 in the journal, no failed start,
  no restart by systemd.
- "changes": a ceiling of 0.15 (of the diagonal: 2.2 cm in one frame) on frame-to-frame matches in the tracker.
  Patches 03 and 16 had already rewritten the code around it. With the ceiling off, feel and flick give the
  same output; the palm recording differs in three palm phases, not for the better with the ceiling
  (palm-press: 8 touches and 6.8 mm of reported travel against 6 and 0.7 mm).
- Button debounce and a palm check on the button. `ButtonDebounceMs = 0` gives the same output on all three
  recordings: the shortest gap between two button transitions is 152 ms (the firmware has its own hysteresis,
  110/55 g). The palm check only acts with `DisableOnPalm`, which nothing here sets.

Decision (the user): rebuild the branch without his commits and do it ourselves.
- The click: a first commit of our own, report type `ForceButton = 0x96`, `parse_force_button`, the button
  to `on_button`. Upstream alone reports no press on the recordings; upstream with that commit reports the
  5 of the feel and the 37 of the palm recording. Patch 13 adds `on_click` in the same function.
- Resume: a second commit puts `iptsd-resume.service` into iptsd, installed enabled (links in the four
  `*.target.wants` directories, which takes meson 0.61), with `Restart=on-failure` in `iptsd@.service`.
  No sleep hook.
- Gone: the 0x94 hook, the button-report route, the debounce (`ButtonDebounceMs` is no setting any more: out
  of the shipped configuration and of `sl7-settings`), the palm check on the button.
- Kept: the tracker's ceiling, which arrives with our tracker commit now and is credited to him there. Taking
  it out changes what happens under a palm, and that is for the pad to decide.
The 20 patches were not replayed by hand: each old commit's tree was taken as it was, his code taken out of
it by the same edits each time, and the result committed with the old message and date. The branch ends at
exactly the tree that the same edits make of the old tip.

Checks, all without the pad: each of the 22 commits builds. The tip against the old patched tree: `iptsd-replay`
and the daemon's touch output (touchsim) byte for byte the same on all three recordings; touchunit, reconfig
(without its two debounce lines) and livereload pass with the same output. `build.sh` from nothing and on a
copy of the old source tree (origin alex-lentz: it is pointed at the fork) both build 0e17523, and that binary
replays the same.

This repository, on branch `iptsd-fork-testing`: `build.sh` as above; `install.sh iptsd` no longer installs
its own `/etc/systemd/system/iptsd-resume.service` (it would hide the unit that iptsd brings) and removes
that copy and the old sleep hook `/usr/lib/systemd/system-sleep/iptsd` where an earlier install left them;
`status` says whether `suspend.target` wants `iptsd-resume.service`; `uninstall.sh` and `tools/report.sh`
follow.

Not yet on a pad: the click from 0x96, a suspend and resume with the unit that iptsd installs, the button
without the debounce. Going back: `git checkout main` and `sudo ./install.sh iptsd` (the checkout makes
`build.sh` and the patches newer than the binary, so it rebuilds). Where `iptsd/src` was first cloned by this
branch it holds only the fork, which does not have the old base commit: delete `iptsd/src` before that.

## 2026-12-18: the fork on the pad; `main` builds from it

On the machine (the user ran it, 09:34): `git checkout iptsd-fork-testing`, `sudo ./install.sh iptsd`,
`sudo ./install.sh gui`. This is the upgrade path, on a machine with the old install: `build.sh` found the
source tree that was cloned from alex-lentz/iptsd, pointed it at the fork and built 0e17523; the installer
took `/etc/systemd/system/iptsd-resume.service` with its links and the sleep hook
`/usr/lib/systemd/system-sleep/iptsd` away. Afterwards the unit comes from `/usr/lib/systemd/system` with its
four `*.target.wants` links, the installed configuration has no `ButtonDebounceMs`, and `status` says
"touchpad after resume: iptsd is restarted (iptsd-resume.service)".

The user, about ten minutes later: "Everything on the touchpad seems to work." That covers the click, which
now comes from the 0x96 report alone, and the button without the debounce, for as long as that was.

Resume with the unit that iptsd installs, twice that morning (09:36:29 and 09:38:29): `iptsd-resume.service`
starts once `suspend.target` is reached, after the user session is thawed, stops and starts
`iptsd@dev-hidraw3.service` and is finished 0.18 and 0.17 s later; the new daemon says "Running in Touchpad
mode", and at the first touch after the first resume "The firmware reports click thresholds of 110 g (press)
and 55 g (release)".

Then (the user: merge and push) `main` was moved forward to the branch, 95e3bc2 to dbec3ba, and the branch
`iptsd-fork-testing` was removed here and on GitHub. Where a source tree was first cloned from the fork, going
back to a commit before dbec3ba needs `iptsd/src` deleted first: the fork does not have the old base commit.

Still open from the entry of 2026-12-17: the tracker's ceiling of 0.15 (out or in is for the pad to decide,
under a palm), and the test programs in `~/.cache/sl7-re/scripts` (reconfig.cpp sets the debounce that is gone;
simrun.sh and unit.sh name spdlog 1.15.3, the fork's wrap is 1.17.0).

## 2026-12-18: a suspend by command that woke after 7 s, a lid opening that was slow to show a picture; not the touchpad

Both seen by the user during the test above, minutes after the new iptsd was installed, hence the question.

`systemctl suspend` at 09:36:20 with the lid open: suspend entry 09:36:22, exit 09:36:29.
`/var/log/sl7-suspend.log`: `slept=7s s0ix=4s`, irq 14 (the GPIO controller INTC105D), `fired=BAT1+1`: the
battery, through the embedded controller's wake signal, and no other source. That is the wake of "Sleep is
not quiet" in the README. With the lid closed logind puts the laptop back to sleep 25 s later; with the lid
open nothing does. The same short wakes with the old daemon: 2026-11-20 08:21 (14 s, `BAT1+2`) and 2026-12-13
15:24 (8 s, `BAT1+2`). It was the first suspend asked for with `systemctl` in the journal since Nov 1; the
eight other requests by a client came from GNOME's power daemon (gsd-power).

Lid closed at 09:36:59, suspend entry 09:37:00, lid opened and back at 09:38:29; the user: "it took quite a
while to get output". `slept=89s s0ix=86s`: all but 3 s of the cycle in deep idle (over the 65 resumes in
the log where the lid fired, that difference is 1 to 19 s, median 6). "PM: resume devices took 0.846 seconds",
the user session thawed 0.1 s after "PM: suspend exit", the password was accepted 6 s after that. So the wait
was before the machine woke, not while it resumed. `fired=BAT1+1,gpe2E+1,PNP0C0D:00+1,sci+1,gpio-keys.4.auto+1`,
and logind has "Power key pressed short" next to "Lid opened": the power button fired in this cycle, as in 1
of those 65 resumes. That fits a lid opening that did not wake the machine and a press of the button that
did, but the log has no order for the two (the journal's times are those of the thaw), and the user did not
say whether the button was pressed.

Nothing of iptsd runs on the way into sleep, and nothing of it is in the path of a wake: its unit starts after
the session is thawed. Not known: why the lid did not wake the machine at once this time, if that is what
happened.

## 2026-12-18 later: the tracker's ceiling as a setting (`RepositionCeiling`); its unit is not the diagonal

For the question left open on 2026-12-17 (ceiling in or out), the pad has to be asked, and a constant cannot
be tried. So it is a setting now: `[Contacts] RepositionCeiling`, iptsd's own value 0.15, `0` switches the
ceiling off. Fork commit db90f7d on `sl7`, which `iptsd/build.sh` names; the commit is not on GitHub yet (the
build tree has it from a fetch out of the local clone `~/iptsd`). `sl7-settings` has it as the last row of
"Contact detection": "Farthest step between frames", 0 to 0.5.

A correction on the way. The ceiling is not "0.15 of the diagonal: 2.2 cm in one frame", as the entry of
2026-12-17 and the fork's commit 6b57dcc say. The contact finder normalizes a position by the width (x) and
the height (y) of the surface, and the tracker measures between such positions: 0.15 is 15 % of the width
for a move to the side and 15 % of the height for one up or down, 18 and 12 mm on this pad (12 x 8 cm).
The new commit's message and the comment in the tracker's configuration say so.

In the daemon: the value goes into the contact finder's configuration, off is the largest finite number (not
infinity, which the tracker uses to mark the pairs that are taken or out of reach), and a change counts as a
change of the finder, so it is applied while the daemon runs, with a new finder once nothing touches the pad.

Checks without the pad, the daemon's touch output over the three recordings: unset and at 0.15, byte for byte
what it was; at 0, byte for byte the output of yesterday's build with the ceiling taken out. Changed from 0.15
to 0 at frame 500 of the palm recording: "Settings changed: applied", and against a run with the same reload
and the ceiling kept (0.149999) the output differs in the same ten stretches, 961 lines, in which the two fixed
settings differ; palm-press 6 touches and 0.7 mm of travel as with the ceiling off from the start.
Seen on the way, not looked into: a reload that replaces the finder changes the output by itself, against
no reload 1,895 lines in eleven stretches of the palm recording, the first three seconds after the reload
(palm-rest 14 touches and 4.7 mm against 15 and 5.1). The new finder starts from nothing; which part of its
state does it is open. Comparisons of a live change have to be between two runs with the same reload.
`gui/tests/test_model.py` and `gui/tests/smoke.py` pass; the row is in the picture of the touchpad page.
With the debounce gone, the expander "Pointer details" no longer says "and the button".

Not on the pad yet (`sudo ./install.sh iptsd`, `sudo ./install.sh gui`). What it is for: with 0 and with
0.15, a palm that rests and one that presses while a finger points (the recording says 0 is no worse), and
what no recording has, two fingers tapping in turn so fast that one lands in the frame in which the other
leaves.

## 2026-12-18 late morning: the ceiling setting on the pad; a first capture in which it does nothing; two more phases for `capture-feel.py`

The user installed it (10:14 `sudo ./install.sh iptsd`, 10:17 `gui`), tried the row in `sl7-settings` (the
journal has "Settings changed: applied" from 10:20 on), left it at 0, the ceiling off, and recorded:
`sudo tools/capture-feel.py`, `captures/feel-20261218-102955.*`, the thirteen phases the tool had.

The daemon's touch output over that recording with the ceiling at 0.15 and at 0: the same, byte for byte,
53,237 events from 14,682 frames. Why: the fastest contact moves 0.081 from one frame to the next (6.5 mm up
or down, a scroll flick), 54 % of the ceiling. And a contact appears more than 0.15 away from one that has
gone 41 times, but never sooner than 128 ms later (the fingers coming back for the next flick), and never
within 50 ms; the ceiling is about the next frame, 8 ms. The taps phase is 6 taps with one finger. What the
virtual touchpad sent during the recording has no move larger than 4.2 mm between two reports, and libinput
said nothing about a jump.

So the session never asks for what the ceiling is for. `tools/capture-feel.py` gets two phases at the end of
its default session, which is 15 phases and about four minutes now:
- `taps-alternate`, 10 s: two fingers far apart, one of each hand, tapping in turn as fast as they can.
- `palm`, 14 s: the heel of the hand resting where it lands while typing, a finger moving the pointer, the
  palm leaned on, lifted and put back now and then.

## 2026-12-18 late morning, second capture: two fingers tapping in turn; without the ceiling one touch that jumps 77 mm; the ceiling stays

`captures/feel-20261218-103830.*`, the fifteen phases, again recorded with the ceiling off.

`taps-alternate`: 72 contacts in 10 s. From the last frame of one finger to the first frame of the other it is
36 ms in the median; in 19 of the 70 hand-overs it is three frames or less, in 5 the very next frame. Those 5
are the case: one contact in the frame before, one in this frame, 76 to 77 mm to the side and 14 to 17 mm up
or down.

The daemon's touch output for that phase:

| | ceiling 0.15 | ceiling 0 | what the virtual touchpad sent (0) |
|---|---|---|---|
| touches | 72 | 67 | 67 |
| shorter than 180 ms | 71 | 61 | 61 |
| travel reported | 24.6 mm | 414.3 mm | 414.6 mm |
| largest move between two reports | 0.4 mm | 77.9 mm | 77.9 mm |
| moves over 10 mm | 0 | 5 | 5 |

Without the ceiling each of the five is the first finger moving across the pad in one frame, and the two taps
are one touch that lasts too long to be a tap: five touches fewer, ten taps fewer. With it they are two
touches. The simulation with 0 is what the pad really did. The journal has no message of libinput about a
jump in those minutes; whether the pointer jumped on the screen was not noted.
The two settings differ in three stretches of the recording, 434 lines, all in this phase; everything else is
the same byte for byte.

`palm`: the touch output is the same with and without the ceiling (25 touches, 700.8 mm, no move over
3.7 mm). Among the contacts it is not: four times, in frames with two contacts, one keeps its identity over
44 to 92 mm with the ceiling off. None of that reaches the touches that are reported.

How near real motion comes to the ceiling in this recording: a scroll flick 0.104 (8.3 mm up or down in a
frame, 69 % of it; 54 % in the first capture), a contact under the palm 0.133.

Decision (the user): the ceiling goes back to 0.15. `RepositionCeiling` is out of
`/etc/iptsd.d/99-zz-touchpad-settings.conf` again, written the way the window writes it (a value that is the
default is not kept), and iptsd took it over at the next touch (10:49:40, "Settings changed: applied"): its
own 0.15 applies.

What is left against the ceiling is one phase of one recording, palm-press on 2026-12-11 (6.8 mm of reported
travel with it, 0.7 mm without), whose cause was not traced. Not recorded, only reckoned: the ceiling is 18 mm
to the side, so two fingers side by side that are closer than that are not told apart by it; and it is 12 mm
up or down, which a flick 1.4 times as fast as the fastest one here would reach.

## 2026-12-18 afternoon: the speaker tuning's numbers are in the repository; installing the speakers downloads nothing

Until now `./install.sh audio` downloaded Microsoft's driver pack, 0.9 GB, for one file of 107 KB in it
(`SurfaceAPO_<subsystem>.json`), out of which `gen-tuning.py` made a header of 8 KB that was thrown away
with the cache. What was wrong with that, apart from the size: `fetch-tuning.py` takes the newest pack on
Microsoft's page and nothing compares it with anything, so a later pack with another tuning would have been
built and installed without a word (`tests/check.py` checks the plugin against whatever JSON arrived); and
the pack we tuned and measured with existed here in one copy, in `~/.cache`.

Decision (the user): the header goes into the repository. Not Microsoft's file: the numbers the plugin
needs from it, in the form it is compiled with, like the click thresholds of 2026-12-11. They are
Microsoft's and the README says so ("not ours to license").

- `audio/tuning/SurfaceAPO_3072.h` and `SurfaceAPO_3074.h`, written by `gen-tuning.py` from the two JSON
  files of `SurfaceLaptop7withIntel_Win11_26100_26.114.42377.0.msi` (tunings "830_QUN_C V4.2" and
  "830_QUN_D V4.2").
  Each carries the SHA-256 of its JSON (`TUN_SOURCE_SHA256`): 3072 is `1876fddd...8af7a287`, 3074 is
  `7495d9a9...904b5a52`.
- `gen-tuning.py` reads its own headers back (`from_header`, `load`), so `--describe` and the tests work
  without the JSON. `--verify JSON HEADER` says whether the header is what that JSON gives: it writes the
  header again and compares the bytes, then reads the header back and compares the numbers with the JSON's.
  A header from another file is named as such by its hash.
- `audio/install.sh`: `build` takes `tuning/SurfaceAPO_<subsystem>.h` for the machine's audio subsystem,
  compiles with it and runs `tests/check.py` against it. curl and 7z are no longer asked for. A model
  without a header gets the old way: the pack from Microsoft, the JSON, a header in the cache.
- `tests/check.py` takes either form.

Checked here, with the real `build` of the installer in a cache of its own (nothing installed, the sound
server not touched):

| | checks | plugin (SHA-256) |
|---|---|---|
| with the header of the repository | 58 passed | `4027d052...6da5b0bd` |
| without a header, from the JSON | 58 passed | the same |
| the plugin that is installed (built 2026-12-11 from the JSON) | | the same |

The header differs from the one the installed plugin was built with in its comment and the hash line only.
`--verify` passes for both headers and fails, naming the two hashes, for 3072's header against 3074's JSON;
`--describe` prints the same from a header as from its JSON. A harness compiled with 3074's header passes
the 58 checks too. So there is nothing to install on this machine.
Not tried: a real download through the new `build` (the branch ran with a pack that was unpacked already).

## 2026-12-18 afternoon: a kernel whose sources kernel.org does not deliver is built from the cached sources of its series

How it was: DKMS runs `kernel/fetch-sources.sh` while a kernel package is installed. A new kernel has a new
tag, the cache (`/var/cache/surface-laptop-7-intel/<tag>`) served that exact tag only, and when kernel.org
did not answer the three tries of the tag check the script ended: no modules for that kernel, so no keyboard
at its first boot, until `surface-laptop-7-intel-dkms.service` had built them after the network came up.

What the cache says about how much a patch level matters to these 64 files:

| from | to | files that differ | lines |
|---|---|---|---|
| v7.2.13 | v7.2.15 | 0 | 0 |
| v7.3.3 | v7.3.9 | 3 | 5 |
| v7.3.8 | v7.3.9 | 0 | 0 |
| v7.2.15 | v7.3.3 | 3 | (another series) |

The five lines of 7.3: three in the node list of a Surface Pro in `surface_aggregator_registry.c` (two entries
out, one in; not the group this machine uses), one `ipu7_fw_isys_release()` added in `ipu7-isys.c`, one pointer
set to NULL in `soc_sdw_rt711.c`.

Now (`fetch-sources.sh`): when kernel.org does not answer the tag check, or the tag is there and a file does
not come, the kernel is built from another patch level of the same series that is in the cache: the newest one
at or below the kernel's, else the closest above it (`cached_neighbour`). Never another series, as before. A
tag asked for with `KERNEL_TAG` is not replaced. Without anything of the series in the cache it ends as before.

- It says so in three places: a WARNING in the build's output, a note `substituted/<kernel version>` in the
  cache ("v7.3.8 sources (kernel.org did not answer, 2026-12-18)"), and a line of `install.sh status` for every
  installed kernel that has such a note. The note goes when that kernel is built from its own tag again
  (`sudo ./install.sh kernel`). Nothing rebuilds by itself.
- The note is also written in the case that existed before, a tag that kernel.org does not have yet (404) and
  the step down to the previous patch level: that kernel's modules are from another patch level too.
- File fetches have timeouts now (`--connect-timeout 15 -m 30`). They had none: a connection that stalls would
  have held the kernel update and the cached sources would never have been reached.
- A fetched tree gets its name in the cache only when the copy is whole (`<tag>.new`, then renamed): other
  kernels may now be built from it.

Tested on copies of `kernel/` with a cache of their own and a stand-in `curl` (no connection; a tag check that
answers and files that do not come; a tag that answers 404):

| case | result |
|---|---|
| no connection, cache v7.3.8, kernel 7.3.9 | v7.3.8, note written; the tree is v7.3.8 with the fixes applied |
| then v7.3.9 in the cache | v7.3.9, the note is gone |
| no connection, cache v7.2.15 only | ends with exit 1, no sources |
| cache v7.3.3 and v7.3.6: kernels 7.3.5, 7.3.7, 7.3.2 | v7.3.3, v7.3.6, v7.3.3 |
| tag check answers, files do not come | "fetch failed", then v7.3.8, note with that reason |
| v7.3.10 answers 404, v7.3.9 cached | v7.3.9, note "kernel.org had no v7.3.10 yet" |
| v7.3.10 answers 404, then no connection, cache v7.3.8 | v7.3.8 |
| `KERNEL_TAG=v7.3.9`, no connection or files that do not come | ends with exit 1 |
| cache v7.3 for kernel 7.3.1; cache v7.3.3 for kernel 7.3.0 | v7.3; v7.3.3 |
| `v7.3.9.new`, `v7.3-rc5`, `v7.30.1`, `v7.2.15` in the cache | not taken; exit 1 unless a real 7.3 tree is there |
| the real cache as an ordinary user, kernel 7.3.10 | v7.3.9 (no note: the cache is root's) |

With the real things:

- The three installed kernels (7.3.6, 7.3.8, 7.3.9) from the real cache: the new script's tree and output are
  the old script's, byte for byte.
- An empty cache and the real kernel.org, kernel 7.3.9: 20 s, the 64 files are the ones in the real cache, no
  `.new` left, no note.
- The four modules for the running 7.3.9 kernel compile from v7.3.8 and from v7.3.3 sources with no connection
  (make exit 0, vermagic 7.3.9; the one warning, pahole's version, is there with v7.3.9 sources too). They were
  not loaded.

Not tested: the script under DKMS as root, and a real outage. DKMS runs its own copy in
`/usr/src/surface-laptop-7-intel-1.0`, which is the old script until `sudo ./install.sh kernel` has run.

## 2026-12-18 afternoon: a second review of the whole repository; twelve findings, all fixed

Request: "review the codebase for this project", then "Fix everything you found in the review". The review
(one pass over the repository at 1bea07d) gave twelve findings, all in code paths that run rarely: a failed
build, an interrupted run, another distribution, the next Fedora. Each fix below was checked against the
code as it was, so that the test shows the failure first.

1. **A package built on the previous Fedora counted as up to date** (`libcamera/fedora-rpm.sh`,
   `vte/fedora-rpm.sh`). "Already built" was `libcamera-0.7.2-$FREL.sl7.*`: the release tag was cut off, and
   Fedora's source release number is often the same on two releases. Now the name with this release's
   `%{?dist}` is looked for, and the same name is what a build has to produce. With stand-ins for dnf and
   rpm: on a pretended Fedora 46 with only the fc45 packages, before "up to date", now a build is asked
   for (exit 10 of `--check`); with the fc46 package there, up to date. For real: libcamera says up to
   date. (`vte --check` asks for a build, and did before: Fedora has moved to vte291 0.84.3, the patched
   one here is 0.84.1.)
2. **`install.sh kernel` took working modules away before it built** (line 163). dkms rebuilds a changed
   tree of the same version only after `dkms remove --all`, and a build that then fails left every kernel
   with the distribution's modules. Now the installed modules of every kernel are copied aside first
   (`save_modules`, from where `modinfo -n` finds them) and put back for each kernel that does not get new
   ones (`put_modules_back`), also from an EXIT trap when the script ends early, followed by a new
   initramfs. A kernel without headers, which is never rebuilt, used to lose its modules at every run and
   keeps them now. `uninstall.sh` removes such copies too. Sandbox with stand-ins for dkms, modinfo,
   depmod and dracut, three kernels, one without headers:

   | Case | Before | Now |
   |---|---|---|
   | every build works | no-headers kernel: no modules | it keeps its old ones |
   | the running kernel's build fails | running kernel: no modules | old ones back, new initramfs |
   | every build fails | no kernel has modules | all three have their old ones |
   | `dkms add` fails, script ends | no kernel has modules | all three have their old ones |
   | Ctrl-C in the second build | second and third: no modules | both have their old ones |

3. **An interrupted `sl7-firmware` prepare locked its cache directory** (`firmware/sl7-firmware`). The
   archives were built straight into the directory, the manifest came last and the work directory was
   removed in `finally`: after a failure or Ctrl-C at the second archive the directory held archives and
   nothing that marked them as this program's, and every later run refused it. Now everything is made in
   the work directory and moved in at the end, manifest last, and what was already moved is taken back
   when the move is interrupted. The rule "somebody's files are refused and left alone" is unchanged (a
   test of it exists, and my first idea, accepting a directory of .cab files, would have broken it); its
   message now says what to do with a directory an older version left. New checks: nine without a pack
   (`prepare_files`: failure and interrupt at an archive, errors while moving, at the manifest; with the
   old tool they fail), four with the real pack and a `fwupdtool` that fails or interrupts at the second
   archive. 124 checks without a pack, 139 with `SurfaceLaptop7withIntel_Win11_26100_26.114.42377.0.msi`.
4. **The settings window kept and wrote back stale touchpad values** (`gui/sl7_settings/touchpad.py`).
   "Changed elsewhere" compared the file with what the window last wrote, not with what it last read. So
   a file that `sl7-touchpad` changed and changed back looked unchanged with the values in between
   loaded, and before the first save every file looked changed, so that opening the Status page within
   150 ms of the first change reloaded the file over it. Now the bytes read in `load()` are what is
   compared. The Status page no longer loads a backend behind its page's back: it asks the pages
   (`reload_if_changed`), which refresh their widgets and never load while a change waits to be saved.
   Two new checks in `test_model.py`, three in `smoke.py` (through the real window); all five fail on the
   code as it was. 35 and 18 checks pass.
5. **A libcamera whose patch did not apply was built and installed** (`libcamera/source-build.sh`).
   `patch ... && touch` hid the failure from `set -e`. Now a failing patch ends the script and removes the
   tree, and a missing `patch` program is said at the start.
6. **A source download that broke off was never repaired** (same script). `tar` made the directory with
   the first file, and its presence was the test. Now it is unpacked aside and moved when whole. With a
   stand-in download cut off half way (3003 files): before, 1292 files for good and meson run on them;
   now nothing is left and the next run fetches all of it. With sources in which the patch does not
   apply: before, meson ran on the unpatched tree; now the tree is removed and the next run is patched.
7. **Debian's kernel version gave the wrong sources** (`kernel/fetch-sources.sh`). `7.2.9+deb14-amd64` was
   cut at the first `-` only, its patch level was no number and silently became 0: v7.2 for a 7.2.9
   kernel. Now series and patch level are the numbers the version starts with, whatever follows
   (`7.2.9+deb14`, `7.2.9_1`, `7.2.9.1`), and a version without them ends the script unless `KERNEL_TAG`
   names the tag. For the running kernel the script still gives the tree it gave. Not solved by this, and
   not in the review: a distribution whose version string does not carry the patch level at all.
8. **`install.sh all` ended at the first step that ended.** `iptsd`, `libcamera` and `gui` now run through
   `step`, in a subshell with errexit of its own (as the left side of `||` they would run with errexit
   off). A step that fails is named in the closing lines, the others run, and the lines about the Secure
   Boot key and the status are printed. With stand-in steps: a step that exits, and one whose command
   fails, stop there and only there; exit status 1.
9. **libinput's one quirks file was overwritten, and deleted on uninstall.** `tools/quirks-section.py`
   puts the repository's section between two marker lines and keeps every other line; `remove` takes the
   block out and deletes the file only when nothing else is in it. A file from before the markers is
   recognised by its section name. 14 checks (other people's sections before and behind ours, repeated
   runs, a deleted end marker, the old file), each result read by `libinput quirks validate`.
10. **The tuning file could land in the current directory** (`install.sh`, source builds). `dirname ""` is
    `.`, so the default never applied. Now the place is taken from the stage (whatever its prefix), else
    from an installed libcamera, else the usual one, and the line that reports it prints what was used.
    Four layouts: before `./ov02c10.yaml` in three of them. sl7-settings only looks in /usr and
    /usr/local, so with another prefix its camera page still says "not installed".
11. **A read of the loader cache could end the script** (`install.sh`, source builds). awk left at the
    first match; under pipefail the writer's SIGPIPE ended the script between the library and the tuning.
    The awk no longer leaves early. With a 380 KB cache written in pieces: before 50 of 50 runs ended
    there with status 141, now none. (A first attempt with `cat` as the writer showed nothing: it hands
    a file of that size to the pipe in one go.)
12. **`camdbg` used I2C bus 3 whatever bus the sensor is on.** The bus is now read from the sensor's own
    node (`i2c-OVTI02C1:00` is below `i2c-3` here), and without the node the transfers are refused. With a
    stand-in for `i2ctransfer`: bus 3 here, bus 7 in a tree where the sensor is there, an error without
    the node, and for `eeprom` before the sensor's power control is touched.

Not checked: anything as root on this machine (the kernel step under real dkms, `install.sh all`, the
quirks file in /etc), another distribution, a Fedora release upgrade. This machine's
`/etc/libinput/local-overrides.quirks` is the old unmarked file; the next `install.sh iptsd`, `configs` or
`kernel` puts the markers around it. DKMS builds with its own copy of `fetch-sources.sh` in /usr/src until
`sudo ./install.sh kernel` has run.

Asked the same afternoon: "Should we abandon the patched VTE now? Do we still need it?" Not yet. Upstream
closed vte#2720 on 2026-12-05 with the same change as the patch here (commit "widget: Make smooth scrolling
slower", 332fe1c2 on master and abe46ac2 on the vte-0-84 branch, read through GitLab's API). The 0.84.3
tag is from 2026-12-04: Fedora's `vte291-0.84.3-1.fc45` source package has a `src/widget.cc` that is
identical to 0.84.1's, without the fix, and the patch applies to it unchanged (`patch --dry-run`; not
built). So the patch goes when Fedora ships a release made from the branch after that commit. Decision
(user): stay as is, on the locked patched 0.84.1, and do not rebuild on 0.84.3.

## 2026-12-18 afternoon: the speaker tuning becomes the second step of an installation, no longer "optional"

Question: with the tuning headers in the repository and nothing to download, why is the speaker tuning
still optional, and should it not ship with the other fixes?

It should, and the download was the main reason it did not. Two things keep it from being one more step
of `sudo ./install.sh all`: PipeWire's and WirePlumber's settings belong to the user, so its installer
refuses root and needs the user's running session; and on a first installation the sound card only
exists once the patched `snd-soc-sdw-utils` is loaded, which is after the reboot. Considered and not
done: a job that `all` leaves behind to run at the first login (one command saved, but the sound changes
at a moment nobody chose and a failure only shows in the journal), and a system-wide installation for
every account (the simplest model, but every account has its own saved speaker volume, and a filter
with +24 dB in front of a raw sink that was not lowered first is the failure to design around).
Decision (user): keep it a command of its own and make it the standard second step.

- README: the install block is three commands, `./install.sh audio` after the reboot; "optional" is gone
  from the table, the list of fixes and the section title.
- `install.sh all` ends with "Then the speakers, as yourself and without sudo: ./install.sh audio",
  unless the kernel modules did not build, the user who called sudo has the tuning, or took it out.
- `status` (through `audio/install.sh status`): where it is missing, "speaker tuning NOT INSTALLED for this
  user ... Run: ./install.sh audio".
- `./install.sh audio remove` leaves `~/.config/sl7-audio/stock-by-choice`, which the next installation
  takes away again: somebody who went back to the stock path on purpose is not asked at every `status`.
- sl7-settings: the Status page shows a missing tuning as something to do, and one that was taken out as
  that.
Checked: the status line in its three states with a stand-in configuration directory and the real sound
card; the end of `all` with stand-in steps in four cases; two new checks in `gui/tests/test_model.py` (37
pass), `smoke.py` passes. Not run: `remove` and a new installation themselves, which would have changed
the sound set-up of this machine.

Before that, a question about loudness: could the maximum volume go up by 5 dB, and was the missing
protection firmware the reason for not doing "the 10 dB"? The firmware is the reason the peak at the
amplifier stays where the stock path had it (-4.5 dBFS against -4.1; 4.5 dB are left to full scale, so
5 dB do not exist there). The 10 dB were never a boost held back: they are my estimate, not measured,
of how much quieter top volume became because the stock compressor lifted quiet material by 13.7 dB and
Microsoft's chain does not. The only way to more loudness would be gain in front of Microsoft's limiter:
peaks unchanged, dynamic material up to 5 dB louder, dense music more compressed at the top, average
power up. Decision (user): "leave the audio tuning as it is".

## 2026-12-23: the touchpad dead after a boot, the click still ticking; the pad's firmware had reset itself; `sl7-touchpad-revive`

Report: "today's dnf update broke the touchpad. The haptics are still working, but tracking/pointing is dead."

Not the update. Its transaction (10:19, 17 packages: firefox, brltty, nbdkit, xen-libs, libopenmpt,
perl-Net-SSLeay) has nothing that the pad passes through. Kernel 7.3.10 and its initramfs are from the
update of Dec 22 and had booted twice with a working pad; iptsd, its udev rule and the configuration are
those of Dec 18. What was different is the boot that followed the update (10:21:40):

- `[6.342] intel_quickspi 0000:00:10.1: Receive DIR` and `[11.378] ... Wait Set Report Response timeout,
  ret:0`. Neither line is in any of the eight earlier boots in the journal.
- iptsd started as always (11.4 s instead of 6.5: `iptsd-check-device`, which udev runs for the hidraw
  node, sat for 5 s in its `open()`), logged ClickForce and HapticIntensity within 2 ms, and then got
  nothing: 11 ms of CPU and 16 context switches in 20 minutes, no "The firmware reports click
  thresholds". The controller's interrupt count stood at 78.
- The click ticked because the firmware makes it by itself.

What the kernel does, read in the v7.3.10 sources:
- `quickspi_handle_input_data()`: a RESET_RESPONSE outside the driver's own reset is a `dev_info("Receive
  DIR")` and nothing else. DIR is a device initiated reset: the firmware restarted. The reset flow
  (`reset_tic()`: `_RST` through ACPI, the reset response, the device descriptor) runs in probe, in
  restore, and in resume for a device that is not wake-enabled. This pad is (`power/wakeup` enabled), so
  a suspend would not have run it either (not tried).
- hid-multitouch sends Input Mode, Surface Switch, Button Switch and Latency Mode (reports 132, 133, 134
  here) in probe, and then only when the HID device is opened for the first time and closed for the last
  (`mt_on_hid_hw_open/close`). The open of `iptsd-check-device` at 6.3 s was such a first open; one of its
  Set Reports is the one that timed out, and the 5 s were spent there. gnome-shell has the firmware's own
  nodes open from the greeter on (event9, event10), so the device is never closed and nothing is sent
  again. `intel_quickspi` does not pass suspend and resume on to the HID driver; `mt_resume` is never
  reached.
- Two things beside the point, from the same reading: `quickspi_set_report()` clears `set_report_cmpl`
  only after a wait that succeeded, so an answer that arrives after a timeout makes the next request
  return at once (not observed); and probe drops the runtime PM count twice, so a second probe logs
  "Runtime PM usage count underflow!" (seen, harmless: the count stays at 0, the controller suspends and
  resumes as before).

Why the firmware reset: not known. One guess was checked and is wrong: that the pad had been left
unopened for too long between hid-multitouch binding in the initramfs and udev starting on the root
file system. That time was 3.2 to 3.6 s in six boots, 4.34 s in this one, and 4.47 s on Dec 19 at 20:36,
with no reset.

What the pad needed, by experiment (a script run by the user with sudo; after each step, five seconds of
one finger moving on the pad, counting events on the virtual touchpad, on the firmware's nodes, and the
controller's interrupts):

| Step | Virtual touchpad | Firmware's nodes | Interrupts |
|---|---|---|---|
| nothing | 0 | 0 | +0 |
| iptsd restarted (681 ms: every command acknowledged) | 0 | 0 | +0 |
| report 133 = 03 (Surface and Button Switch on), 134 = 00 (latency normal): acknowledged in 1 ms | 0 | 0 | +0 |
| report 132 = 03 (Input Mode), iptsd restarted | 0 | 0 | +0 |
| `intel_quickspi` unbound (56 ms) and bound again (297 ms) | 3352 | 0 | +644 |

So after such a reset the firmware answers and stays silent, whatever it is told, until the host resets
and enumerates it again. udev started iptsd for the new HID device (0001:045E:0C9F.0008) a second after
the bind, and three seconds later the firmware reported its click thresholds.

The fix: `tools/sl7-touchpad-revive`, and `sl7-touchpad-revive.service` running its `watch`.
- It reads `/dev/kmsg` from the start of the boot (the reset came 0.2 s after udev started on the root
  file system; no unit of ours is up that early) and then follows it. A reset counts until a new HID
  device has been registered below the same controller: the device's instance number is new with every
  probe and stays through the change of its driver from hid-generic to hid-multitouch. That is also
  what keeps a restart of the service, or a rebind by hand, from causing another one.
- When the log has been read to its end and a reset is open, it waits a second, unbinds the controller
  and binds it again (three tries), and says in the journal what it did. Four revivals in ten minutes
  and it stops, with exit status 3, which the unit does not restart on: a firmware that resets in a
  loop is not helped by rebinding in a loop.
- `sl7-touchpad-revive` alone says what the boot's log holds (through the journal, no root), `now` does
  the rebind by hand, `test` writes the driver's line into the kernel log, marked as a test, and waits
  for the service to bring a new pad.
- `install.sh iptsd` installs and enables it; `status`, `uninstall.sh`, `tools/report.sh` and the README
  know it.

Not done: handling the reset where it belongs, in `intel_quickspi` (run the reset flow, tell the HID
driver). It would put the THC modules into the DKMS set and the initramfs, and it could not be tried:
nothing here makes the firmware reset on demand. It is a report for the driver's maintainers.

Checked: `tools/tests/check.py`, 32 checks (the log reader on this boot's messages; whole runs of watch,
show and now against a file of records and a stand-in for /sys; giving up; `test`); `install.sh status`
and `sl7-touchpad-revive` on this machine, which read "1 in this boot, the pad was re-initialized".

Then on this machine, as root (`sudo ./install.sh iptsd`, `sudo sl7-touchpad-revive test`), same boot:
- The service started at 10:57:47.80 and said "watching the kernel log for resets of the touchpad's
  firmware (1 so far in this boot)" 70 ms later: it had read the boot's log from `/dev/kmsg`, found the
  reset of 10:21 and, after it, the device that the rebind by hand had registered at 10:42, and did
  nothing. Starting the service on a pad that works does not rebind it.
- `test` wrote its line at 10:57:48.04. The service announced the revival at 10:57:49.04 (the second it
  waits) and was done at 10:57:50.38: unbind 52 ms, bind 293 ms, the pad back as `0001:045E:0C9F.0009`.
  The old iptsd left with "IOCTL ... failed: No such device" and its unit stopped cleanly, udev started
  `iptsd@dev-hidraw2.service` again at 10:57:50.25, and it had the firmware's click thresholds at
  10:57:53.79, which come with touch data. `test` said PASS.
- The kernel says "THC interrupt already quiesce" and "Runtime PM usage count underflow!" with every
  rebind, by the service as by hand. The pad works after both.
- `install.sh status` and `sl7-touchpad-revive` now read "1 in this boot (and 1 pretended by `test`),
  the pad was re-initialized; watched by sl7-touchpad-revive.service". The test's line is in the journal
  under `-k` as the kernel's lines are, with "unknown" where they have "kernel".

Not run: a reset by the firmware itself with the service running (the one real line this boot has is in
the offline checks, and the test's line differs from it by its mark only); a boot with the service
enabled, where it starts at multi-user.target, some seconds after the moment the reset came this time,
and may meet hid-multitouch still waiting for its answer; giving up after four revivals, on the real
pad; `uninstall.sh`.
