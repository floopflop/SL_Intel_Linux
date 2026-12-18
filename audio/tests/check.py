#!/usr/bin/python3 -I
"""Check the compiled plugin against Microsoft's numbers, offline (no sound device is touched).

    check.py <tuning> <harness binary>

<tuning> is what the harness was compiled with: a header of ours (tuning/SurfaceAPO_xxxx.h) or
Microsoft's SurfaceAPO_xxxx.json. The reference is computed here from its numbers with complex
arithmetic; the plugin is driven by tests/harness.c with sine waves and hostile signals. Covered:
  1. small-signal response of the whole chain, both channels, at several volumes, with Microsoft's
     high-passes and with our substitute
  2. the static curve of each compressor band
  3. each narrow-band limiter holding its band at the limit
  4. the output limiter's ceiling, the ceiling under hostile input (stress), and the output gain
  5. the ceiling behind the DSP's high-pass, which comes after the plugin
  6. the volume slider's curve
"""
import cmath
import importlib.util
import math
import os
import subprocess
import sys

here = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("gen_tuning", os.path.join(here, "..", "gen-tuning.py"))
gt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gt)

FS = 48000
SUB_HP_HZ = 35.0
tuning_path, harness = sys.argv[1], sys.argv[2]
T = gt.load(tuning_path)
fails = 0


def design(kind, f, q):
    w = 2 * math.pi * f / FS
    cw, al = math.cos(w), math.sin(w) / (2 * q)
    a0 = 1 + al
    b = {"lp": ((1 - cw) / 2, 1 - cw, (1 - cw) / 2), "hp": ((1 + cw) / 2, -(1 + cw), (1 + cw) / 2),
         "bp": (al, 0.0, -al), "ap": (1 - al, -2 * cw, 1 + al)}[kind]
    return [b[0] / a0, b[1] / a0, b[2] / a0, -2 * cw / a0, (1 - al) / a0]


def H(bq, f):
    return gt.H(bq, f, FS)


def locate(anchor, v):
    if len(anchor) < 2 or v >= anchor[0]:
        return 0, 0.0
    if v <= anchor[-1]:
        return len(anchor) - 1, 0.0
    for i in range(len(anchor) - 1):
        if v > anchor[i + 1]:
            return i, (anchor[i] - v) / (anchor[i] - anchor[i + 1])


def blend(key, v, ch):
    anchor, data = T.vd[key]
    k, f = locate(anchor, v)
    out = []
    for s in range(len(data[0])):
        a = data[k][s][ch]
        b = data[k + 1][s][ch] if f > 0 else a
        out.append([x + f * (y - x) for x, y in zip(a, b)])
    return out


Q = math.sqrt(0.5)


def bands(f):
    """complex response of the four crossover outputs, before pre-gain"""
    xo = T.drc["xover"]
    lp = [H(design("lp", x, Q), f) ** 2 for x in xo]
    hp = [H(design("hp", x, Q), f) ** 2 for x in xo]
    ap = [H(design("ap", x, Q), f) for x in xo]
    lo, hi = lp[1] * ap[2], hp[1] * ap[0]
    return [lo * lp[0], lo * hp[0], hi * lp[2], hi * hp[2]]


def drc_set(v):
    d = T.drc
    k, f = locate(d["anchor"], v)
    k2 = k + 1 if f > 0 else k
    return {n: [d[n][k][j] + f * (d[n][k2][j] - d[n][k][j]) for j in range(4)] for n in ("thr", "ratio", "pre", "limit")}


def reference(ch, f, vol_db, trim, dsp_hp, bass_lim=60, treble_lim=60):
    v = vol_db + trim
    h = 1.0 + 0j
    for bq in T.static[ch]:
        h *= H(bq, f)
    if dsp_hp:
        h *= H(design("hp", SUB_HP_HZ, Q), f)
    else:
        for bq in T.hp[ch]:
            h *= H(bq, f)
    for key, lim in (("VolumeDepLS", bass_lim), ("VolumeDepPN", bass_lim), ("VolumeDepHS", treble_lim)):
        for bq in blend(key, max(v, -lim), ch):
            h *= H(bq, f)
    if T.drc:
        pre = drc_set(v)["pre"]
        h *= sum(b * 10 ** (p / 20) for b, p in zip(bands(f), pre))
    return gt.db(h)


def run(*args, out_gain=None, taper=None):
    env = dict(os.environ)
    env.pop("SL7_OUT_GAIN", None)
    env.pop("SL7_TAPER", None)
    if out_gain is not None:
        env["SL7_OUT_GAIN"] = str(out_gain)
    if taper is not None:
        env["SL7_TAPER"] = str(taper)
    r = subprocess.run([harness, *[str(a) for a in args]], capture_output=True, text=True, env=env)
    return r.returncode, r.stdout.strip()


def verdict(ok, text):
    global fails
    if not ok:
        fails += 1
    print(("  ok    " if ok else "  FAIL  ") + text)


# 1 ---------------------------------------------------------------------------------------------------
FREQS = [25, 40, 60, 80, 100, 120, 160, 250, 400, 541, 800, 1250, 2000, 2500, 3150, 5000, 6750, 8000, 11700, 16000]
print("1. small-signal response against the reference (worst deviation over 20 frequencies)")
cases = [(0.0, 0, 1), (0.0, -4, 1), (-2.5, 0, 1), (-6.2, -4, 1), (-11.0, 0, 0), (-13.75, 0, 1), (-20.0, -4, 1),
         (-26.0, -4, 1), (-45.0, 0, 0)]
for vol, trim, dsp_hp in cases:
    for ch in (0, 1):
        rc, out = run("resp", ch, vol, trim, dsp_hp, 31, 60, 60, *FREQS)
        worst = 0.0
        for line in out.splitlines():
            f, g = line.split()
            worst = max(worst, abs(float(g) - reference(ch, float(f), vol, trim, dsp_hp)), key=abs)
        # a harness that crashed or stopped early has no deviation either
        complete = rc == 0 and len(out.splitlines()) == len(FREQS)
        verdict(complete and worst < 0.15, ("" if complete else f"HARNESS FAILED (exit {rc}, {len(out.splitlines())} of {len(FREQS)} lines) ") + f"volume {vol:+6.1f} dB, trim {trim:+3d}, {'substitute' if dsp_hp else 'Microsoft'} high-pass, "
                f"{'left ' if ch == 0 else 'right'}: {worst:.3f} dB")
# lift limits
for lim in (10.0, 0.0):
    rc, out = run("resp", 0, -30.0, 0, 1, 31, lim, lim, *FREQS)
    worst = max([abs(float(l.split()[1]) - reference(0, float(l.split()[0]), -30.0, 0, 1, lim, lim)) for l in out.splitlines()] or [99.0])
    verdict(rc == 0 and len(out.splitlines()) == len(FREQS) and worst < 0.15, f"volume -30 dB with bass and treble lift limited to {lim:.0f} dB: {worst:.3f} dB")

# 2 ---------------------------------------------------------------------------------------------------
print("2. compressor bands alone, full volume (expected level from Microsoft's threshold, ratio, pre-gain)")
if T.drc:
    s0 = drc_set(0.0)
    for j, f in enumerate((50.0, 320.0, 2400.0, 13000.0)):
        for in_db in (-30.0, -8.0, -4.0):     # stays under the ceiling, which clips whatever the mask says
            b = bands(f)
            total = 0j
            for k in range(4):
                lvl = in_db + s0["pre"][k] + gt.db(b[k])
                out = lvl
                if lvl > s0["thr"][k] and s0["ratio"][k] > 1:
                    out = s0["thr"][k] + (lvl - s0["thr"][k]) / s0["ratio"][k]
                out = min(out, s0["limit"][k])
                total += b[k] / abs(b[k]) * 10 ** (out / 20)
            want = gt.db(total)
            _, o = run("tone", 0, f, in_db, 0, 0, 1, 4)
            got = float(o.split()[0])
            verdict(abs(got - want) < 0.3, f"band {j + 1}, {f:6.0f} Hz at {in_db:+5.1f} dBFS: {got:+6.2f} dBFS, expected {want:+6.2f}")

# 3 ---------------------------------------------------------------------------------------------------
print("3. narrow-band limiters alone, 0 dBFS sine on each centre frequency")
for c in T.crystal:
    a = 1.0 + 0j
    for d in T.crystal:
        b = H(design("bp", d["f0"], d["f0"] / d["bw"]), c["f0"]) * a
        g = min(1.0, 10 ** (d["limit"] / 20) / abs(b))
        a = a - (1 - g) * b
    want = gt.db(a)
    _, o = run("tone", 0, c["f0"], 0, 0, 0, 1, 8)
    got = float(o.split()[0])
    verdict(abs(got - want) < 0.3 and got <= c["limit"] + 0.3,
            f"{c['f0']:5.0f} Hz: {got:+6.2f} dBFS, expected {want:+6.2f}, Microsoft's limit {c['limit']:+.0f}")

# 4 ---------------------------------------------------------------------------------------------------
print("4. ceiling")
lim = T.lim["limit"]
_, o = run("tone", 0, 1000, 6, 0, 0, 1, 16)
lvl, pk = (float(x) for x in o.split())
verdict(pk <= lim + 0.001 and lvl > lim - 1.0, f"output limiter alone, 1 kHz at +6 dBFS: peak {pk:+.3f} dBFS, limit {lim:+.1f}")
for f, vol in ((60, -20.0), (150, 0.0), (540, 0.0), (3000, -10.0)):
    _, o = run("tone", 0, f, 0, vol, 0, 1, 31)
    lvl, pk = (float(x) for x in o.split())
    verdict(pk <= lim + 0.001, f"whole chain, {f} Hz at 0 dBFS, volume {vol:+.0f} dB: level {lvl:+6.2f} dBFS, peak {pk:+6.2f}")
# the output gain is applied after the ceiling: +20 dB must give exactly 20 dB more, also when limiting
for in_db in (-30.0, 6.0):
    _, a = run("tone", 0, 1000, in_db, 0, 0, 1, 16)
    _, b = run("tone", 0, 1000, in_db, 0, 0, 1, 16, out_gain=20)
    d = float(b.split()[1]) - float(a.split()[1])
    verdict(abs(d - 20.0) < 0.01, f"output gain of 20 dB at {in_db:+.0f} dBFS in: peak rises by {d:.3f} dB")
for seed in (1, 2, 3, 4):
    rc, o = run("stress", 120, seed)
    verdict(rc == 0, f"stress seed {seed}: {o}")

# 5 ---------------------------------------------------------------------------------------------------
print("5. the ceiling behind the DSP's 100 Hz high-pass (hard-clipped bass, the worst case for it)")
TRIM = -4
worst = (-99.0, "")
for enable in (1, 0):
    for wave, name in ((1, "square"), (2, "sawtooth"), (0, "sine")):
        for f in (20, 30, 45, 60, 80, 100, 150, 250):
            for in_db in (0, 6):
                rc, o = run("regrow", wave, f, in_db, enable, TRIM)
                before, after = (float(x) for x in o.split()) if rc == 0 and o else (99.0, 99.0)
                if after > worst[0]:
                    worst = (after, f"{name} {f} Hz at {in_db:+d} dBFS, {'processing on' if enable else 'bypass'}")
verdict(worst[0] <= lim + TRIM + 0.01, f"peak behind the high-pass, 96 hostile signals: at most {worst[0]:+.2f} dBFS ({worst[1]}); "
        f"ceiling with the {TRIM} dB DSP trim: {lim + TRIM:+.1f}")

# 6 ---------------------------------------------------------------------------------------------------
print("6. the volume slider's curve (Taper): the gain at a slider position, against what Windows gives there")
# Windows 10, software volume, range -96 dB: position in percent and dB as IAudioEndpointVolume reports them
WINDOWS = {90: -1.60, 70: -5.41, 50: -10.51, 25: -20.40, 10: -34.75, 4: -48.28}
TAPER = 1.75
for pct, win in WINDOWS.items():
    pos = pct / 100
    pipewire_db = 60 * math.log10(pos)                 # what PipeWire hands over at that position: position ^ 3
    rc, o = run("tone", 0, 1000, -20, pipewire_db, 0, 1, 0, taper=TAPER)
    got = float(o.split()[0]) + 20 if rc == 0 and o else 99.0
    want = 20 * TAPER * math.log10(pos)
    verdict(abs(got - want) < 0.05 and abs(got - win) < 1.0,
            f"slider at {pct:3d} %: {got:+6.2f} dB (PipeWire's own curve {pipewire_db:+6.1f}, Windows {win:+6.2f})")
rc, o = run("tone", 0, 1000, -20, -18.06, 0, 1, 0, taper=3)
verdict(rc == 0 and abs(float(o.split()[0]) + 20 + 18.06) < 0.05, "Taper 3 leaves the volume as PipeWire gives it")

print("ALL OK" if not fails else f"{fails} FAILED")
sys.exit(1 if fails else 0)
