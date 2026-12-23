#!/usr/bin/python3 -I
"""Checks for tools/sl7-touchpad-revive that need no root and touch no device.

    tools/tests/check.py

What the program reads in the kernel log, with the messages of the boot in which the pad's firmware reset
itself (2026-12-23); and whole runs of watch, show, now and test against stand-ins in a temporary directory:
a file of records for /dev/kmsg, a tree for /sys in which "unbind" and "bind" are plain files, and commands
named journalctl and systemctl. The real thing, on the real pad: sudo sl7-touchpad-revive test.
"""
import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

sys.dont_write_bytecode = True
TOOL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sl7-touchpad-revive")
PCI = "0000:00:10.1"
PAD, PAD2 = "0001:045E:0C9F.0003", "0001:045E:0C9F.0008"
passed, failed = 0, []

# The kernel's messages of 2026-12-23, as the journal and /dev/kmsg give them.
BOOT = [
    f"intel_quickspi {PCI}: enabling device (0000 -> 0002)",
    f"intel_quickspi {PCI}: THC interrupt already quiesce",
    f"input: quickspi-hid 045E:0C9F as /devices/pci0000:00/{PCI}/{PAD}/input/input6",
    f"input: quickspi-hid 045E:0C9F Mouse as /devices/pci0000:00/{PCI}/{PAD}/input/input9",
    f"input: quickspi-hid 045E:0C9F Touchpad as /devices/pci0000:00/{PCI}/{PAD}/input/input10",
    "input: MSHW0555:00 04F3:4383 Touchscreen as /devices/pci0000:00/0000:00:19.0/i2c_designware.2/i2c-2/i2c-MSHW0555:00/0018:04F3:4383.0004/input/input11",
    f"hid-generic {PAD}: input,hidraw2: <UNKNOWN> HID v0.04 Mouse [quickspi-hid 045E:0C9F] on {PCI}",
    f"input: quickspi-hid 045E:0C9F Touchpad as /devices/pci0000:00/{PCI}/{PAD}/input/input20",
    f"hid-multitouch {PAD}: input,hidraw2: <UNKNOWN> HID v0.04 Mouse [quickspi-hid 045E:0C9F] on {PCI}",
    "hid-multitouch 0018:04F3:4383.0004: input,hidraw3: I2C HID v1.00 Device [MSHW0555:00 04F3:4383] on i2c-MSHW0555:00",
]
RESET = f"intel_quickspi {PCI}: Receive DIR"
AFTER = f"intel_quickspi {PCI}: Wait Set Report Response timeout, ret:0"
REBOUND = [
    f"intel_quickspi {PCI}: THC interrupt already quiesce",
    f"input: quickspi-hid 045E:0C9F Touchpad as /devices/pci0000:00/{PCI}/{PAD2}/input/input43",
    f"intel_quickspi {PCI}: Wrong input report length: 15",
    f"hid-multitouch {PAD2}: input,hidraw2: <UNKNOWN> HID v0.04 Mouse [quickspi-hid 045E:0C9F] on {PCI}",
    f"intel_quickspi {PCI}: Runtime PM usage count underflow!",
]


def check(name, condition, detail=""):
    global passed
    if condition:
        passed += 1
    else:
        failed.append(name)
        print(f"FAIL  {name}" + (f"\n      {detail}" if detail else ""))


def load_tool():
    loader = importlib.machinery.SourceFileLoader("sl7_touchpad_revive", TOOL)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("sl7_touchpad_revive", loader))
    loader.exec_module(module)
    return module


tool = load_tool()


def fed(lines):
    log = tool.Log()
    for line in lines:
        log.feed(line)
    return log


def records(lines):
    """The lines as /dev/kmsg hands them out: a prefix, the message, the record's dictionary."""
    return "".join(f"6,{n},{n * 1000},-;{line}\n SUBSYSTEM=pci\n DEVICE=+pci:{PCI}\n" for n, line in enumerate(lines, 900))


# ---------------------------------------------------------------------------------------------------------
# What the log says.


def reading():
    log = fed(BOOT)
    check("a boot without a reset: nothing to do", not log.pending and log.resets == 0 and log.pads == {PCI: PAD},
          f"{log.pending} {log.resets} {log.pads}")
    log = fed(BOOT + [RESET, AFTER])
    check("a reset: the pad's controller is to be bound again", log.pending == {PCI} and log.resets == 1)
    log = fed(BOOT + [RESET] + BOOT[6:9])
    check("another driver for the same HID device (hid-generic, then hid-multitouch) is no new enumeration",
          log.pending == {PCI})
    log = fed(BOOT + [RESET, AFTER] + REBOUND)
    check("a reset that a new HID device below the controller followed: nothing to do",
          not log.pending and log.resets == 1 and log.pads == {PCI: PAD2}, f"{log.pending} {log.pads}")
    log = fed(BOOT + [RESET, AFTER] + REBOUND + [RESET])
    check("a second reset, after the pad was enumerated anew", log.pending == {PCI} and log.resets == 2)
    log = fed(BOOT + [f"{RESET} {tool.TEST_MARK}"])
    check("a pretended reset is acted on and counted apart", log.pending == {PCI} and log.resets == 0 and log.tests == 1)
    for line in (f"intel_quicki2c 0000:00:10.0: Receive DIR", f"intel_quickspi {PCI}: Receive DIR response",
                 f"somebody says intel_quickspi {PCI}: Receive DIR", "intel_quickspi : Receive DIR"):
        check(f"not a reset: {line}", not fed(BOOT + [line]).pending)
    check("a record of /dev/kmsg: the message without its prefix",
          tool.message(f"6,1042,6342036,-;{RESET}") == RESET and tool.message(RESET) == RESET)
    check("a record's dictionary is no message", tool.message(" DEVICE=+pci:0000:00:10.1") is None and tool.message("") is None)


# ---------------------------------------------------------------------------------------------------------
# Whole runs.


def box(bound=True, bind_file=True):
    """A stand-in for /sys with the controller and its pad, and for the commands the program asks."""
    d = tempfile.mkdtemp(prefix="sl7-revive-")
    driver = os.path.join(d, "sys/bus/pci/drivers/intel_quickspi")
    device = os.path.join(d, "sys/bus/pci/devices", PCI)
    os.makedirs(driver)
    os.makedirs(os.path.join(device, PAD))
    open(os.path.join(driver, "unbind"), "w").close()
    if bind_file:
        open(os.path.join(driver, "bind"), "w").close()
    if bound:
        os.symlink(device, os.path.join(driver, PCI))
    os.makedirs(os.path.join(d, "bin"))
    for name, body in (("journalctl", 'cat "$STUB_JOURNAL" 2>/dev/null; exit 0'), ("systemctl", 'exit "$STUB_ACTIVE"')):
        path = os.path.join(d, "bin", name)
        with open(path, "w") as f:
            f.write(f"#!/bin/sh\n{body}\n")
        os.chmod(path, 0o755)
    return d


def written(d, name):
    try:
        return open(os.path.join(d, "sys/bus/pci/drivers/intel_quickspi", name)).read()
    except OSError:
        return None


def put(d, name, text):
    path = os.path.join(d, name)
    with open(path, "w") as f:
        f.write(text)
    return path


def run(d, *args, kmsg=None, journal=None, active=False):
    env = dict(os.environ, SL7_REVIVE_SYS=os.path.join(d, "sys"), SL7_REVIVE_PAUSE="0",
               PATH=os.path.join(d, "bin") + os.pathsep + os.environ.get("PATH", ""),
               STUB_JOURNAL=put(d, "journal", "\n".join(journal) + "\n") if journal is not None else "",
               STUB_ACTIVE="0" if active else "3")
    if kmsg is not None:
        env["SL7_REVIVE_KMSG"] = put(d, "kmsg", records(kmsg))
    r = subprocess.run([sys.executable, "-I", TOOL, *args], env=env, capture_output=True, text=True, timeout=60,
                       stdin=subprocess.DEVNULL)
    return r.returncode, r.stdout + r.stderr


def runs():
    d = box()
    rc, out = run(d, "watch", kmsg=BOOT + [RESET, AFTER])
    check("watch: a reset in the log from before it started: the controller is unbound and bound again",
          rc == 0 and written(d, "unbind") == PCI and written(d, "bind") == PCI and "touchpad revived" in out, out)
    check("watch: says how many resets the boot had when it started", "(1 so far in this boot)" in out, out)
    shutil.rmtree(d)

    d = box()
    rc, out = run(d, "watch", kmsg=BOOT + [RESET, AFTER] + REBOUND)
    check("watch: a reset that was followed by a new enumeration is left alone",
          rc == 0 and written(d, "unbind") == "" and written(d, "bind") == "" and "revived" not in out, out)
    shutil.rmtree(d)

    d = box()
    rc, out = run(d, "watch", kmsg=BOOT)
    check("watch: no reset, nothing is touched",
          rc == 0 and written(d, "unbind") == "" and written(d, "bind") == "" and "none so far" in out, out)
    shutil.rmtree(d)

    d = box(bind_file=False)
    rc, out = run(d, "watch", kmsg=BOOT + [RESET])
    check("watch: a controller that cannot be bound again is said so, and the program goes on",
          rc == 0 and "TOUCHPAD NOT REVIVED" in out and "failed three times" in out, out)
    shutil.rmtree(d)

    d = box()
    rc, out = run(d, "show", "--line", journal=BOOT + [RESET, AFTER], active=False)
    check("show: a reset that nothing followed, and no service",
          rc == 0 and "1 in this boot, and the pad was NOT RE-INITIALIZED" in out and "NOT WATCHED" in out
          and out.count("\n") == 1, out)
    rc, out = run(d, "show", "--line", journal=BOOT + [RESET, AFTER] + REBOUND, active=True)
    check("show: a reset that was followed by a new enumeration, and the service",
          rc == 0 and "1 in this boot, the pad was re-initialized; watched by sl7-touchpad-revive.service" in out, out)
    rc, out = run(d, "show", "--line", journal=BOOT, active=True)
    check("show: a boot without a reset", rc == 0 and out.startswith("none in this boot; watched by"), out)
    rc, out = run(d, "show", "--line", journal=BOOT + [f"{RESET} {tool.TEST_MARK}"] + REBOUND, active=True)
    check("show: a pretended reset is named as that", rc == 0 and "none in this boot (and 1 pretended by `test`)" in out, out)
    rc, out = run(d, "show", "--line", journal=[], active=True)
    check("show: a kernel log that cannot be read is not 'no resets'", rc == 0 and out.startswith("unknown"), out)
    rc, out = run(d, journal=BOOT, active=True)
    check("show, in full: the controller and its pad", rc == 0 and f"controller {PCI} (intel_quickspi), pad {PAD}" in out, out)
    shutil.rmtree(d)

    d = box()
    rc, out = run(d, "now", journal=BOOT)
    check("now: the controller that the driver has is unbound and bound again",
          rc == 0 and written(d, "unbind") == PCI and written(d, "bind") == PCI and "touchpad revived" in out, out)
    shutil.rmtree(d)

    d = box(bound=False)
    rc, out = run(d, "now", journal=BOOT + [RESET])
    check("now: a controller that the driver has lost is known from the log and only bound",
          written(d, "unbind") == "" and written(d, "bind") == PCI, out)
    rc, out = run(d, "now", "0000:00:1f.7", journal=BOOT)
    check("now: an address without a device", rc == 1 and "there is no PCI device 0000:00:1f.7" in out, out)
    rc, out = run(d, "now", "the-pad", journal=BOOT)
    check("now: something that is no address", rc != 0 and "is not a PCI address" in out, out)
    rc, out = run(d, "revive")
    check("an unknown command gets the instructions", rc != 0 and "sl7-touchpad-revive now" in out, out)
    shutil.rmtree(d)


def giving_up():
    """A firmware that resets again and again: four revivals, then the program stops with a status of its own."""
    d = tempfile.mkdtemp(prefix="sl7-revive-")
    fifo = os.path.join(d, "kmsg")
    os.mkfifo(fifo)
    keep = os.open(fifo, os.O_RDWR)                 # a reader that finds no writer would see the end of a file
    revived, said, result = [], [], []
    tool.KMSG, tool.PAUSE = fifo, 0
    tool.revive = lambda pci: (revived.append(pci), (True, "stand-in"))[1]
    tool.say = said.append
    thread = threading.Thread(target=lambda: result.append(tool.watch()), daemon=True)
    thread.start()
    for n in range(tool.GIVE_UP[0] + 1):
        os.write(keep, records([RESET]).encode())
        deadline = time.monotonic() + 10
        while len(revived) <= n and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
    thread.join(10)
    check("a firmware that keeps resetting: four revivals, then no more",
          revived == [PCI] * tool.GIVE_UP[0] and result == [tool.GAVE_UP] and any("leaving it alone" in s for s in said),
          f"{revived} {result} {said}")
    os.close(keep)
    shutil.rmtree(d)


def pretending():
    """test: the message goes into the log as one that watch acts on, and a new pad below the controller passes."""
    d = box()
    kmsg = put(d, "kmsg", "")
    said = []
    tool.SYS, tool.KMSG, tool.PAUSE = os.path.join(d, "sys"), kmsg, 0
    tool.watched = lambda: True
    tool.say = said.append
    device = os.path.join(d, "sys/bus/pci/devices", PCI)
    threading.Timer(0.7, lambda: os.rename(os.path.join(device, PAD), os.path.join(device, PAD2))).start()
    rc = tool.test()
    line = open(kmsg).read().strip()
    log = fed([line])
    check("test: writes a reset into the log that is acted on and counted apart",
          log.pending == {PCI} and log.tests == 1 and log.resets == 0, line)
    check("test: passes when a new pad appears below the controller", rc == 0 and any(s.startswith("PASS") for s in said), f"{rc} {said}")
    tool.watched = lambda: False
    try:
        tool.test()
        refused = False
    except SystemExit as e:
        refused = "is not running" in str(e)
    check("test: refuses when the service is not running", refused)
    shutil.rmtree(d)


if __name__ == "__main__":
    reading()
    runs()
    giving_up()
    pretending()
    print(f"{passed} checks passed, {len(failed)} failed")
    sys.exit(1 if failed else 0)
