#!/usr/bin/python3 -I
"""Send click thresholds and tick strength straight to the haptic touchpad: for experiments.

    sudo tools/haptic.py click 110          press threshold in grams (release follows 55 g below)
    sudo tools/haptic.py click 130 70       press and release threshold
    sudo tools/haptic.py strength 35        tick strength, 0 (none) to 100
    tools/haptic.py                         show what the pad offers

For everyday use there is sl7-touchpad (no sudo, kept across reboots, with the adaptive thresholds of
Windows). This tool talks to the device itself, which is what found out how the pad works; with
ClickForce set, iptsd sends thresholds of its own whenever the situation on the pad changes, so a
"click" from here lasts only until then. Without it, both settings last until the pad resets (reboot,
resume).

Click thresholds. The firmware decides when a press becomes a click, and takes its press and release
thresholds from the host: on Windows, Microsoft's touchpad processor sends them whenever they change, in
the 63-byte vendor feature report with usage 0xFF00:0xC9 (report 9 on the Surface Laptop 7):
    8e a8  <press, u16 little endian, grams>  <release, u16, grams>  <gesture flag>  <palm state>  0...
Its table for one finger is 110/55, 150/95 and 190/135 g for the three levels of the Windows setting.
Left alone, the firmware uses 150/95. (The standard HID setting for this, Button Press Threshold, is in
the descriptor too; the firmware acknowledges it and ignores it.)

Tick strength: HID feature report Haptics page 0x0E, usage 0x23.

Nothing can be read back: the pad answers reads of these reports with its defaults or leftover bytes.
Background: docs/engineering-log.md, 2026-12-10 night and 2026-12-11.
"""
import fcntl
import glob
import os
import sys

INTENSITY = (0x000E, 0x23)
FEEDBACK = (0xFF00, 0xC9)
CLICK_THRESHOLDS = (0x8E, 0xA8)


def features(desc):
    """{(page, usage): (report id, logical min, logical max, payload bytes of the whole report)} for Feature fields"""
    g = dict(page=0, lmin=0, lmax=0, size=0, count=0, id=0)
    stack, usages, found, bits, i = [], [], {}, {}, 0
    while i < len(desc):
        p = desc[i]
        i += 1
        if p == 0xFE:                                   # long item
            i += 2 + desc[i]
            continue
        n = p & 3
        n = 4 if n == 3 else n
        typ, tag = (p >> 2) & 3, p >> 4
        data = desc[i:i + n]
        i += n
        u = int.from_bytes(data, "little")
        s = int.from_bytes(data, "little", signed=True) if data else 0
        if typ == 1:                                    # global
            key = {0: "page", 1: "lmin", 2: "lmax", 7: "size", 8: "id", 9: "count"}.get(tag)
            if key:
                g[key] = u if key in ("page", "size", "id", "count") else s
            elif tag == 10:
                stack.append(dict(g))
            elif tag == 11 and stack:
                g = stack.pop()
        elif typ == 2 and tag == 0:                     # local: usage, with its own page if 4 bytes long
            usages.append((u >> 16, u & 0xFFFF) if n == 4 else (g["page"], u))
        elif typ == 0:                                  # main
            if tag == 11:                               # Feature
                bits[g["id"]] = bits.get(g["id"], 0) + g["size"] * g["count"]
                if usages:
                    found.setdefault(usages[0], (g["id"], g["lmin"], g["lmax"]))
            usages = []
    return {k: (rid, lo, hi, (bits[rid] + 7) // 8) for k, (rid, lo, hi) in found.items()}


def find_pad():
    for d in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        try:
            desc = open(os.path.join(d, "device", "report_descriptor"), "rb").read()
        except OSError:
            continue
        f = features(desc)
        if INTENSITY in f or FEEDBACK in f:
            name = ""
            for line in open(os.path.join(d, "device", "uevent")):
                if line.startswith("HID_NAME="):
                    name = line.strip().split("=", 1)[1]
            return "/dev/" + os.path.basename(d), name, f
    raise SystemExit("no haptic touchpad found")


def set_feature(dev, report):
    if os.geteuid() != 0:
        raise SystemExit("this needs root: run it with sudo")
    fd = os.open(dev, os.O_RDWR)
    try:
        # HIDIOCSFEATURE(len) = _IOWR('H', 6, len): the report id, then the payload
        fcntl.ioctl(fd, (3 << 30) | (len(report) << 16) | (ord("H") << 8) | 6, bytearray(report))
    finally:
        os.close(fd)


def main():
    a = sys.argv[1:]
    dev, name, f = find_pad()
    inten, fb = f.get(INTENSITY), f.get(FEEDBACK)
    if not a:
        print(f"{dev}  {name}")
        if fb:
            print(f"  click force: thresholds in grams through feature report {fb[0]} ({fb[3]} bytes)")
        if inten:
            print(f"  tick strength: feature report {inten[0]}, {inten[1]} to {inten[2]}")
        print("to set: sudo tools/haptic.py click PRESS [RELEASE]   or   sudo tools/haptic.py strength N")
        return
    try:
        nums = [int(x) for x in a[1:]]
    except ValueError:
        raise SystemExit(__doc__)
    if a[0] == "strength" and len(nums) == 1:
        if not inten:
            raise SystemExit("this pad has no tick strength setting")
        if not inten[1] <= nums[0] <= inten[2]:
            raise SystemExit(f"{nums[0]} is outside {inten[1]} to {inten[2]}")
        set_feature(dev, [inten[0], nums[0]])
        print(f"tick strength set to {nums[0]}; press the pad to feel it")
    elif a[0] == "click" and len(nums) in (1, 2):
        if not fb or fb[3] < 8:
            raise SystemExit("this pad has no host feedback report (usage ff00:c9)")
        press = nums[0]
        release = nums[1] if len(nums) == 2 else max(press - 55, 20)
        # Microsoft's own table runs from 110 to 400 g for the press and 20 to 289 g for the release
        if not 60 <= press <= 400 or not 10 <= release <= press - 10:
            raise SystemExit("press must be 60 to 400 g, release 10 g to 10 g below the press")
        payload = [*CLICK_THRESHOLDS, press & 0xFF, press >> 8, release & 0xFF, release >> 8, 0, 0]
        set_feature(dev, [fb[0]] + payload + [0] * (fb[3] - len(payload)))
        print(f"click thresholds sent: press {press} g, release {release} g; press the pad to feel it")
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
