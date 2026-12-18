#!/usr/bin/python3 -I
"""Tests of the parts of sl7-settings that read and write files (no window): gui/tests/test_model.py

Everything happens in a temporary directory, on copies: the configuration of iptsd from this repository,
the speaker graph (the installed one if there is one, else a sample), the camera tuning from this repository.
Nothing is sent to PipeWire and no service is touched (SL7_SETTINGS_DRY).
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
TMP = tempfile.mkdtemp(prefix="sl7-settings-test.")
ETC = os.path.join(TMP, "etc", "iptsd.d")
os.makedirs(ETC)
os.environ["SL7_TOUCHPAD_CONFIG_DIR"] = ETC
os.environ["SL7_AUDIO_GRAPH"] = os.path.join(TMP, "speaker-graph.conf")
os.environ["SL7_CAMERA_TUNING"] = os.path.join(TMP, "ov02c10.yaml")
os.environ["SL7_SETTINGS_DRY"] = "1"
os.environ["SL7_IPTSD"] = os.path.join(TMP, "iptsd")
sys.path.insert(0, os.path.dirname(HERE))

from sl7_settings import camera, schema, speakers, touchpad      # noqa: E402

bad = 0


def check(ok, what):
    global bad
    print(("ok    " if ok else "FAIL  ") + what)
    bad += not ok


def read(path):
    return open(path, encoding="utf-8").read()


SAMPLE_GRAPH = '''{
    filter.graph = {
        nodes = [
            {
                control = {
                    "Enable"       = 1.0     # 0 = volume only, to compare
                    "Trim"         = -4.0    # dB applied after the plugin by the DSP's speaker volume
                    "DSP highpass" = 1.0     # the DSP keeps its 100 Hz high-pass
                    "Bass limit"   = 60.0    # dB below full volume down to which the bass lift follows (60 = all)
                    "Treble limit" = 15.0
                    "Stages"       = 31.0    # 1 EQ, 2 shelves, 4 compressor, 8 narrow-band limiters, 16 limiter
                    "Taper"        = 1.75    # the volume slider's curve
                    "Output gain"  = 23.8764 # dB
                }
            }
        ]
    }
}
'''

# ---------------------------------------------------------------------------------------------- touchpad
SHIPPED = os.path.join(REPO, "configs/etc/iptsd.d/99-surface-laptop-7-touchpad.conf")
shutil.copy(SHIPPED, ETC)
OWN = os.path.join(ETC, touchpad.SETTINGS_NAME)
open(OWN, "w").write("# Written by sl7-touchpad; iptsd applies changes to this file while it runs.\n[Touchpad]\n"
                     "ClickForce = 110\nClickAdaptive = true\nHapticIntensity = 75\n")
open(os.environ["SL7_IPTSD"], "wb").write(b"...Settings changed: applied...")

pad = touchpad.Touchpad()
check(pad.value("ClickForce") == 110 and pad.default("ClickForce") == 110 and not pad.is_set("ClickForce")
      and pad.value("HapticIntensity") == 75 and pad.default("HapticIntensity") == 50 and pad.is_set("HapticIntensity")
      and pad.value("ClickAdaptive") is True,
      "touchpad: the click as sl7-touchpad left it (110 g, adaptive, feedback 75 where the pad's own is 50)")

conf = read(SHIPPED)
wrong = []
for s in schema.settings_of(schema.TOUCHPAD):
    m = re.search(rf"^{s.key} *= *(\S+)", conf, re.M)
    want = (m.group(1) == "true" if s.kind == schema.SWITCH else float(m.group(1))) if m else s.default
    if s.key == "HapticIntensity" and not m:
        want = 50.0
    got = pad.default(s.key)
    if got != want or (s.kind == schema.NUMBER and not s.lo <= got <= s.hi):
        wrong.append((s.key, got, want))
    # the program's own default (config.hpp of iptsd), where the configuration does not set the key
check(not wrong, f"touchpad: the default of each of the {len(schema.settings_of(schema.TOUCHPAD))} settings is what the "
      f"installed configuration says, or iptsd's own, and lies in the range the window offers {wrong or ''}")

hpp = os.path.join(REPO, "iptsd/src/src/core/generic/config.hpp")
if os.path.exists(hpp):
    names = {"FilterMinCutoff": "filter_min_cutoff", "FilterBeta": "filter_beta", "FilterDerivativeCutoff": "filter_derivative_cutoff",
             "HysteresisMm": "hysteresis_mm"}
    text, wrong = read(hpp), []
    for s in schema.settings_of(schema.TOUCHPAD):
        snake = names.get(s.key, re.sub(r"(?<!^)(?=[A-Z])", "_", s.key).lower())
        prefix = "contacts_" if s.section == "Contacts" else "touchpad_"
        snake = {"position_threshold_min": "position_thresh_min", "orientation_threshold_max": "orientation_thresh_max"}.get(snake, snake)
        m = re.search(rf"\b{prefix}{snake} = ([-0-9.a-z]+);", text)
        if not m:
            wrong.append((s.key, "not found"))
            continue
        own = m.group(1) == "true" if s.kind == schema.SWITCH else float(m.group(1))
        shown = {"ClickForce": 150.0, "HapticIntensity": 50.0, "TwoFingerMotionScale": 1.0}.get(s.key, own)
        if s.default != shown:
            wrong.append((s.key, s.default, own))
    check(not wrong, f"touchpad: the fallback defaults of the table are those of iptsd's config.hpp {wrong or ''}")

pad.set("TwoFingerMotionScale", 0.6)
pad.set("ActivationThreshold", 30)
pad.save()
text = read(OWN)
check("[Touchpad]\nClickForce = 110\nClickAdaptive = true\nHapticIntensity = 75\nTwoFingerMotionScale = 0.6\n[Contacts]\nActivationThreshold = 30\n"
      in text and os.path.getsize(OWN) == len(text.encode()),
      "touchpad: a changed value is added to the settings file under its section, the click settings stay")

again = touchpad.Touchpad()
check(again.value("TwoFingerMotionScale") == 0.6 and again.is_set("TwoFingerMotionScale") and again.default("TwoFingerMotionScale") == 0.45
      and again.value("ActivationThreshold") == 30,
      "touchpad: read again, the values are there and the defaults are still those of the repository")

# what "somebody else changed the file" means: other than what was last read or written here
fresh = touchpad.Touchpad()
unread = not fresh.changed_elsewhere()
fresh.set("FilterBeta", 0.9)
check(unread and not fresh.changed_elsewhere() and not pad.changed_elsewhere(),
      "touchpad: a file that was only read, also with a change waiting to be saved, does not count as changed by somebody else")
saved = open(OWN, "rb").read()
open(OWN, "wb").write(saved.replace(b"ClickForce = 110", b"ClickForce = 115"))
seen = pad.changed_elsewhere()
pad.load()
between = pad.value("ClickForce")
open(OWN, "wb").write(saved)                      # put back byte for byte, as sl7-touchpad click 110 would
back = pad.changed_elsewhere()
pad.load()
check(seen and between == 115 and back and pad.value("ClickForce") == 110 and not pad.changed_elsewhere(),
      "touchpad: a file that somebody changed and then put back byte for byte counts as changed both times "
      f"(115 g seen in between: {between == 115}; noticed when it went back: {back})")

pad.set("DeactivationThreshold", 35)
a = (pad.value("ActivationThreshold"), pad.value("DeactivationThreshold"))
pad.set("ActivationThreshold", 18)
b = (pad.value("ActivationThreshold"), pad.value("DeactivationThreshold"))
check(a == (35, 35) and b == (18, 18), f"touchpad: the deactivation threshold never ends up above the activation threshold {a} {b}")

pad.set("TwoFingerMotionScale", 0.45)
pad.reset("ActivationThreshold"); pad.reset("DeactivationThreshold")
pad.save()
text = read(OWN)
check("TwoFingerMotionScale" not in text and "[Contacts]" not in text and os.path.getsize(OWN) == len(text.encode()),
      "touchpad: a value put back to the default, or reset, leaves the file, which shrinks without leftovers")

open(OWN, "w").write("[Touchpad]\nClickForce = 110\nOvershoot = 0.4\n[Stylus]\nTipDistance = 0.1\n[Contacts]\nNeutral = average\n")
pad.load(); pad.set("FilterBeta", 0.8); pad.save()
text = read(OWN)
check(all(x in text for x in ("Overshoot = 0.4", "TipDistance = 0.1", "Neutral = average", "FilterBeta = 0.8", "[Stylus]")),
      "touchpad: lines of the settings file that the window does not know are kept")

# together with tools/sl7-touchpad, which writes the same file
env = dict(os.environ)
r = subprocess.run([sys.executable, "-I", os.path.join(REPO, "tools/sl7-touchpad"), "click", "125"], env=env, capture_output=True, text=True)
text = read(OWN)
pad.load()
check(r.returncode == 0 and "ClickForce = 125" in text and all(x in text for x in ("Overshoot = 0.4", "TipDistance = 0.1", "FilterBeta = 0.8", "Neutral = average"))
      and pad.value("ClickForce") == 125 and pad.value("FilterBeta") == 0.8,
      "touchpad: sl7-touchpad click 125 changes the click and keeps what the window wrote; the window sees 125 g")
r = subprocess.run([sys.executable, "-I", os.path.join(REPO, "tools/sl7-touchpad"), "reset"], env=env, capture_output=True, text=True)
text = read(OWN)
check(r.returncode == 0 and "ClickForce" not in text and "FilterBeta = 0.8" in text, "touchpad: sl7-touchpad reset only resets the click")

os.remove(os.path.join(ETC, os.path.basename(SHIPPED)))
open(OWN, "w").write("")
bare = touchpad.Touchpad()
bare.set("ClickAdaptive", False); bare.save()
text = read(OWN)
check(bare.default("ClickForce") == 150 and "ClickForce = 150" in text and "ClickAdaptive = false" in text,
      "touchpad: without a click weight in any file, switching adaptive writes one (150 g), as sl7-touchpad does")
bare.set("ClickForce", 150); bare.set("HapticIntensity", 50); bare.save()
check("ClickForce = 150" in read(OWN) and "HapticIntensity = 50" in read(OWN),
      "touchpad: a click weight or feedback strength equal to the pad's own is still written where iptsd would send nothing")
shutil.copy(SHIPPED, ETC)

os.chmod(OWN, 0o444)
try:
    pad.load(); pad.set("FilterBeta", 0.7); pad.save(); refused = ""
except touchpad.Error as e:
    refused = str(e)
check("not writable" in refused and any("not writable" in n for n in pad.notes()), "touchpad: a settings file that is not writable is reported")
os.chmod(OWN, 0o664)
open(os.environ["SL7_IPTSD"], "wb").write(b"an older daemon")
check(any("only applies the click settings" in n for n in pad.notes()), "touchpad: an iptsd that does not apply everything while running is reported")

# ---------------------------------------------------------------------------------------------- speakers
GRAPH = os.environ["SL7_AUDIO_GRAPH"]
installed = os.path.expanduser("~/.config/sl7-audio/speaker-graph.conf")
original = read(installed) if os.path.exists(installed) and '"Taper"' in read(installed) else SAMPLE_GRAPH
open(GRAPH, "w").write(original)
spk = speakers.Speakers()
check(spk.available()[0] and spk.value("Enable") is True and all(spk.values.get(k) is not None for k in spk.settings),
      f"speakers: all {len(spk.settings)} controls are read from the graph file ({'the installed one' if original != SAMPLE_GRAPH else 'a sample'})")

before = spk.value("Bass limit")
spk.set("Bass limit", 45); spk.save()
now = read(GRAPH)
diff = [(x, y) for x, y in zip(original.split("\n"), now.split("\n")) if x != y]
check(len(diff) == 1 and '"Bass limit"' in diff[0][1] and "= 45.0" in diff[0][1] and diff[0][0].split("#")[1:] == diff[0][1].split("#")[1:]
      and len(original.split("\n")) == len(now.split("\n")) and spk.sent == [("Bass limit", 45.0)],
      "speakers: a change rewrites one value in the graph file, comment and all else as they were, and goes to the running filter")
kept = subprocess.run(["sed", "-n", r's/^ *"Bass limit" *= *\(-\{0,1\}[0-9][0-9.]*\).*/\1/p', GRAPH], capture_output=True, text=True).stdout.strip()
check(kept == "45.0", f"speakers: audio/install.sh finds the value to keep in the rewritten file ({kept})")

spk.sent.clear(); spk.dry_position = 0.40
taper = spk.value("Taper")
spk.set("Taper", 3.0); spk.save()
up = list(spk.sent)
loud_before, loud_after = 0.40 ** taper, spk.dry_position ** 3.0
spk.sent.clear()
spk.set("Taper", taper); spk.save()
down = list(spk.sent)
check(up[0][0] == "Taper" and up[1][0] == "volume" and abs(loud_before - loud_after) / loud_before < 0.02
      and down[0][0] == "volume" and down[1][0] == "Taper" and abs(spk.dry_position - 0.40) < 0.005,
      f"speakers: the volume curve {taper:g} -> 3 moves the slider 40% -> {up[1][1] * 100:.0f}% after the curve (same loudness), "
      f"and back the slider goes down first")

spk.sent.clear()
spk.set("Stages", 27); spk.set("Enable", False); spk.set("Trim", 0); spk.set("Output gain", 0); spk.save()
check('"Stages"       = 27.0' in read(GRAPH) and re.search(r'"Enable"\s+= 0\.0', read(GRAPH)) and '"Trim"         = -4.0' in read(GRAPH)
      and sorted(k for k, _ in spk.sent) == ["Enable", "Stages"],
      "speakers: stages and the switch are written and sent; what the installer sets cannot be changed here")
spk.reset_all(); spk.save()
check(read(GRAPH) == original.replace('"Bass limit"   = 45.0', '"Bass limit"   = 60.0') or read(GRAPH) == original
      or all(spk.value(k) == spk.default(k) for k in spk.settings if spk.settings[k].kind != schema.INFO),
      "speakers: reset puts every control back to the defaults of the installer")
os.remove(GRAPH)
check(not speakers.Speakers().available()[0], "speakers: without the graph file the page says that the tuning is not installed")

# missing is something to do (the speaker tuning is the second step of an installation); taken out is a choice
from sl7_settings import status      # noqa: E402
missing = speakers.Speakers()
row = [r for r in status.facts({"touchpad": pad, "speakers": missing, "camera": camera.Camera()}) if r[0] == "Speaker tuning"][0]
check(not missing.removed_by_choice() and row[2] is False and "install.sh audio" in row[1] and "optional" not in row[1],
      f"speakers: never installed, the Status page asks for it ({row[1]})")
open(speakers.BY_CHOICE, "w").close()             # what audio/install.sh remove leaves
row = [r for r in status.facts({"touchpad": pad, "speakers": missing, "camera": camera.Camera()}) if r[0] == "Speaker tuning"][0]
check(missing.removed_by_choice() and row[2] is None and "taken out" in row[1],
      f"speakers: taken out with install.sh audio remove, the Status page says so and does not ask ({row[1]})")
os.remove(speakers.BY_CHOICE)

# ---------------------------------------------------------------------------------------------- camera
TUNING = os.environ["SL7_CAMERA_TUNING"]
REPO_TUNING = os.path.join(REPO, "libcamera/tuning/ov02c10.yaml")
original = read(REPO_TUNING)
open(TUNING, "w").write(original)
cam = camera.Camera()
values = {k: cam.value(k) for k in cam.settings}
wrong = [k for k, s in cam.settings.items() if not cam.present(k) or (s.kind == schema.NUMBER and not s.lo <= values[k] <= s.hi)
         or (s.kind == schema.CHOICE and values[k] not in [c[0] for c in s.choices])]
check(not wrong and values["Agc.exposureValue"] == -0.5 and values["Agc.flickerPeriod"] == 8333 and values["Denoise.temporalChromaStrength"] == 0.75,
      f"camera: all {len(values)} values are found in the tuning of this repository and lie in the ranges the window offers {wrong or ''}")
check(cam.text() == original and not cam.marks, "camera: read and written back unchanged, the tuning is the same byte for byte")

try:
    import yaml
    load = lambda t: yaml.load(t, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))      # noqa: E731
except ImportError:
    yaml = None

cam.set("Agc.exposureValue", -0.2); cam.set("Agc.flickerPeriod", 10000); cam.save()
now = read(TUNING)
a, b = original.split("\n"), now.split("\n")
changed = [(x, y) for x, y in zip(a, b) if x != y]
added = [y for y in b if y not in a]
check(len(b) == len(a) + 3 and sum("exposureValue: -0.2" in y or "flickerPeriod: 10000" in y for y in added) == 2
      and "# sl7-settings: Agc.exposureValue = -0.2 (default -0.5)" in now and "# sl7-settings: Agc.flickerPeriod = 10000 (default 8333)" in now
      and now.rstrip().endswith("...") and cam.needs_restart,
      "camera: two changed values are two changed lines, plus the note of what they replaced in front of the end mark")
if yaml:
    x, y = load(original), load(now)
    agc_x = next(e["Agc"] for e in x["algorithms"] if "Agc" in e); agc_y = next(e["Agc"] for e in y["algorithms"] if "Agc" in e)
    rest_same = [e for e in x["algorithms"] if "Agc" not in e] == [e for e in y["algorithms"] if "Agc" not in e]
    check(rest_same and agc_y["exposureValue"] == -0.2 and agc_y["flickerPeriod"] == 10000
          and {k: v for k, v in agc_x.items() if k not in ("exposureValue", "flickerPeriod")} == {k: v for k, v in agc_y.items() if k not in ("exposureValue", "flickerPeriod")},
          "camera: a YAML parser reads the changed file and finds exactly those two values different")

again = camera.Camera()
check(again.value("Agc.exposureValue") == -0.2 and again.default("Agc.exposureValue") == -0.5 and again.is_set("Agc.exposureValue")
      and not again.is_set("Agc.hysteresis"), "camera: read again, the changed values and their defaults are known")

# a new version of the tuning from the repository: one default moved, one changed value now equals the new default
newer = original.replace("exposureValue: -0.5", "exposureValue: -0.3").replace("hysteresis: 0.1", "hysteresis: 0.15").replace("flickerPeriod: 8333", "flickerPeriod: 10000")
merged = camera.keep(now, newer)
open(TUNING, "w").write(merged)
m = camera.Camera()
check(m.value("Agc.exposureValue") == -0.2 and m.default("Agc.exposureValue") == -0.3 and m.value("Agc.hysteresis") == 0.15
      and m.value("Agc.flickerPeriod") == 10000 and not m.is_set("Agc.flickerPeriod") and list(m.marks) == ["Agc.exposureValue"],
      "camera: carried into a newer tuning, the changed value stays, unchanged ones follow the repository, and a change that "
      "is the new default is no change anymore")
check(camera.keep(original, newer) == newer and camera.keep(now, original) == now,
      "camera: carrying over nothing gives the new tuning as it is; carrying over into the same tuning changes nothing")

open(TUNING, "w").write(now)
cam.load(); cam.reset_all(); cam.save()
check(read(TUNING) == original, "camera: reset gives back the tuning of the repository byte for byte")

cam.set("Denoise.temporalMotionLow", 5.0)
a = (cam.value("Denoise.temporalMotionLow"), cam.value("Denoise.temporalMotionHigh"))
cam.set("Denoise.temporalMotionHigh", 2.0)
b = (cam.value("Denoise.temporalMotionLow"), cam.value("Denoise.temporalMotionHigh"))
check(a == (5.0, 5.0) and b == (2.0, 2.0), f"camera: the low motion threshold never ends up above the high one {a} {b}")
cam.load()

if yaml:
    cam.lines[cam.lines.index("  - Agc:")] = "  - Agc: [unclosed"
    try:
        cam.set("Agc.hysteresis", 0.2); cam.lines.append("x"); cam.save(); refused = ""
    except camera.Error as e:
        refused = str(e)
    check("nothing was written" in refused and read(TUNING) == original, "camera: a file that a YAML parser cannot read is not written")
    cam.load()

os.chmod(TUNING, 0o444)
try:
    cam.set("Agc.hysteresis", 0.2); cam.save(); refused = ""
except camera.Error as e:
    refused = str(e)
check("install.sh gui" in refused and any("install.sh gui" in n for n in cam.notes()), "camera: a tuning file that is not writable is reported with what to run")
os.chmod(TUNING, 0o664)
r = subprocess.run([sys.executable, "-I", os.path.join(REPO, "gui/sl7-settings"), "--keep-camera", TUNING, REPO_TUNING], capture_output=True, text=True)
check(r.returncode == 0 and r.stdout == original, "camera: sl7-settings --keep-camera, as install.sh calls it, prints the merged tuning")

shutil.rmtree(TMP)
print("FAILED" if bad else "ALL OK")
sys.exit(1 if bad else 0)
