#!/usr/bin/python3 -I
"""Turn Microsoft's speaker tuning (SurfaceAPO_<subsystem>.json from the Surface driver pack) into
the C header the sl7_speaker plugin is compiled with.

    gen-tuning.py <SurfaceAPO_xxxx.json> <header>             write the header
    gen-tuning.py --verify <SurfaceAPO_xxxx.json> <header>    is the header what this JSON gives? (exit 1 if not)
    gen-tuning.py --describe <SurfaceAPO_xxxx.json | header>  print what the tuning does, no header

The JSON is Microsoft's file and is not part of this repository. The headers made from it are, one per
model in the pack (tuning/SurfaceAPO_<subsystem>.h), so that installing downloads nothing: they hold
Microsoft's numbers in the form the plugin is compiled with, and the SHA-256 of the JSON they came from.
fetch-tuning.py gets the JSON out of the driver pack, for a model that has no header here or to make the
headers again from a newer pack:
    gen-tuning.py "$(./fetch-tuning.py --subsystem 3072)" tuning/SurfaceAPO_3072.h

Layout of the JSON, as far as this reads it (verified on 3072 = 13.8", 3074 = 15"):
  entities[0] "InitialValueStore" holds one node per APO slot and format:
    "R/EFX"          endpoint effect, 48 kHz only, a chain of blocks applied in this order:
        VolumeControl      the volume is applied first, so everything after it sees the listening level
        MainEQ             biquads [b0 b1 b2 a1 a2], stages x channels, channel innermost (L R L R ...)
        VolumeDepLS/PN/HS  low shelf, 60 Hz notch, high shelf: one set per volume step (ValueTable, dB)
        VolumeDepMBDRC4    4-band compressor, per volume step
        Crystal1/Crystal2  narrow-band limiters (F0, Bandwidth in Hz, Limit in dBFS)
        OutputLimiter      look-ahead limiter
    "R/MFX/<MODE>"   per stream category EQ (DEFAULT, MEDIA, MOVIE, COMMS, NOTIFICATION, RAW), 44.1 and 48 kHz
"""
import ast
import cmath
import hashlib
import json
import math
import os
import re
import sys
import tempfile

RATE = 48000
MODE = "R/MFX/DEFAULT"
VOLUME_DEP = (("VolumeDepLS", "tun_ls"), ("VolumeDepPN", "tun_pn"), ("VolumeDepHS", "tun_hs"))   # block, name in the header


def child(node, name):
    for c in node.get("children", []):
        if c.get("name") == name:
            return c
    return None


def val(node, name, default=None):
    c = child(node, name)
    return c["value"] if c is not None and "value" in c else default


def fmt(node):
    v = val(node, "InputFormats")
    return (v[0]["sample_rate"], v[0]["channel_count"]) if v else (None, None)


def enabled(node):
    v = val(node, "Enabled", [True])
    return bool(v[0]) if isinstance(v, list) else bool(v)


def is_identity(bq):
    return all(abs(a - b) < 1e-12 for a, b in zip(bq, (1.0, 0.0, 0.0, 0.0, 0.0)))


def is_highpass(bq):
    b0, b1, b2, a1, a2 = bq
    return abs(b0 + b1 + b2) < 1e-3 * abs(1 + a1 + a2) and not is_identity(bq)


def H(bq, f, fs=RATE):
    b0, b1, b2, a1, a2 = bq
    z = cmath.exp(-2j * math.pi * f / fs)
    return (b0 + b1 * z + b2 * z * z) / (1 + a1 * z + a2 * z * z)


def db(x):
    return 20 * math.log10(max(abs(x), 1e-12))


def stable(bq):
    _, _, _, a1, a2 = bq
    return abs(a2) < 1 and abs(a1) < 1 + a2


class Tuning:
    def __init__(self, path):
        j = json.load(open(path, encoding="utf-8-sig"))
        self.meta = j.get("metadata", {})
        store = next(e for e in j["entities"] if e.get("name") == "InitialValueStore")
        self.efx = None
        self.mfx = None
        for slot in store["children"]:
            blocks = [b for b in slot.get("children", []) if child(b, "InputFormats")]
            if not blocks or fmt(blocks[0])[0] != RATE:
                continue
            if slot["name"] == "R/EFX":
                self.efx = slot
            elif slot["name"] == MODE:
                self.mfx = slot
        if self.efx is None:
            raise SystemExit(f"no {RATE} Hz R/EFX slot in {path}")
        self.ch = fmt(next(b for b in self.efx["children"] if child(b, "InputFormats")))[1]
        if self.ch != 2:
            raise SystemExit(f"expected a stereo endpoint, found {self.ch} channels")

        # --- static EQ: per channel, mode EQ first then MainEQ; high-passes kept apart -------------
        self.static = [[] for _ in range(self.ch)]
        self.hp = [[] for _ in range(self.ch)]
        for slot, name in ((self.mfx, None), (self.efx, "MainEQ")):
            if slot is None:
                continue
            for blk in slot["children"]:
                if name is not None and blk["name"] != name:
                    continue
                co = val(blk, "Coefficients")
                if co is None or not enabled(blk) or val(blk, "ValueTable") is not None:
                    continue
                n = len(co) // 5
                if n % self.ch:
                    raise SystemExit(f"{blk['name']}: {n} biquads do not divide into {self.ch} channels")
                for s in range(n // self.ch):
                    for c in range(self.ch):
                        bq = co[(s * self.ch + c) * 5:(s * self.ch + c) * 5 + 5]
                        if not stable(bq):
                            raise SystemExit(f"{blk['name']}: unstable biquad {bq}")
                        (self.hp if is_highpass(bq) else self.static)[c].append(bq)
        # every channel must carry the same number of stages: pad with identity
        for group in (self.static, self.hp):
            n = max(len(g) for g in group)
            for g in group:
                g.extend([[1.0, 0.0, 0.0, 0.0, 0.0]] * (n - len(g)))
        # drop stages that are identity on every channel
        keep = [s for s in range(len(self.static[0])) if not all(is_identity(self.static[c][s]) for c in range(self.ch))]
        self.static = [[g[s] for s in keep] for g in self.static]

        # --- volume dependent filters ---------------------------------------------------------------
        self.vd = {}
        for key in ("VolumeDepLS", "VolumeDepPN", "VolumeDepHS"):
            blk = child(self.efx, key)
            if blk is None or not enabled(blk):
                self.vd[key] = ([0.0], [[[[1.0, 0.0, 0.0, 0.0, 0.0]] * self.ch]])
                continue
            table = val(blk, "ValueTable")
            co = val(blk, "Coefficients")
            sets = len(table) + 1
            n = len(co) // 5
            stages = n // (sets * self.ch)
            if stages * sets * self.ch != n:
                raise SystemExit(f"{key}: {n} biquads do not divide into {sets} sets x {self.ch} channels")
            data = []
            for s in range(sets):
                st = []
                for g in range(stages):
                    row = []
                    for c in range(self.ch):
                        i = ((s * stages + g) * self.ch + c) * 5
                        bq = co[i:i + 5]
                        if not stable(bq):
                            raise SystemExit(f"{key}: unstable biquad {bq}")
                        row.append(bq)
                    st.append(row)
                data.append(st)
            # set 0 applies at full volume; set k is first reached at table[k-1]
            self.vd[key] = ([0.0] + list(table), data)

        # --- multiband compressor ---------------------------------------------------------------------
        blk = child(self.efx, "VolumeDepMBDRC4")
        self.drc = None
        if blk is not None and enabled(blk):
            xo = val(blk, "CrossoverFreqs")
            nb = len(xo) + 1
            table = val(blk, "ValueTable")
            sets = len(table) + 1

            def per_set(name):
                v = val(blk, name)
                if len(v) != sets * nb:
                    raise SystemExit(f"VolumeDepMBDRC4.{name}: {len(v)} values, expected {sets * nb}")
                return [v[s * nb:(s + 1) * nb] for s in range(sets)]

            self.drc = dict(
                xover=xo, bands=nb, anchor=[0.0] + list(table),
                thr=per_set("ThresholdDb"), ratio=per_set("Ratio"), pre=per_set("PreGainDb"),
                limit=per_set("OutputLimit"),
                attack=val(blk, "AttackTimeMs"), hold=val(blk, "HoldTimeMs"), release=val(blk, "ReleaseTimeMs"))
            if nb != 4:
                raise SystemExit(f"the plugin splits into 4 bands, this tuning has {nb}")

        # --- narrow-band limiters -----------------------------------------------------------------------
        self.crystal = []
        for key in ("Crystal1", "Crystal2"):
            blk = child(self.efx, key)
            if blk is None or not enabled(blk):
                continue
            n = int(val(blk, "ActiveLimiterCount", [0])[0])
            for i in range(n):
                self.crystal.append(dict(
                    f0=val(blk, "F0")[i], bw=val(blk, "Bandwidth")[i], limit=val(blk, "Limit")[i],
                    attack=val(blk, "AttackTimeMs")[i], hold=val(blk, "HoldTimeMs")[i],
                    release=val(blk, "ReleaseTimeMs")[i]))

        # --- output limiter -------------------------------------------------------------------------------
        blk = child(self.efx, "OutputLimiter")
        self.lim = dict(limit=-0.5, attack=2.0, hold=10.0, release=10.0, lookahead=10.0)
        if blk is not None and enabled(blk):
            self.lim = dict(
                limit=min(val(blk, "OutputLimit")[0], val(blk, "ThresholdDb")[0], 0.0),
                attack=val(blk, "AttackTimeMs")[0], hold=val(blk, "HoldTimeMs")[0],
                release=val(blk, "ReleaseTimeMs")[0], lookahead=val(blk, "LookaheadTimeMs")[0])
            if abs(val(blk, "Ratio")[0] - 1.0) > 1e-9 or abs(val(blk, "PreGainDb")[0]) > 1e-9:
                print("note: OutputLimiter has a ratio or pre-gain; the plugin implements the limit only", file=sys.stderr)

        vc = child(self.efx, "VolumeControl")
        self.transition_ms = float(val(vc, "TransitionTimeMs", [100])[0]) if vc else 100.0


# ---------------------------------------------------------------------------------------------------------
def c_array(rows):
    return "{" + ", ".join(repr(float(x)) for x in rows) + "}"


def emit(t, src, sha256, out):
    L = []
    w = L.append
    w("/* Microsoft's speaker tuning for the Surface Laptop 7 with Intel, as the sl7_speaker plugin is compiled")
    w(f"   with it. Written by gen-tuning.py from {src} of the Surface driver pack: every number is")
    w("   Microsoft's. Not to be edited by hand; gen-tuning.py --verify compares it with the JSON. */")
    w(f'#define TUN_SOURCE "{src}"')
    w(f'#define TUN_SOURCE_SHA256 "{sha256}"')
    w(f'#define TUN_NAME "{t.meta.get("name", "?")} {t.meta.get("version", "?")}"')
    w(f"#define TUN_RATE {RATE}")
    w(f"#define TUN_VOL_TRANSITION_MS {t.transition_ms!r}")

    def bank(name, group):
        n = len(group[0])
        w(f"#define {name.upper()}_N {n}")
        w(f"static const double {name}[2][{max(n, 1)}][5] = {{")
        for c in range(2):
            w("  {" + ", ".join(c_array(bq) for bq in (group[c] or [[1.0, 0, 0, 0, 0]])) + "},")
        w("};")

    bank("tun_static", t.static)
    bank("tun_hp", t.hp)

    for key, name in VOLUME_DEP:
        anchor, data = t.vd[key]
        sets, stages = len(data), len(data[0])
        w(f"#define {name.upper()}_SETS {sets}")
        w(f"#define {name.upper()}_STAGES {stages}")
        w(f"static const double {name}_anchor[{sets}] = {c_array(anchor)};")
        w(f"static const double {name}[{sets}][{stages}][2][5] = {{")
        for s in range(sets):
            w("  {" + ", ".join("{" + ", ".join(c_array(bq) for bq in st) + "}" for st in data[s]) + "},")
        w("};")

    d = t.drc
    w(f"#define TUN_DRC_ENABLED {1 if d else 0}")
    if not d:
        d = dict(xover=[120.0, 800.0, 6750.0], anchor=[0.0], thr=[[0.0] * 4], ratio=[[1.0] * 4], pre=[[0.0] * 4],
                 limit=[[0.0] * 4], attack=[10.0] * 4, hold=[100.0] * 4, release=[100.0] * 4)
    sets = len(d["anchor"])
    w(f"#define TUN_DRC_SETS {sets}")
    w(f"static const double tun_drc_xover[3] = {c_array(d['xover'])};")
    w(f"static const double tun_drc_anchor[{sets}] = {c_array(d['anchor'])};")
    for k in ("thr", "ratio", "pre", "limit"):
        w(f"static const double tun_drc_{k}[{sets}][4] = {{" + ", ".join(c_array(r) for r in d[k]) + "};")
    for k in ("attack", "hold", "release"):
        w(f"static const double tun_drc_{k}_ms[4] = {c_array(d[k])};")

    n = len(t.crystal)
    w(f"#define TUN_CRYSTAL_N {n}")
    for k in ("f0", "bw", "limit", "attack", "hold", "release"):
        vals = [c[k] for c in t.crystal] or [0.0]
        w(f"static const double tun_cr_{k}[{max(n, 1)}] = {c_array(vals)};")

    for k in ("limit", "attack", "hold", "release", "lookahead"):
        w(f"#define TUN_LIM_{k.upper()} {float(t.lim[k])!r}")
    open(out, "w").write("\n".join(L) + "\n")


def from_header(path):
    """The tuning out of a header that emit() wrote: what the plugin is compiled with, for the tests and
    --describe, which then need no JSON."""
    text = re.sub(r"/\*.*?\*/", "", open(path, encoding="utf-8").read(), flags=re.S)
    defs = dict(re.findall(r"^#define (\w+) (.+)$", text, flags=re.M))
    arrs = {name: ast.literal_eval(body.replace("{", "[").replace("}", "]"))
            for name, body in re.findall(r"^static const double (\w+)(?:\[\d+\])+ = (\{.*?\});$", text, flags=re.M | re.S)}
    t = Tuning.__new__(Tuning)
    t.efx = t.mfx = None
    t.ch = 2
    t.meta = dict(zip(("name", "version"), ast.literal_eval(defs["TUN_NAME"]).rsplit(" ", 1)))
    t.sha256 = ast.literal_eval(defs.get("TUN_SOURCE_SHA256", '""'))
    t.transition_ms = float(defs["TUN_VOL_TRANSITION_MS"])
    # a bank without stages is written with one identity stage, C has no empty arrays
    t.static = [g[:int(defs["TUN_STATIC_N"])] for g in arrs["tun_static"]]
    t.hp = [g[:int(defs["TUN_HP_N"])] for g in arrs["tun_hp"]]
    t.vd = {key: (arrs[name + "_anchor"], arrs[name]) for key, name in VOLUME_DEP}
    t.drc = None
    if int(defs["TUN_DRC_ENABLED"]):
        t.drc = dict(xover=arrs["tun_drc_xover"], bands=4, anchor=arrs["tun_drc_anchor"],
                     **{k: arrs["tun_drc_" + k] for k in ("thr", "ratio", "pre", "limit")},
                     **{k: arrs[f"tun_drc_{k}_ms"] for k in ("attack", "hold", "release")})
    keys = ("f0", "bw", "limit", "attack", "hold", "release")
    t.crystal = [{k: arrs["tun_cr_" + k][i] for k in keys} for i in range(int(defs["TUN_CRYSTAL_N"]))]
    t.lim = {k: float(defs["TUN_LIM_" + k.upper()]) for k in ("limit", "attack", "hold", "release", "lookahead")}
    return t


def load(path):
    """A tuning from either form: a header of ours (.h) or Microsoft's JSON."""
    return from_header(path) if path.endswith(".h") else Tuning(path)


def sha256_of(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def write_header(json_path, out):
    t = Tuning(json_path)
    emit(t, os.path.basename(json_path), sha256_of(json_path), out)
    return t


def verify(json_path, header):
    """Is the header what this JSON gives, and does reading it back give the JSON's numbers?"""
    with tempfile.TemporaryDirectory() as d:
        t = write_header(json_path, os.path.join(d, "tuning.h"))
        fresh = open(os.path.join(d, "tuning.h"), encoding="utf-8").read()
    if fresh != open(header, encoding="utf-8").read():
        sha = from_header(header).sha256
        return f"{header} is not what {json_path} gives" + (
            f": it was made from another file (SHA-256 {sha[:16]}..., this one is {sha256_of(json_path)[:16]}...)"
            if sha and sha != sha256_of(json_path) else " (same file: written by another version of gen-tuning.py, or edited)")
    h = from_header(header)
    for k in ("static", "hp", "vd", "drc", "crystal", "lim", "transition_ms"):
        if getattr(h, k) != getattr(t, k):
            return f"{header}: read back, '{k}' is not what the JSON holds"
    return None


FREQS = [30, 50, 80, 100, 125, 160, 200, 315, 500, 800, 1250, 2000, 3150, 5000, 8000, 12500, 16000]


def describe(t):
    print(f"tuning {t.meta.get('name')} {t.meta.get('version')}, {RATE} Hz, {t.ch} channels")
    hdr = " " * 30 + " ".join(f"{f:>6}" for f in FREQS)
    print(hdr)

    def row(label, bqs):
        print(f"  {label:<28}" + " ".join(f"{sum(db(H(b, f)) for b in bqs):+6.1f}" for f in FREQS))

    for c, name in enumerate(("left", "right")):
        row(f"static EQ, {name}", t.static[c])
    row("Microsoft high-passes", t.hp[0])
    for key in ("VolumeDepLS", "VolumeDepPN", "VolumeDepHS"):
        anchor, data = t.vd[key]
        for s in (1, len(data) // 2, len(data) - 1):
            if s < len(data):
                row(f"{key[9:]} at {anchor[s]:+.1f} dB volume", [st[0] for st in data[s]])
    if t.drc:
        d = t.drc
        print(f"  compressor bands split at {d['xover']} Hz")
        for s in (0, len(d["anchor"]) - 1):
            print(f"    at {d['anchor'][s]:+.1f} dB volume: threshold {d['thr'][s]} dB, ratio {d['ratio'][s]}, pre-gain {d['pre'][s]} dB")
        print(f"    attack {d['attack']} ms, hold {d['hold']} ms, release {d['release']} ms")
    for c in t.crystal:
        print(f"  narrow-band limiter {c['f0']:6.0f} Hz, {c['bw']:4.0f} Hz wide, limit {c['limit']:+.0f} dBFS, "
              f"attack {c['attack']} ms, release {c['release']} ms")
    print(f"  output limiter {t.lim['limit']:+.1f} dBFS, look-ahead {t.lim['lookahead']} ms, release {t.lim['release']} ms")


def main():
    a = sys.argv[1:]
    if len(a) == 2 and a[0] == "--describe":
        describe(load(a[1]))
    elif len(a) == 3 and a[0] == "--verify":
        problem = verify(a[1], a[2])
        if problem:
            raise SystemExit(problem)
        print(f"{a[2]} is what {a[1]} gives")
    elif len(a) == 2 and not a[0].startswith("-"):
        t = write_header(a[0], a[1])
        print(f"wrote {a[1]}: {len(t.static[0])} EQ stages, {len(t.hp[0])} high-passes, "
              f"{len(t.vd['VolumeDepLS'][1])} volume steps, {len(t.crystal)} narrow-band limiters")
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
