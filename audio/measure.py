#!/usr/bin/python3 -I
"""Acoustic measurements of the built-in speakers with a USB microphone. Plays through the installed
speaker sink (sl7_speaker) and records the microphone; pure standard library.

    measure.py noise [--mic-volume 45%]                       3 s of silence: the microphone's floor
    measure.py run PLAN.json RESULT.json [--mic-volume 45%]   play the plan's tone bursts, analyse each

A plan is JSON:
    { "enable": 0|1,            plugin processing off (volume only: the raw speaker path) or on
      "volume_db": -12.0,       sink volume during the run (restored afterwards)
      "bursts": [ { "f": 100.0, "db": -12.0, "ch": "LR", "dur": 0.25 }, ... ] }
"db" is the digital level of the tone in dBFS, "ch" one of L, R, LR. Bursts are played in order after a
sync burst; each is analysed for its level at the microphone, harmonics 2 to 5 and everything else.

Stepped tones instead of a continuous sweep, because the questions are about distortion at known levels
as much as about the response, and because the analysis is then a projection per burst, no FFT.
The sink volume and the plugin's Enable control are always put back, also on Ctrl-C or an error.
"""
import argparse
import json
import math
import os
import re
import signal
import struct
import subprocess
import sys
import tempfile
import time
import wave

FS = 48000
SINK = "sl7_speaker"
GAP = 0.06
FADE = 0.010
SYNC = dict(f=1500.0, dur=0.12)


def sh(*a, check=True):
    return subprocess.run(a, capture_output=True, text=True, check=check).stdout


def find_mic():
    for line in sh("pactl", "list", "sources", "short").splitlines():
        name = line.split("\t")[1]
        if name.startswith("alsa_input.usb-"):
            return name
    raise SystemExit("no USB microphone found (pactl list sources short)")


def sink_volume_get():
    out = sh("pactl", "get-sink-volume", SINK)
    return [int(x) for x in out.split() if x.isdigit()][:2]            # raw PulseAudio values, 65536 = 100%


def sink_volume_set_raw(vals):
    sh("pactl", "set-sink-volume", SINK, *[str(v) for v in vals])


def taper():
    """The curve of the speaker sink's slider: gain = position ^ taper (the plugin's Taper control; 3 without one)."""
    conf = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "sl7-audio", "speaker-graph.conf")
    try:
        m = re.search(r'^\s*"Taper"\s*=\s*([0-9.]+)', open(conf).read(), re.M)
    except OSError:
        m = None
    return float(m.group(1)) if m else 3.0


def sink_volume_set_db(db):
    v = int(round(65536 * (10 ** (db / 20)) ** (1 / taper())))          # the slider position that gives this gain
    sink_volume_set_raw([v, v])


def plugin_set(name, value):
    nid = None
    for o in json.loads(sh("pw-dump")):
        if ((o.get("info") or {}).get("props") or {}).get("node.name") == SINK:
            nid = o["id"]
    if nid is None:
        raise SystemExit(f"the {SINK} sink is not running (./audio/install.sh status)")
    subprocess.run(["pw-cli", "set-param", str(nid), "Props", '{ params = [ "sl7:%s" %s ] }' % (name, value)],
                   capture_output=True)


def stimulus(path, bursts, sync_db):
    """Write the stereo WAV; return the start time (s, from the sync burst's start) of every burst."""
    frames = bytearray()
    starts = []
    t = 0

    def burst(f, db, ch, dur):
        nonlocal t
        n = int(dur * FS)
        a = 10 ** (db / 20)
        nf = int(FADE * FS)
        for i in range(n):
            w = 1.0
            if i < nf:
                w = 0.5 - 0.5 * math.cos(math.pi * i / nf)
            elif i >= n - nf:
                w = 0.5 - 0.5 * math.cos(math.pi * (n - 1 - i) / nf)
            s = int(round(32767 * a * w * math.sin(2 * math.pi * f * i / FS)))
            frames.extend(struct.pack("<hh", s if "L" in ch else 0, s if "R" in ch else 0))
        frames.extend(b"\0\0\0\0" * int(GAP * FS))
        t += n + int(GAP * FS)

    frames.extend(b"\0\0\0\0" * int(0.3 * FS))                       # lets the plugin's volume fade settle
    burst(SYNC["f"], sync_db, "LR", SYNC["dur"])
    frames.extend(b"\0\0\0\0" * int(0.15 * FS))
    t += int(0.15 * FS)
    for b in bursts:
        starts.append(t / FS)
        burst(b["f"], b["db"], b.get("ch", "LR"), b.get("dur", 0.25))
    frames.extend(b"\0\0\0\0" * int(0.2 * FS))
    w = wave.open(path, "wb")
    w.setnchannels(2); w.setsampwidth(2); w.setframerate(FS)
    w.writeframes(bytes(frames))
    w.close()
    return starts


def read_wav(path):
    d = open(path, "rb").read()
    i = d.find(b"data")
    raw = d[i + 8:]
    n = len(raw) // 4
    v = struct.unpack("<%dh" % (n * 2), raw[:n * 4])
    return [x / 32768.0 for x in v[0::2]]                              # the AT2020USB+ is one capsule on two channels


def record(mic, seconds=None, play=None):
    """Record the microphone while `play` (a WAV) runs through the speaker sink, or for `seconds`."""
    tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
    tmp.close()
    # no node.dont-fallback here: WirePlumber 0.5.19 then drops a capture stream with "defined target not found"
    rec = subprocess.Popen(["pw-record", "--target", mic, "--rate", str(FS),
                            "--channels", "2", "--format", "s16", tmp.name],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(0.7)
        if play:
            subprocess.run(["pw-cat", "-p", "--target", SINK, "-P", "{ node.dont-fallback = true }", play], check=True)
            time.sleep(0.5)
        else:
            time.sleep(seconds)
    finally:
        rec.send_signal(signal.SIGINT)
        rec.wait(timeout=5)
    x = read_wav(tmp.name)
    os.unlink(tmp.name)
    return x


def project(x, i0, n, f):
    """Amplitude of frequency f in x[i0:i0+n] (n should hold whole cycles)."""
    w = 2 * math.pi * f / FS
    c = s = 0.0
    for k in range(n):
        v = x[i0 + k]
        c += v * math.cos(w * k)
        s += v * math.sin(w * k)
    return 2 * math.hypot(c, s) / n


def db(v):
    return 20 * math.log10(max(v, 1e-9))


def find_onset(x):
    """Sample index where the sync burst starts: its own frequency rising well above the pre-roll."""
    blk = int(0.004 * FS)
    f = SYNC["f"]
    lv = [project(x, i, blk, f) for i in range(0, len(x) - blk, blk)]
    floor = sorted(lv[:int(0.5 / 0.004)])[int(0.25 / 0.004)]            # median of the first half second
    thr = max(floor * 8, 2e-4)
    run = 0
    for i, v in enumerate(lv):
        run = run + 1 if v > thr else 0
        if run >= 6:                                                    # 24 ms above threshold
            return (i - run + 1) * blk
    return None


def analyse(x, onset, starts, bursts):
    out = []
    for st, b in zip(starts, bursts):
        f, dur = b["f"], b.get("dur", 0.25)
        i0 = onset + int((st + 0.35 * dur) * FS)
        span = int(0.50 * dur * FS)
        cycles = max(1, int(span * f / FS))
        n = int(round(cycles * FS / f))
        if i0 + n >= len(x):
            out.append(dict(b, error="recording too short"))
            continue
        seg = x[i0:i0 + n]
        mean = sum(seg) / n
        total = math.sqrt(sum((v - mean) ** 2 for v in seg) / n)        # RMS of everything
        a1 = project(x, i0, n, f)
        harm = [project(x, i0, n, f * h) if f * h < FS / 2 - 500 else 0.0 for h in (2, 3, 4, 5)]
        thd = math.sqrt(sum(h * h for h in harm)) / a1 if a1 > 0 else 0.0
        # rub and buzz: a rattling part or a coil hitting its stop shows up as many high harmonics
        top = min(40, int((FS / 2 - 500) / f))
        buzz = math.sqrt(sum(project(x, i0, n, f * h) ** 2 for h in range(6, top + 1))) / a1 if a1 > 0 and top >= 6 else 0.0
        rest = math.sqrt(max(total ** 2 - a1 ** 2 / 2, 0.0)) / (a1 / math.sqrt(2)) if a1 > 0 else 0.0
        out.append(dict(b, level=round(db(a1), 2), h2=round(db(harm[0]), 1), h3=round(db(harm[1]), 1),
                        thd=round(100 * thd, 2), thdn=round(100 * rest, 2), buzz=round(100 * buzz, 2), peak=round(max(abs(v) for v in seg), 4)))
    return out


def cmd_noise(a):
    mic = a.mic or find_mic()
    sh("pactl", "set-source-volume", mic, a.mic_volume)
    x = record(mic, seconds=3.0)[int(0.8 * FS):]
    rms = math.sqrt(sum(v * v for v in x) / len(x))
    print(f"microphone {mic} at {a.mic_volume}: floor {db(rms):+.1f} dBFS rms, peak {db(max(abs(v) for v in x)):+.1f} dBFS")
    n = FS
    for f in (50, 100, 200, 500, 1000, 2000, 5000, 10000):
        print(f"  {f:6d} Hz: {db(project(x, 0, n, f)):+.1f} dBFS in a 1 Hz band")


def cmd_run(a):
    plan = json.load(open(a.plan))
    bursts = plan["bursts"]
    mic = a.mic or find_mic()
    sh("pactl", "set-source-volume", mic, a.mic_volume)
    if any(b["db"] > 0 or b.get("dur", 0.25) > 0.5 for b in bursts):
        raise SystemExit("refusing: a burst above 0 dBFS or longer than 0.5 s")
    saved = sink_volume_get()
    wav = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
    wav.close()
    sync_db = plan.get("sync_db", max(b["db"] for b in bursts))
    starts = stimulus(wav.name, bursts, sync_db)
    try:
        # quiet first, then the mode; on the way out the mode first, then the old volume
        sink_volume_set_db(min(plan["volume_db"], -30.0))
        plugin_set("Enable", plan["enable"])
        sink_volume_set_db(plan["volume_db"])
        time.sleep(0.3)
        x = record(mic, play=wav.name)
    finally:
        sink_volume_set_db(-40.0)
        plugin_set("Enable", 1)
        sink_volume_set_raw(saved)
        os.unlink(wav.name)
    onset = find_onset(x)
    if onset is None:
        raise SystemExit("could not find the sync burst in the recording: microphone too far, muted or too quiet")
    res = analyse(x, onset, starts, bursts)
    pk = max(abs(v) for v in x)
    json.dump(dict(plan=plan, mic=mic, mic_volume=a.mic_volume, peak=pk, results=res), open(a.result, "w"), indent=1)
    print(f"{len(res)} bursts, recording peak {db(pk):+.1f} dBFS" + ("  CLIPPED: lower --mic-volume" if pk > 0.98 else ""))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("noise", "run"):
        p = sub.add_parser(name)
        p.add_argument("--mic")
        p.add_argument("--mic-volume", default="45%")
        if name == "run":
            p.add_argument("plan")
            p.add_argument("result")
    a = ap.parse_args()
    {"noise": cmd_noise, "run": cmd_run}[a.cmd](a)


if __name__ == "__main__":
    main()
