#!/usr/bin/python3 -I
"""Record the touchpad for the touch-down / lift-off / slow-motion analysis (engineering log, 2026-12-04).

Run as root, in a terminal you can see while using the touchpad:

    sudo tools/capture-feel.py        # about four minutes; each gesture is prompted
    sudo tools/capture-feel.py palm   # about three minutes: thumbs and palms (engineering log, 2026-12-11)
    sudo tools/capture-feel.py flick  # about a minute and a half: quick two- and three-finger flicks

It only listens. tools/capture2.sh uses iptsd-dump, which switches the touchpad back to its
single-touch mode when it stops (Runner::run), after which the running iptsd receives nothing until
it is restarted. This recorder reads the same hidraw node next to iptsd, never sets a mode, and
stamps every report with the monotonic clock, which iptsd-dump does not.

Files, written to captures/ (ignored by git) and handed to the invoking user (palm-<time>.* for the
palm session):
  feel-<time>.bin         every raw HID report, in iptsd-dump's format (iptsd-replay reads it)
  feel-<time>.idx         one line per record of the .bin: ordinal, kind, time, size, report id,
                          the device's own 16-bit timestamp, byte offset
  feel-<time>.evdev.tsv   what reached the kernel's input nodes of the touchpad (iptsd's virtual
                          touchpad and the firmware's raw nodes), plus the phase markers
  feel-<time>.meta.json   device, kernel, iptsd configuration, phases with their times, counts

Only the touchpad's own nodes are read (HID 045E:0C9F and input devices named after it); no
keyboard input is recorded. Times are CLOCK_MONOTONIC seconds in all files.
"""
import errno, fcntl, glob, json, math, os, select, struct, sys, time

HID_ID = "0001:0000045E:00000C9F"
NAME_TAG = "0C9F"                    # input device names of the touchpad contain the product id

HIDIOCGRDESCSIZE = 0x80044801        # _IOR('H', 1, int)
HIDIOCGRAWINFO = 0x80084803          # _IOR('H', 3, struct hidraw_devinfo)
EVIOCSCLOCKID = 0x400445A0           # _IOW('E', 0xa0, int)
CLOCK_MONOTONIC = 1
EV_FMT = "llHHi"                     # struct input_event on 64-bit
EV_SIZE = struct.calcsize(EV_FMT)


# The palm session: what a flat thumb and a resting palm look like to the contact finder, what force they
# put on the pad, and what reaches libinput while they are there.
PALM_PHASES = [
    ("rest", "Hands OFF the touchpad.", 3),
    ("thumb-tip-click", "Click about 5 times with the TIP or side of your thumb, the way you normally would. "
                        "(Real clicks: keep the pointer over this terminal.)", 10),
    ("thumb-flat-click", "Lay your thumb FLAT on the pad and press to click, about 5 times. Lift between presses.", 12),
    ("thumb-flat-rest", "Lay your thumb flat near the bottom of the pad and just REST it there. No pressing.", 6),
    ("thumb-drag", "Press and HOLD a click with a FLAT thumb, move your index finger around, release the thumb. "
                   "About 3 times.", 16),
    ("thumb-rest-point", "Rest the flat thumb at the bottom WITHOUT pressing and move the pointer with your index finger.", 10),
    ("palm-rest", "Rest the heel of your hand on the pad the way it lands while typing. Hold, lift, and repeat "
                  "with more and with less palm, each hand in turn.", 14),
    ("palm-point-light", "Rest a LITTLE palm on the pad and move the pointer around with a finger.", 12),
    ("palm-point-heavy", "Rest a LOT of palm on the pad and move the pointer around with a finger.", 12),
    ("palm-click", "With a palm resting on the pad, click with a finger about 5 times.", 10),
    ("typing", "Type on the keyboard the way you normally do, palms where they fall. Do not use the pad on purpose. "
               "(Keys are not recorded.)", 12),
    ("palm-press", "Lean on the pad with your palm ALONE, as hard as it ever gets by accident, about 3 times.", 8),
]


def hidiocgfeature(length):          # _IOC(_IOC_WRITE | _IOC_READ, 'H', 7, length)
    return 0xC0000000 | (length << 16) | 0x4807


# name, instruction, seconds
PHASES = [
    ("rest", "Hands OFF the touchpad.", 3),
    ("land-hold-lift", "ONE finger: touch down, hold completely STILL for 2 seconds, lift straight up. "
                       "Repeat, at a different spot each time.", 24),
    ("land-hold-lift-light", "The same with a LIGHT touch: land softly, hold still for 2 seconds, lift.", 14),
    ("hold-still", "Rest ONE finger on the pad and keep it perfectly still.", 6),
    ("slow-horizontal", "ONE finger: drag SLOWLY left to right, about 5 seconds per pass. Lift, go back, repeat.", 16),
    ("slow-vertical", "ONE finger: drag SLOWLY top to bottom, about 4 seconds per pass. Lift, go back, repeat.", 14),
    ("slow-circles", "ONE finger: draw slow circles, about 3 seconds each, without lifting.", 10),
    ("targets", "Use the pointer for real: move to a small target (a button, a letter), stop on it, lift. "
                "Repeat on different targets.", 24),
    ("normal", "ONE finger: move the pointer around normally, lifting and re-touching.", 8),
    ("click", "Rest ONE finger and press to CLICK about once per second, trying not to move the pointer. "
              "(Real clicks: keep the pointer over this terminal.)", 10),
    ("scroll-flick", "TWO fingers: scroll and flick so that the page coasts, up and down.", 10),
    ("scroll-slow", "TWO fingers: scroll slowly, stop precisely, lift. Repeat.", 10),
    ("taps", "Tap lightly with ONE finger about once per second, at different spots.", 8),
    # The two below are for the tracker's ceiling on frame-to-frame matches ([Contacts] RepositionCeiling): a
    # finger that lands in the frame in which another one leaves, and what a palm does to the contacts.
    ("taps-alternate", "TWO fingers far apart, one of each hand is easiest: tap in turn, left, right, left, right, "
                       "as FAST as you can, like drumming. One should land as the other leaves.", 10),
    ("palm", "Rest the heel of your hand on the pad the way it lands while typing and move the pointer with a "
             "finger. Now and then lean on the palm, lift it, and put it back.", 14),
]


# The flick session: flicks as they come and flicks done with care, to see what differs. With libinput-utils
# installed, what libinput makes of them is recorded too (flick-<time>.libinput.txt, the touchpad only).
FLICK_PHASES = [
    ("rest", "Hands OFF the touchpad.", 3),
    ("two-natural", "TWO fingers: quick scroll flicks up and down, the way you do them without thinking. Sloppy ones included.", 14),
    ("two-careful", "TWO fingers: the same flicks with care: both fingers down first, then move, lift together.", 12),
    ("three-natural", "THREE fingers: quick swipes left, right and up, the way you do them without thinking.", 16),
    ("three-careful", "THREE fingers: the same swipes with care: all three down first, then move, lift together.", 14),
    ("slow-starts", "Slow starts: two fingers resting, then scroll very slowly; then the same with three fingers. Repeat.", 14),
]

SETS = {"feel": PHASES, "palm": PALM_PHASES, "flick": FLICK_PHASES}


def parse_reports(desc):
    """Walk a HID report descriptor: {(kind, report id): {"bits": n, "usages": {(page, usage), ...}}}."""
    reports = {}
    page = rid = rsize = rcount = 0
    usages = []
    i = 0
    while i < len(desc):
        b = desc[i]
        i += 1
        if b == 0xFE:                               # long item: size, tag, data
            i += 2 + desc[i]
            continue
        n = (0, 1, 2, 4)[b & 3]
        tag = b & 0xFC
        data = int.from_bytes(desc[i:i + n], "little")
        i += n
        if tag == 0x04:
            page = data
        elif tag == 0x84:
            rid = data
        elif tag == 0x74:
            rsize = data
        elif tag == 0x94:
            rcount = data
        elif tag == 0x08:                           # usage; four bytes carry their own page
            usages.append((data >> 16, data & 0xFFFF) if n == 4 else (None, data))
        elif tag in (0x80, 0x90, 0xB0):             # input, output, feature
            kind = {0x80: "input", 0x90: "output", 0xB0: "feature"}[tag]
            r = reports.setdefault((kind, rid), {"bits": 0, "usages": set()})
            r["bits"] += rsize * rcount
            r["usages"].update((page if p is None else p, u) for p, u in usages)
            usages = []
        elif tag in (0xA0, 0xC0):                   # collection, end collection
            usages = []
    return reports


def ipts_reports(desc):
    """(metadata report id, its size in bytes) and the ids of the heatmap ("touch data") reports,
    by the rules of iptsd's src/ipts/protocol/descriptor.hpp."""
    meta = None
    touch = []
    for (kind, rid), r in sorted(parse_reports(desc).items()):
        if kind == "feature" and (0x0D, 0x63) in r["usages"]:
            meta = (rid, math.ceil(r["bits"] / 8))
        if kind == "input" and (0x0D, 0x56) in r["usages"] and (0x0D, 0x61) in r["usages"]:
            touch.append(rid)
    return meta, touch


def find_hidraw():
    for h in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        try:
            if "HID_ID=" + HID_ID in open(h + "/device/uevent").read():
                return "/dev/" + os.path.basename(h), h + "/device/report_descriptor"
        except OSError:
            pass
    return None, None


def find_input_nodes():
    nodes, name = {}, None
    for line in open("/proc/bus/input/devices"):
        if line.startswith("N:"):
            name = line.split('"')[1]
        elif line.startswith("H:") and name and NAME_TAG in name:
            ev = [h for h in line.split("=", 1)[1].split() if h.startswith("event")]
            if ev:
                nodes["/dev/input/" + ev[0]] = name
    return nodes


def iptsd_cmdline(hidraw):
    for p in glob.glob("/proc/[0-9]*"):
        try:
            if open(p + "/comm").read().strip() == "iptsd":
                cmd = open(p + "/cmdline").read().replace("\0", " ").strip()
                if hidraw in cmd:
                    return cmd
        except OSError:
            pass
    return None


class Recorder:
    """Writes the reports of one hidraw descriptor and the events of some evdev descriptors."""

    def __init__(self, base, hid_fd, ev_fds, header, touch_ids):
        self.hid_fd = hid_fd
        self.ev_fds = ev_fds                         # fd -> short device number
        self.touch_ids = set(touch_ids)
        self.bin = open(base + ".bin", "wb")
        self.idx = open(base + ".idx", "w")
        self.ev = open(base + ".evdev.tsv", "w")
        self.bin.write(header)
        self.offset = len(header)
        self.n = 0
        self.by_id = {}
        self.touch_frames = 0
        self.touch_times = []
        self.ev_counts = {d: 0 for d in ev_fds.values()}
        self.idx.write("# header_bytes=%d  columns: ordinal kind(F=feature R=read) t_monotonic size report_id "
                       "device_timestamp offset\n" % len(header))
        self.ev.write("# E <device> <t_monotonic> <type> <code> <value>   |   M <t_monotonic> <start|end> <phase>\n")

    def record(self, kind, data, t):
        """One dump record: u64 size, then the bytes (what iptsd's Capture device writes)."""
        rid = data[0] if data else -1
        dts = int.from_bytes(data[1:3], "little") if len(data) >= 3 else -1
        self.idx.write("%d %s %.6f %d %d %d %d\n" % (self.n, kind, t, len(data), rid, dts, self.offset))
        self.bin.write(struct.pack("<Q", len(data)))
        self.bin.write(data)
        self.offset += 8 + len(data)
        self.n += 1
        if kind == "R":
            self.by_id[rid] = self.by_id.get(rid, 0) + 1
            if rid in self.touch_ids:
                self.touch_frames += 1
                self.touch_times.append(t)

    def mark(self, what, phase):
        self.ev.write("M\t%.6f\t%s\t%s\n" % (time.monotonic(), what, phase))
        self.ev.flush()
        self.idx.flush()
        self.bin.flush()

    def pump(self, until):
        """Read everything that arrives until the deadline."""
        fds = [self.hid_fd] + list(self.ev_fds)
        while True:
            left = until - time.monotonic()
            if left <= 0:
                return
            ready, _, _ = select.select(fds, [], [], min(left, 0.25))
            for fd in ready:
                if fd == self.hid_fd:
                    while True:                      # one report per read
                        try:
                            data = os.read(fd, 65536)
                        except BlockingIOError:
                            break
                        except OSError as e:
                            if e.errno in (errno.EAGAIN, errno.EINTR):
                                break
                            raise
                        if not data:
                            break
                        self.record("R", data, time.monotonic())
                else:
                    try:
                        data = os.read(fd, EV_SIZE * 256)
                    except (BlockingIOError, InterruptedError):
                        continue
                    dev = self.ev_fds[fd]
                    for i in range(0, len(data) - EV_SIZE + 1, EV_SIZE):
                        sec, usec, typ, code, val = struct.unpack_from(EV_FMT, data, i)
                        self.ev.write("E\t%d\t%.6f\t%d\t%d\t%d\n" % (dev, sec + usec / 1e6, typ, code, val))
                        self.ev_counts[dev] += 1

    def close(self):
        for f in (self.bin, self.idx, self.ev):
            f.flush()
            os.fsync(f.fileno())
            f.close()

    def frame_interval_ms(self):
        """Median spacing of heatmap reports within a touch (gaps above 50 ms separate touches)."""
        d = sorted(b - a for a, b in zip(self.touch_times, self.touch_times[1:]) if b - a < 0.05)
        return d[len(d) // 2] * 1000 if d else None


def show(text):
    sys.stdout.write("\r" + text.ljust(78))
    sys.stdout.flush()


def run_phases(rec, phases, grace, done):
    """Appends to done as it goes, so that an interrupted recording keeps the phases it finished."""
    for name, text, secs in phases:
        print("\n>>> NEXT: " + text)
        for n in range(grace, 0, -1):
            show("    starting in %d ..." % n)
            rec.pump(time.monotonic() + 1.0)
        start = time.monotonic()
        rec.mark("start", name)
        frames0 = rec.touch_frames
        end = start + secs
        while end - time.monotonic() > 0:
            show("    GO   %2d s left      (touch frames in this phase: %d)" %
                 (math.ceil(end - time.monotonic()), rec.touch_frames - frames0))
            rec.pump(min(end, time.monotonic() + 0.5))
        rec.mark("end", name)
        done.append({"name": name, "text": text, "start": start, "end": time.monotonic(),
                     "touch_frames": rec.touch_frames - frames0})
        show("    done   (%d touch frames)" % (rec.touch_frames - frames0))
        print()


def main():
    session = sys.argv[1] if len(sys.argv) > 1 else "feel"
    if session not in SETS:
        sys.exit("usage: sudo %s [%s]" % (sys.argv[0], "|".join(SETS)))
    plan = SETS[session]
    if os.geteuid() != 0:
        sys.exit("run this as root: sudo %s" % " ".join(sys.argv))
    here = os.path.dirname(os.path.abspath(__file__))
    out_dir = os.environ.get("CAPTURE_DIR") or os.path.join(here, "..", "captures")
    out_dir = os.path.abspath(out_dir)
    grace = int(os.environ.get("CAPTURE_GRACE", "4"))

    hidraw, desc_path = find_hidraw()
    if not hidraw:
        sys.exit("touchpad hidraw node (HID %s) not found" % HID_ID)
    daemon = iptsd_cmdline(hidraw)
    if not daemon:
        sys.exit("iptsd is not running on %s, so the touchpad sends no heatmaps. Check ./install.sh status" % hidraw)
    nodes = find_input_nodes()
    if not any(n.startswith("IPTSD Virtual Touchpad") for n in nodes.values()):
        sys.exit("no IPTSD Virtual Touchpad input device found. Check ./install.sh status")

    desc = open(desc_path, "rb").read()
    meta_report, touch_ids = ipts_reports(desc)
    if not meta_report or not touch_ids:
        sys.exit("the HID descriptor has no IPTS metadata or touch data reports (%r, %r)" % (meta_report, touch_ids))

    hid_fd = os.open(hidraw, os.O_RDWR | os.O_NONBLOCK)
    devinfo = bytearray(8)
    fcntl.ioctl(hid_fd, HIDIOCGRAWINFO, devinfo, True)
    size = bytearray(4)
    fcntl.ioctl(hid_fd, HIDIOCGRDESCSIZE, size, True)
    if int.from_bytes(size, "little") != len(desc):
        sys.exit("descriptor size mismatch: sysfs %d, ioctl %d" % (len(desc), int.from_bytes(size, "little")))
    feature = bytearray(meta_report[1] + 1)
    feature[0] = meta_report[0]
    fcntl.ioctl(hid_fd, hidiocgfeature(len(feature)), feature, True)     # a read; iptsd-check-device does the same

    ev_fds, ev_names, clock = {}, {}, "monotonic"
    for k, (path, name) in enumerate(sorted(nodes.items())):
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        try:
            fcntl.ioctl(fd, EVIOCSCLOCKID, struct.pack("i", CLOCK_MONOTONIC))
        except OSError:
            clock = "realtime"
        ev_fds[fd] = k
        ev_names[k] = {"path": path, "name": name}

    os.makedirs(out_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    base = os.path.join(out_dir, session + "-" + stamp)
    header = bytes(devinfo) + struct.pack("<I", len(desc)) + desc       # hidraw_devinfo, u32 size, descriptor
    rec = Recorder(base, hid_fd, ev_fds, header, touch_ids)
    rec.record("F", bytes(feature), time.monotonic())                   # iptsd's first get_feature: the metadata

    total = sum(p[2] for p in plan) + grace * len(plan)
    print("Touchpad recording: %d phases, about %d min %02d s. Nothing but the touchpad is recorded." %
          (len(plan), total // 60, total % 60))
    print("Each instruction is shown first, then a %d s countdown, then GO. Keep this terminal visible." % grace)
    print("raw device %s, iptsd: %s" % (hidraw, daemon))
    for k, d in ev_names.items():
        print("  input %d = %s (%s)" % (k, d["name"], d["path"]))
    print("output: %s.*" % base)

    # what libinput makes of the virtual touchpad's events, when its debug tool is there (libinput-utils)
    li = None
    if session == "flick":
        vt = next((d["path"] for d in ev_names.values() if d["name"].startswith("IPTSD Virtual Touchpad")), None)
        try:
            import subprocess
            li = subprocess.Popen(["libinput", "debug-events", "--device", vt], stdout=open(base + ".libinput.txt", "w"),
                                  stderr=subprocess.STDOUT)
            time.sleep(0.3)
            if li.poll() is not None:
                li = None
        except OSError:
            li = None
        print("libinput's view: " + ("recorded too" if li else "not recorded (sudo dnf install libinput-utils adds it)"))
        if li is None:
            try: os.remove(base + ".libinput.txt")
            except OSError: pass

    interrupted = False
    phases = []
    try:
        run_phases(rec, plan, grace, phases)
    except KeyboardInterrupt:
        interrupted = True
        print("\ninterrupted: keeping what was recorded so far")
    rec.close()
    if li is not None:
        li.terminate()
        try: li.wait(timeout=3)
        except Exception: li.kill()

    conf = {}
    for p in sorted(glob.glob("/etc/iptsd.conf") + glob.glob("/etc/iptsd.d/*.conf") + ["/etc/libinput/local-overrides.quirks"]):
        try:
            conf[p] = open(p).read()
        except OSError:
            pass
    interval = rec.frame_interval_ms()
    meta = {
        "started": stamp, "session": session, "kernel": os.uname().release, "hidraw": hidraw, "iptsd": daemon,
        "devinfo": list(struct.unpack("<Ihh", bytes(devinfo))), "descriptor_bytes": len(desc),
        "metadata_report": {"id": meta_report[0], "bytes": meta_report[1]}, "touch_report_ids": touch_ids,
        "evdev": ev_names, "evdev_clock": clock, "config": conf, "phases": phases, "interrupted": interrupted,
        "records": rec.n, "reports_by_id": rec.by_id, "touch_frames": rec.touch_frames,
        "frame_interval_ms": interval, "evdev_events": rec.ev_counts,
    }
    with open(base + ".meta.json", "w") as f:
        json.dump(meta, f, indent=1)

    uid, gid = os.environ.get("SUDO_UID"), os.environ.get("SUDO_GID")
    for p in [out_dir] + glob.glob(base + ".*"):
        if uid and gid:
            os.chown(p, int(uid), int(gid))
        if os.path.isfile(p):
            os.chmod(p, 0o644)

    print("\n%d reports, %d of them heatmap frames%s" %
          (rec.n - 1, rec.touch_frames, ", one every %.1f ms within a touch" % interval if interval else ""))
    for k, d in ev_names.items():
        print("  %-34s %6d events" % (d["name"], rec.ev_counts[k]))
    raw_pointer = sum(rec.ev_counts[k] for k, d in ev_names.items()
                      if d["name"].endswith("Mouse") or d["name"].endswith(NAME_TAG + " Touchpad"))
    if rec.touch_frames == 0:
        print("PROBLEM: no heatmap frames arrived. The touchpad is not in multitouch mode; nothing useful was recorded.")
    elif raw_pointer:
        print("NOTE: the firmware's own Mouse/Touchpad nodes reported %d events (they should be silent under iptsd)." % raw_pointer)
    else:
        print("Looks complete." if not interrupted else "Partial recording.")
    for p in sorted(glob.glob(base + ".*")):
        print("  %s  (%.1f MB)" % (p, os.path.getsize(p) / 1e6))
    return 0 if rec.touch_frames and not interrupted else 1


if __name__ == "__main__":
    sys.exit(main())
