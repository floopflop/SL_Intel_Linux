#!/usr/bin/python3 -I
"""Checks for firmware/sl7-firmware that need no root, no fwupd and no firmware to flash.

    firmware/tests/check.py              the parsers, and whole runs of check, stage, status and restore against a
                                         stand-in for fwupd and for the machine in a temporary directory
    firmware/tests/check.py PACK.msi     also: unpack a real driver pack into archives (needs 7z and fwupdtool)

The stand-in: a directory with a fwupd.conf, an ESRT, EFI variables and a power supply, and commands named
fwupdmgr, busctl, systemctl and lsblk that act on it. Its fwupdmgr refuses an archive while its "daemon"
reports the signature check as on, as the real one does, and creates the EFI variable of a staged capsule.
The temporary directories are made under ~/.cache/sl7-firmware (the program takes no archives from a tmpfs,
which /tmp usually is) and removed again; nothing else is written, and of the real machine nothing is read.
"""
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
import uuid
from xml.dom import minidom

sys.dont_write_bytecode = True
TOOL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sl7-firmware")
FMP = "6dcbd5ed-e82d-4c44-bda1-7194199ad92a"
VARS = "0abba7dc-e516-4167-bbf5-4d9d1c739416"
UEFI, SAM, ME, TOUCH15 = ("7846b6d4-40ce-48a7-b065-90e908e3cacb", "34458a8e-5cb7-457e-a420-8a180c92d0ee",
                          "96a1ff40-79fa-4d61-95e3-7bf78ee9d34c", "7ccceecc-ff00-eba4-5db8-d35675115998")
STOCK_CONF = b"[fwupd]\n# use `man 5 fwupd.conf` for documentation\n"
passed, failed = 0, []


def scratch(prefix):
    parent = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache"), "sl7-firmware")
    os.makedirs(parent, exist_ok=True)
    return tempfile.mkdtemp(prefix=prefix, dir=parent)


def check(name, condition, detail=""):
    global passed
    if condition:
        passed += 1
    else:
        failed.append(name)
        print(f"FAIL  {name}" + (f"\n      {detail}" if detail else ""))


def load_tool():
    loader = importlib.machinery.SourceFileLoader("sl7_firmware", TOOL)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("sl7_firmware", loader))
    loader.exec_module(module)
    return module


tool = load_tool()

# ---------------------------------------------------------------------------------------------------------
# The parsers.


def encode_stream_name(name, table):
    """What an .msi does to a stream's name (the opposite of msi_stream_name)."""
    chars = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz._"
    out, i = [chr(0x4840)] if table else [], 0
    while i < len(name):
        first = chars.find(name[i])
        second = chars.find(name[i + 1]) if i + 1 < len(name) else -1
        if first >= 0 and second >= 0:
            out.append(chr(0x3800 + first + (second << 6)))
            i += 2
        elif first >= 0:
            out.append(chr(0x4800 + first))
            i += 1
        else:
            out.append(name[i])
            i += 1
    return "".join(out)


def parsers():
    for name, table in (("_StringPool", True), ("_Columns", True), ("File", True), ("cab1.cab", False), ("a b", False)):
        check(f"stream name {name}", tool.msi_stream_name(encode_stream_name(name, table)) == ("!" if table else "") + name)

    def pool(strings, flags=0, long_high_first=False):
        words, data = [1252, flags], b""
        for text in strings:
            raw = text.encode("cp1252")
            if len(raw) >= 0x10000:
                words += ([0, len(raw) >> 16, len(raw) & 0xFFFF, 1] if long_high_first else [0, 1, len(raw) & 0xFFFF, len(raw) >> 16])
            else:
                words += [len(raw), 1 if raw else 0]
            data += raw
        return struct.pack(f"<{len(words)}H", *words), data

    strings, ref = tool.msi_strings(*pool(["File", "", "caf\xe9", "x"]))
    check("string table", strings == ["", "File", "", "caf\xe9", "x"] and ref == 2, repr(strings))
    check("string table, 3-byte references", tool.msi_strings(*pool(["a"], flags=0x8000))[1] == 3)
    big = "y" * 70000
    for variant in (False, True):
        strings, _ = tool.msi_strings(*pool(["a", big, "b"], long_high_first=variant))
        check(f"string table, a string over 64 KiB (reading {int(variant)})", strings[1] == "a" and big in strings and strings[-1] == "b")
    try:
        tool.msi_strings(*pool(["abc"]))[0] and tool.msi_strings(pool(["abc"])[0], b"ab")
        check("string table that does not add up is refused", False)
    except tool.Problem:
        check("string table that does not add up is refused", True)

    uefi_inf = r"""
; SurfaceUEFI
[Version]
Signature="$WINDOWS NT$"
Class=Firmware
DriverVer=10/06/2026,18.112.143.0
CatalogFile=SurfaceUEFI.cat
[Firmware.NTamd64.10.0...17134]
%Firmware0Desc% = Firmware0_Install,UEFI\RES_{2e88797a-fc17-4c9a-a504-7a19a2ba85ca}
%Firmware1Desc% = Firmware1_Install,UEFI\RES_{7846B6D4-40CE-48A7-B065-90E908E3CACB}
[Firmware0_AddReg]
HKR,,FirmwareId,,{2e88797a-fc17-4c9a-a504-7a19a2ba85ca}
HKR,,FirmwareVersion,%REG_DWORD%,0x1200708F
HKR,,FirmwareFilename,,%13%\SurfaceUEFI_18.112.143_0.bin
HKR,,FirmwareIntegrityFilename,,%13%\SurfaceUEFI_18.112.143_0_integrity.bin
[Firmware1_AddReg]
HKR,,FirmwareId,,{7846B6D4-40CE-48A7-B065-90E908E3CACB}   ; the other board
HKR,,FirmwareVersion,%REG_DWORD%,302018703
HKR,,FirmwareFilename,,"%13%\SurfaceUEFI_18.112.143_1.bin"
[Strings]
Firmware0Desc = "Surface UEFI"
Firmware1Desc = "Surface; UEFI, second"
REG_DWORD     = 0x00010001
"""
    found, unusable = tool.firmware_in_inf(uefi_inf)
    check("inf: two capsules", [f["guid"] for f in found] == ["2e88797a-fc17-4c9a-a504-7a19a2ba85ca", UEFI] and not unusable, repr(found))
    check("inf: versions, hex and decimal", [f["version"] for f in found] == [0x1200708F, 0x1200708F])
    check("inf: capsule files, not the integrity files", [f["file"] for f in found] == ["SurfaceUEFI_18.112.143_0.bin", "SurfaceUEFI_18.112.143_1.bin"])
    check("inf: names, with a semicolon and a comma inside quotes", [f["name"] for f in found] == ["Surface UEFI", "Surface; UEFI, second"], repr([f["name"] for f in found]))
    check("inf: date, driver version, catalog", (found[0]["date"], found[0]["driver_version"], found[0]["catalog"]) == ("2026-10-06", "18.112.143.0", "SurfaceUEFI.cat"))
    check("inf: UTF-16 with a byte order mark", tool.firmware_in_inf(tool.inf_text(b"\xff\xfe" + uefi_inf.encode("utf-16-le")))[0] == found)
    check("inf: UTF-8 with a byte order mark", tool.firmware_in_inf(tool.inf_text(b"\xef\xbb\xbf" + uefi_inf.encode()))[0] == found)
    null_inf = "[Version]\nClass=Firmware\n[Firmware_AddReg]\nHKR,,FirmwareId,,{%s}\nHKR,,FirmwareVersion,%%REG_DWORD%%,1\nHKR,,FirmwareId,,{%s}\n" % (UEFI, SAM)
    check("inf: a null capsule (no file) is no update and no complaint", tool.firmware_in_inf(null_inf) == ([], []))
    broken = "[A]\nHKR,,FirmwareId,,{%s}\nHKR,,FirmwareFilename,,x.bin\n[B]\nHKR,,FirmwareId,,nonsense\nHKR,,FirmwareFilename,,y.bin\n" % SAM
    check("inf: a capsule without a version, a FirmwareId that is no GUID", tool.firmware_in_inf(broken)[0] == [] and len(tool.firmware_in_inf(broken)[1]) == 2)
    check("inf: not a firmware package", tool.firmware_in_inf("[Version]\nClass=System\n[X]\nHKR,,Foo,,bar\n") == ([], []))

    check("capsule: header of 0x20 bytes", tool.capsule_targets(capsule(SAM, 0x20)) == [SAM])
    check("capsule: header of 0x1c bytes", tool.capsule_targets(capsule(SAM, 0x1C)) == [SAM])
    check("capsule: two payloads", tool.capsule_targets(capsule(SAM, 0x20, more=[UEFI])) == [SAM, UEFI])
    plain = uuid.UUID(SAM).bytes_le + struct.pack("<III", 28, 0, 128) + bytes(100)
    check("capsule: not an FMP capsule, addressed by its own GUID", tool.capsule_targets(plain) == [SAM])
    for name, data in (("wrong size in the header", capsule(SAM, 0x20) + b"x"), ("cut short", capsule(SAM, 0x20)[:20]),
                       ("no payload", capsule(SAM, 0x20, payloads=0)), ("payload outside the file", capsule(SAM, 0x20, offset=1 << 20))):
        try:
            tool.capsule_targets(data)
            check(f"capsule: {name} is refused", False)
        except ValueError:
            check(f"capsule: {name} is refused", True)

    good = capsule(SAM, 0x20)
    part = {"guid": SAM, "capsule": "SurfaceSAM.bin", "inf": "SurfaceSAM.inf", "catalog": "SurfaceSAM.cat"}
    listed = b"\x30\x82" + bytes(40) + hashlib.sha256(good).digest() + bytes(40)
    check("capsule: for its component and in the catalog (SHA-256): used", tool.capsule_fault(part, good, listed) is None)
    check("capsule: in the catalog by SHA-1: used", tool.capsule_fault(part, good, bytes(9) + hashlib.sha1(good).digest()) is None)
    check("capsule: addressed to another component: left out", "is addressed to " + UEFI in (tool.capsule_fault(part, capsule(UEFI, 0x20), bytes(9) + hashlib.sha256(capsule(UEFI, 0x20)).digest()) or ""))
    check("capsule: not the file the catalog lists: left out", "catalog SurfaceSAM.cat lists" in (tool.capsule_fault(part, good, hashlib.sha256(good + b"x").digest()) or ""))
    check("capsule: a package without catalog: left out", "no catalog" in (tool.capsule_fault(part, good, None) or ""))
    check("capsule: no capsule at all: left out", "not a capsule" in (tool.capsule_fault(part, b"MZ" + bytes(200), listed) or ""))

    def edit(text, value):
        return tool.conf_edit(text, value)

    stock = STOCK_CONF.decode()
    off, previous = edit(stock, "false")
    check("conf: added under [fwupd]", off == "[fwupd]\nOnlyTrusted=false\n# use `man 5 fwupd.conf` for documentation\n" and previous is None, repr(off))
    check("conf: and taken out again", edit(off, None) == (stock, "false"))
    check("conf: an existing value is replaced", edit("[fwupd]\nOnlyTrusted = true\nX=1\n", "false") == ("[fwupd]\nOnlyTrusted=false\nX=1\n", "true"))
    check("conf: the same key of another section is left", edit("[other]\nOnlyTrusted=true\n[fwupd]\nA=1\n", "false") == ("[other]\nOnlyTrusted=true\n[fwupd]\nOnlyTrusted=false\nA=1\n", None))
    check("conf: no [fwupd] section, no final newline", edit("[redfish]\nA=1", "false") == ("[redfish]\nA=1\n[fwupd]\nOnlyTrusted=false\n", None))
    check("conf: an empty file", edit("", "false") == ("[fwupd]\nOnlyTrusted=false\n", None))
    check("conf: a commented line is no setting", edit("[fwupd]\n#OnlyTrusted=true\n", "false") == ("[fwupd]\nOnlyTrusted=false\n#OnlyTrusted=true\n", None))
    check("conf: Windows line ends are kept", edit("[fwupd]\r\nA=1\r\n", "false")[0] == "[fwupd]\r\nOnlyTrusted=false\r\nA=1\r\n")
    check("conf: of two settings the last one counts, both are set", edit("[fwupd]\nOnlyTrusted=true\nOnlyTrusted=false\n", "true") == ("[fwupd]\nOnlyTrusted=true\nOnlyTrusted=true\n", "false"))

    entry = {"guid": SAM, "version": 0x0B012D8B, "name": "Surface <System> & Aggregator", "driver_version": "11.301.139.0",
             "date": "2026-11-25", "inf": "SurfaceSAM.inf", "capsule": "SurfaceSAM_11.301.139.bin"}
    document = minidom.parseString(tool.metainfo(entry, "pack & co.msi"))
    release = document.getElementsByTagName("release")[0]
    check("metainfo: well-formed, names escaped", document.getElementsByTagName("name")[0].firstChild.data == entry["name"])
    check("metainfo: the version is the ESRT number, bare (fwupd makes the device's format of it)", release.getAttribute("version") == "184626571")
    check("metainfo: GUID and payload file", document.getElementsByTagName("firmware")[0].firstChild.data == SAM
          and release.getElementsByTagName("checksum")[0].getAttribute("filename") == entry["capsule"])

    with tempfile.TemporaryDirectory() as directory:
        def manifest(**change):
            entry = dict({"cab": "a.cab", "guid": SAM, "version": 5}, **change)
            with open(os.path.join(directory, "manifest.json"), "w") as f:
                json.dump({"format": 1, "capsules": [entry]}, f)
            return tool.load_manifest(directory)

        check("manifest: read", manifest() is not None)
        check("manifest: an archive outside the directory is refused", manifest(cab="../a.cab") is None and manifest(cab="/etc/a.cab") is None)
        check("manifest: a GUID that is none is refused", manifest(guid="x; rm") is None)
        check("manifest: a version that is no number is refused", manifest(version="5") is None)


def capsule(guid, header_size, more=(), payloads=None, offset=None):
    """An FMP capsule as Microsoft's are laid out: capsule header, FMP header, offsets, image headers."""
    targets = [guid, *more] if payloads is None else []
    fmp = struct.pack("<IHH", 1, 0, len(targets))
    first = 8 + 8 * len(targets)
    images = b""
    for i, target in enumerate(targets):
        fmp += struct.pack("<Q", offset if offset is not None else first + len(images))
        images += struct.pack("<I", 2) + uuid.UUID(target).bytes_le + bytes(44)
    body = fmp + images
    total = header_size + len(body)
    return uuid.UUID(FMP).bytes_le + struct.pack("<III", header_size, 0x50000, total) + bytes(header_size - 28) + body


# ---------------------------------------------------------------------------------------------------------
# Whole runs against the stand-in.

FAKE = r'''#!/usr/bin/python3 -I
import json, os, re, sys, time
box = os.path.dirname(os.path.dirname(os.path.abspath(sys.argv[0])))
name, args = os.path.basename(sys.argv[0]), sys.argv[1:]
knobs = json.load(open(os.path.join(box, "knobs.json")))
conf = os.path.join(box, "etc", "fwupd.conf")

def log(text):
    with open(os.path.join(box, "calls.log"), "a") as f:
        f.write(text + "\n")

def conf_says_trusted():
    section, trusted = None, True
    for line in open(conf, errors="replace").read().splitlines():
        if line.strip().startswith("["):
            section = line.strip()[1:-1]
        m = re.match(r"\s*OnlyTrusted\s*=\s*(\S+)", line)
        if m and section == "fwupd":
            trusted = m.group(1).lower() != "false"
    return trusted

def daemon_trusted():
    if knobs["daemon"] == "watches":          # follows the file by itself
        return conf_says_trusted()
    if knobs["daemon"] == "stuck":            # something else overrides the file
        return True
    return open(os.path.join(box, "daemon")).read().strip() == "true"       # follows at a restart only

if name == "busctl":
    print("b true" if daemon_trusted() else "b false")
elif name == "systemctl":
    log("systemctl " + " ".join(args))
    with open(os.path.join(box, "daemon"), "w") as f:
        f.write("true" if conf_says_trusted() else "false")
    if knobs.get("forgets"):                  # a daemon that drops what is staged when it restarts
        for var in os.listdir(os.path.join(box, "efivars")):
            os.unlink(os.path.join(box, "efivars", var))
elif name == "lsblk":
    print("\n".join(knobs.get("filesystems", ["vfat", "btrfs"])))
elif name == "fwupdmgr" and args[:1] == ["get-devices"]:
    print(json.dumps({"Devices": knobs["devices"]}))
elif name == "fwupdmgr" and args[:1] == ["local-install"]:
    cab = os.path.basename(args[-1])
    log(f"local-install {cab} signature-check={'on' if daemon_trusted() else 'off'}")
    time.sleep(knobs.get("sleep", 0))
    if knobs.get("edit"):
        with open(conf, "a") as f:
            f.write(knobs["edit"])
    if daemon_trusted():
        print("firmware or metadata signature missing or not trusted; set OnlyTrusted=false in /etc/fwupd/fwupd.conf ONLY if you are a firmware developer")
        sys.exit(1)
    if cab in knobs.get("refuse", []):
        print("Cannot install: the stand-in was told to refuse this one")
        sys.exit(1)
    if cab not in knobs.get("hollow", []):    # says yes, stages nothing
        open(os.path.join(box, "efivars", f"fwupd-{knobs['cabs'][cab]}-0-0abba7dc-e516-4167-bbf5-4d9d1c739416"), "w").close()
    print(f"Successfully installed firmware ({cab})")
elif name == "fwupdmgr":
    log("fwupdmgr " + " ".join(args))
else:
    sys.exit(2)
'''

RUNNER = r'''import importlib.machinery, importlib.util, json, os, sys
sys.dont_write_bytecode = True
box, tool_path, who = sys.argv[1:4]
loader = importlib.machinery.SourceFileLoader("sl7_firmware", tool_path)
tool = importlib.util.module_from_spec(importlib.util.spec_from_loader("sl7_firmware", loader))
loader.exec_module(tool)
tool.FWUPD_CONF = os.path.join(box, "etc", "fwupd.conf")
tool.STATE_DIR = os.path.join(box, "state")
tool.ESRT_DIR = os.path.join(box, "esrt")
tool.EFIVARS_DIR = os.path.join(box, "efivars")
tool.DMI_DIR = os.path.join(box, "dmi")
tool.POWER_DIR = os.path.join(box, "power")
tool.FOLLOW_SECONDS, tool.RESTART_SECONDS = 1, 4
tool.prepared = lambda pack, out_dir=None: (json.load(open(os.path.join(box, "out", "manifest.json"))), os.path.join(box, "out"))
os.geteuid = lambda: 0 if who == "root" else 1000
sys.argv = ["sl7-firmware"] + sys.argv[4:]
sys.exit(tool.main(sys.argv[1:]))
'''


class Box:
    """A machine and a fwupd in a temporary directory."""
    # (name, guid, installed, lowest, version in the pack)
    PARTS = (("Surface UEFI", UEFI, 0x12006A8F, 0x07000000, 0x1200708F), ("Surface System Aggregator", SAM, 0x0B00678B, 0x05000A0B, 0x0B012D8B),
             ("Surface ME", ME, 0x00B1C5C1, 0x00014A81, 0x00B1C5C1), ("Surface Touch", TOUCH15, None, None, 0x0508030E))

    def __init__(self, conf=STOCK_CONF, daemon="watches", ac=True, **knobs):
        self.dir = scratch("test-")
        for sub in ("etc", "efivars", "dmi", "power/ADP1", "power/BAT1", "out", "bin", "esrt"):
            os.makedirs(self.path(sub))
        self.write("etc/fwupd.conf", conf)
        os.chmod(self.path("etc/fwupd.conf"), 0o640)
        self.conf = conf
        self.write("daemon", b"true")
        for name, text in (("sys_vendor", "Stand-in Corporation"), ("product_name", "Test Laptop"), ("bios_version", "1.2.3")):
            self.write("dmi/" + name, text.encode())
        self.write("power/ADP1/type", b"Mains\n")
        self.write("power/ADP1/online", b"1\n" if ac else b"0\n")
        self.write("power/BAT1/type", b"Battery\n")
        devices, capsules, cabs = [], [], {}
        for i, (name, guid, installed, lowest, packed) in enumerate(self.PARTS):
            cab = name.replace(" ", "") + ".cab"
            self.write("out/" + cab, name.encode())
            cabs[cab] = guid
            capsules.append({"name": name, "guid": guid, "version": packed, "driver_version": f"1.{i}", "date": "2026-01-01", "inf": "x.inf",
                             "capsule": cab[:-4] + ".bin", "capsule_sha256": "", "cab": cab, "cab_sha256": hashlib.sha256(name.encode()).hexdigest()})
            if installed is None:
                continue
            os.makedirs(self.path(f"esrt/entry{i}"))
            for field, value in (("fw_class", guid), ("fw_version", installed), ("lowest_supported_fw_version", lowest),
                                 ("last_attempt_version", installed), ("last_attempt_status", 0)):
                self.write(f"esrt/entry{i}/{field}", f"{value}\n".encode())
            devices.append({"Name": name, "Guid": [guid], "Plugin": "uefi_capsule", "VersionRaw": installed, "VersionLowestRaw": lowest,
                            "Flags": ["internal", "updatable" if ac else "updatable-hidden", "require-ac"], "Problems": [] if ac else ["require-ac-power"]})
        self.write("out/manifest.json", json.dumps({"format": 1, "pack": "test.msi", "msi_sha256": "", "capsules": capsules, "skipped": []}).encode())
        self.knobs = dict({"daemon": daemon, "devices": devices, "cabs": cabs}, **knobs)
        self.write("knobs.json", json.dumps(self.knobs).encode())
        self.write("bin/fake", FAKE.encode())
        os.chmod(self.path("bin/fake"), 0o755)
        for name in ("fwupdmgr", "busctl", "systemctl", "lsblk"):
            os.symlink("fake", self.path("bin/" + name))
        os.symlink(shutil.which("stat"), self.path("bin/stat"))
        self.write("runner.py", RUNNER.encode())

    def path(self, name):
        return os.path.join(self.dir, name)

    def write(self, name, data):
        with open(self.path(name), "wb") as f:
            f.write(data)

    def read(self, name):
        try:
            with open(self.path(name), "rb") as f:
                return f.read()
        except FileNotFoundError:
            return b""

    def set(self, **knobs):
        self.knobs.update(knobs)
        self.write("knobs.json", json.dumps(self.knobs).encode())

    def command(self, who, *args):
        return [sys.executable, "-I", "-B", self.path("runner.py"), self.dir, TOOL, who, *args]

    def run(self, who, *args, answer="y\n"):
        done = subprocess.run(self.command(who, *args), input=answer.encode(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              env={"PATH": self.path("bin")}, timeout=120, check=False)
        return done.returncode, done.stdout.decode()

    def start(self, who, *args):
        process = subprocess.Popen(self.command(who, *args), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   env={"PATH": self.path("bin")}, start_new_session=True)
        process.stdin.write(b"y\n")
        process.stdin.flush()
        return process

    def wait_for_call(self, text, seconds=20):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if text.encode() in self.read("calls.log"):
                return True
            time.sleep(0.05)
        return False

    def calls(self):
        return self.read("calls.log").decode().splitlines()

    def staged(self):
        return sorted(name.split("-" + VARS)[0][len("fwupd-"):-2] for name in os.listdir(self.path("efivars")))

    def state_left(self):
        return sorted(name for name in (os.listdir(self.path("state")) if os.path.isdir(self.path("state")) else []) if name != "lock")

    def as_before(self):
        """fwupd.conf is byte for byte what it was, with its mode, and nothing is left to put back."""
        return self.read("etc/fwupd.conf") == self.conf and os.stat(self.path("etc/fwupd.conf")).st_mode & 0o777 == 0o640 and not self.state_left()

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)


def runs():
    # check, as a user who may not read the ESRT: versions from fwupd
    box = Box()
    for entry in os.listdir(box.path("esrt")):
        os.chmod(box.path(f"esrt/{entry}/fw_class"), 0)
    status, out = box.run("user", "check", "test.msi")
    check("check (user): two updates, one up to date, one for another variant", status == 0 and out.count("-> UPDATE AVAILABLE") == 2
          and out.count("-> up to date") == 1 and "1 more capsule(s)" in out and "2 update(s) can be staged" in out, out)
    check("check (user): says where the versions come from, shows no last attempt", "as fwupd reports them" in out and "last attempt:" not in out, out)
    check("check (user): changes nothing", box.as_before() and not box.calls() and not box.staged())
    status, out = box.run("user", "stage", "test.msi")
    check("stage (user): refused, says sudo", status == 1 and "needs root" in out and box.as_before() and not box.staged(), out)
    box.close()

    # check as root: the ESRT, with the last attempts
    box = Box()
    box.write("esrt/entry1/last_attempt_status", b"5\n")
    status, out = box.run("root", "check", "test.msi")
    check("check (root): reads the ESRT, shows the last attempts", status == 0 and "as fwupd reports them" not in out
          and "last attempt: 0x0b00678b, authentication error" in out and "last attempt: 0x12006a8f, success" in out, out)
    box.close()

    # the verdicts
    box = Box()
    box.write("esrt/entry0/fw_version", f"{0x12007090}\n".encode())                        # installed newer than the pack
    box.write("esrt/entry1/lowest_supported_fw_version", f"{0x0B012D8C}\n".encode())       # pack below the lowest accepted
    box.write(f"efivars/fwupd-{ME}-0-{VARS}", b"")
    box.write("esrt/entry2/fw_version", b"5\n")                                            # update, but already staged
    status, out = box.run("root", "check", "test.msi")
    check("verdicts: newer installed, below lowest, already staged", status == 0 and "installed is newer, skipped" in out
          and "below the lowest version the firmware accepts" in out and "UPDATE STAGED, waits for the reboot" in out and "Nothing to stage." in out, out)
    status, out = box.run("root", "stage", "test.msi")
    check("verdicts: nothing to stage, nothing asked, nothing changed", status == 0 and "Continue?" not in out and box.as_before() and not box.calls(), out)
    box.close()

    box = Box()
    box.set(devices=[d for d in box.knobs["devices"] if d["Guid"] != [SAM]])
    status, out = box.run("root", "check", "test.msi")
    check("verdicts: a component fwupd does not list cannot be staged", "fwupd does not list this component" in out and "1 update(s) can be staged" in out, out)
    box.close()

    box = Box()
    for entry in os.listdir(box.path("esrt")):
        box.write(f"esrt/{entry}/fw_class", str(uuid.uuid4()).encode())
    box.set(devices=[])
    status, out = box.run("root", "check", "test.msi")
    check("another machine: the pack is refused", status == 1 and "not the pack for this model" in out, out)
    box.close()

    # the normal run, with a daemon that follows its file by itself, and one that needs a restart
    for daemon in ("watches", "restart"):
        box = Box(daemon=daemon)
        status, out = box.run("root", "stage", "test.msi")
        installs = [call for call in box.calls() if call.startswith("local-install")]
        check(f"stage ({daemon}): both staged, exit 0", status == 0 and box.staged() == sorted([UEFI, SAM]) and "2 capsule(s) staged" in out, out)
        check(f"stage ({daemon}): fwupd saw the check off for both, and only those two", len(installs) == 2 and all("signature-check=off" in c for c in installs), repr(installs))
        check(f"stage ({daemon}): warned before asking", 0 < out.find("WARNING: this needs fwupd's signature check switched off") < out.find("Continue? [y/N]") < out.find("== Staging"), out)
        check(f"stage ({daemon}): fwupd.conf as before, the check reported on again", box.as_before() and "signature check is back on" in out
              and box.run("user", "status")[1].startswith("fwupd's signature check: on"), out)
        restarts = [call for call in box.calls() if call.startswith("systemctl restart")]
        check(f"stage ({daemon}): fwupd restarted only when it has to be", len(restarts) == (0 if daemon == "watches" else 2), repr(box.calls()))
        status, out = box.run("root", "stage", "test.msi")
        check(f"stage ({daemon}): a second run finds both staged and does nothing", status == 0 and out.count("UPDATE STAGED") == 2 and "Continue?" not in out and len(box.calls()) == len(installs) + len(restarts), out)
        box.close()

    # answers other than yes
    for answer in ("n\n", "\n", ""):
        box = Box()
        status, out = box.run("root", "stage", "test.msi", answer=answer)
        check(f"stage: answer {answer!r} changes nothing", status == 0 and "Nothing was changed" in out and box.as_before() and not box.staged() and not box.calls(), out)
        box.close()

    # --only
    box = Box()
    status, out = box.run("root", "stage", "test.msi", "--only", "uefi")
    check("stage --only uefi: one staged, the other named as not selected", status == 0 and box.staged() == [UEFI] and "not selected by --only" in out and box.as_before(), out)
    box.close()

    # no charger: refused before anything is asked or changed
    box = Box(ac=False)
    status, out = box.run("root", "check", "test.msi")
    check("no charger: check says why fwupd will not stage", status == 0 and out.count("fwupd will not stage it now: the charger is not connected") == 2, out)
    status, out = box.run("root", "stage", "test.msi")
    check("no charger: stage refuses, asks nothing, changes nothing", status == 1 and "connect the charger first" in out and "Continue?" not in out and box.as_before() and not box.staged(), out)
    box.close()

    # an encrypted disk gets its line
    box, plain = Box(filesystems=["vfat", "crypto_LUKS"]), Box()
    status, out = box.run("root", "stage", "test.msi", answer="n\n")
    check("encrypted disk: the warning names the passphrase, otherwise it does not", "passphrase or recovery key" in out
          and "passphrase" not in plain.run("root", "stage", "test.msi", answer="n\n")[1], out)
    box.close()
    plain.close()

    # fwupd refuses one of the two
    box = Box(refuse=["SurfaceUEFI.cab"])
    status, out = box.run("root", "stage", "test.msi")
    check("one refused: the other is staged, exit 1, fwupd.conf as before", status == 1 and box.staged() == [SAM] and "NOT STAGED: Surface UEFI" in out
          and "Staged: Surface System Aggregator" in out and "1 of 2 update(s) were not staged" in out and box.as_before(), out)
    box.close()

    # a daemon that keeps its check on whatever the file says
    box = Box(daemon="stuck")
    status, out = box.run("root", "stage", "test.msi")
    check("daemon does not follow: nothing staged, said so, fwupd.conf as before", status == 1 and not box.staged() and "still reports its signature check as on" in out
          and not any(c.startswith("local-install") for c in box.calls()) and box.as_before(), out)
    box.close()

    # fwupd cannot be asked (no busctl, no gdbus): the file is still changed and put back, and the run says it could not confirm
    box = Box(daemon="restart")
    os.unlink(box.path("bin/busctl"))
    status, out = box.run("root", "stage", "test.msi")
    check("fwupd cannot be asked: staged through a restart, fwupd.conf as before, says it could not confirm", status == 0 and box.staged() == sorted([UEFI, SAM])
          and box.as_before() and "could not be asked" in out and "is back on" not in out, out)
    box.close()

    # the administrator's own OnlyTrusted=false is not ours to change
    own = b"[fwupd]\nOnlyTrusted=false\n"
    box = Box(conf=own)
    status, out = box.run("root", "stage", "test.msi")
    check("already off by the administrator: staged, no warning about switching, left off", status == 0 and box.staged() == sorted([UEFI, SAM]) and "already off on this machine" in out
          and "WARNING" not in out and box.read("etc/fwupd.conf") == own and not box.state_left() and "back on" not in out, out)
    status, out = box.run("root", "restore")
    check("already off by the administrator: restore leaves it alone and says whose it is", status == 0 and "not by this program" in out and box.read("etc/fwupd.conf") == own, out)
    box.close()

    # the administrator's OnlyTrusted=false, but a daemon that has not read it yet: it is made to, the file stays theirs
    box = Box(conf=own, daemon="restart")
    status, out = box.run("root", "stage", "test.msi")
    check("already off in the file, daemon behind: staged, the file left as the administrator had it, no claim that it is back on", status == 0
          and box.staged() == sorted([UEFI, SAM]) and box.read("etc/fwupd.conf") == own and not box.state_left() and "back on" not in out and "still reports" not in out, out)
    box.close()

    # fwupd says yes but nothing waits for the reboot: the summary goes by the EFI variable
    box = Box(hollow=["SurfaceUEFI.cab"])
    status, out = box.run("root", "stage", "test.msi")
    check("fwupd says yes without staging: reported as not staged, exit 1", status == 1 and "NOT STAGED: Surface UEFI: fwupd accepted it, but it is no longer waiting" in out
          and "Staged: Surface System Aggregator" in out and box.as_before(), out)
    box.close()
    box = Box(daemon="restart", forgets=True)
    status, out = box.run("root", "stage", "test.msi")
    check("a restart of fwupd that drops what was staged: reported as not staged, exit 1", status == 1 and out.count("NOT STAGED") == 2 and "capsule(s) staged" not in out and box.as_before(), out)
    box.close()

    # other settings and an explicit OnlyTrusted=true survive
    explicit = b"# mine\n[fwupd]\nIdleTimeout=7200\nOnlyTrusted=true\n\n[redfish]\nUsername=root\nPassword=secret\n"
    box = Box(conf=explicit)
    status, out = box.run("root", "stage", "test.msi")
    check("an explicit OnlyTrusted=true and other settings: as before", status == 0 and box.as_before() and len(box.staged()) == 2, out)
    box.close()

    # somebody else edits fwupd.conf while the check is off: only our line is taken back
    addition = "\n[uefi_capsule]\nRequireESPFreeSpace=64\n"
    box = Box(edit=addition)
    status, out = box.run("root", "stage", "test.msi")
    check("fwupd.conf edited meanwhile: our line is gone, their lines stay", status == 0 and box.read("etc/fwupd.conf") == STOCK_CONF + (addition * 2).encode()
          and not box.state_left() and "back on" in out, box.read("etc/fwupd.conf").decode() + out)
    box.close()

    # interrupted while fwupd works: the check goes back on
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        box = Box(sleep=30)
        process = box.start("root", "stage", "test.msi")
        seen = box.wait_for_call("local-install")
        check(f"{number.name}: fwupd was reached with the check off", seen and box.read("etc/fwupd.conf") != STOCK_CONF and box.state_left() != [])
        process.send_signal(number)
        out = process.communicate(timeout=60)[0].decode()
        check(f"{number.name}: exit 1, fwupd.conf as before, said so", process.returncode == 1 and box.as_before() and "signature check is back on" in out and f"interrupted ({number.name})" in out, out)
        check(f"{number.name}: the rest was not attempted", "Not staged: Surface UEFI (not attempted)" in out or "Not staged: Surface System Aggregator (not attempted)" in out, out)
        box.close()

    # a second signal while the file is being put back does not stop that
    box = Box(sleep=30, daemon="restart")
    process = box.start("root", "stage", "test.msi")
    box.wait_for_call("local-install")
    process.send_signal(signal.SIGINT)
    time.sleep(0.2)
    process.send_signal(signal.SIGINT)
    process.send_signal(signal.SIGTERM)
    out = process.communicate(timeout=60)[0].decode()
    check("two more signals during the way back: fwupd.conf as before all the same", box.as_before() and "signature check is back on" in out, out)
    box.close()

    # killed outright (or a power cut): the next run puts it back
    box = Box(sleep=30)
    process = box.start("root", "stage", "test.msi")
    box.wait_for_call("local-install")
    os.killpg(process.pid, signal.SIGKILL)                # the program and the stand-in's fwupdmgr: as a power cut would
    process.communicate()
    left = box.read("etc/fwupd.conf")
    check("killed: the check is left off, with the note of how to put it back", b"OnlyTrusted=false" in left and "signature-check-off.json" in box.state_left())
    backup = box.path("state/fwupd.conf.before")
    check("killed: the copy of fwupd.conf is for root only", os.path.isfile(backup) and os.stat(backup).st_mode & 0o777 == 0o600)
    status, out = box.run("user", "status")
    check("killed: a user's status warns and names the command", "left fwupd's signature check OFF" in out and "restore" in out and "signature check: OFF" in out and box.read("etc/fwupd.conf") == left, out)
    status, out = box.run("user", "restore")
    check("killed: restore as a user is refused", status == 1 and "needs root" in out and box.read("etc/fwupd.conf") == left, out)
    status, out = box.run("root", "restore")
    check("killed: restore puts fwupd.conf back", status == 0 and box.as_before() and "signature check is back on" in out, out)
    status, out = box.run("root", "restore")
    check("killed: a second restore has nothing to do", status == 0 and "Nothing to put back" in out and box.as_before(), out)
    box.close()

    # the same, and the next run by root is only a look: it still puts the check back
    for look in (("status",), ("check", "test.msi")):
        box = Box(sleep=30)
        process = box.start("root", "stage", "test.msi")
        box.wait_for_call("local-install")
        os.killpg(process.pid, signal.SIGKILL)
        process.communicate()
        status, out = box.run("root", *look)
        check(f"killed, then root's {look[0]}: the check is put back", status == 0 and box.as_before() and "putting it back first" in out and "signature check is back on" in out, out)
        box.close()

    # the same, but the next run is a stage: it puts the check back first, then works as usual
    box = Box(sleep=30)
    process = box.start("root", "stage", "test.msi")
    box.wait_for_call("local-install")
    os.killpg(process.pid, signal.SIGKILL)                # the program and the stand-in's fwupdmgr: as a power cut would
    process.communicate()
    box.set(sleep=0)
    status, out = box.run("root", "stage", "test.msi")
    check("killed, then stage: put back first, then both staged, fwupd.conf as before", status == 0 and out.find("putting it back first") < out.find("Continue?")
          and box.staged() == sorted([UEFI, SAM]) and box.as_before(), out)
    box.close()

    # killed, and the copy of the file is lost too: our line is still taken out
    box = Box(sleep=30)
    process = box.start("root", "stage", "test.msi")
    box.wait_for_call("local-install")
    os.killpg(process.pid, signal.SIGKILL)                # the program and the stand-in's fwupdmgr: as a power cut would
    process.communicate()
    os.unlink(box.path("state/fwupd.conf.before"))
    status, out = box.run("root", "restore")
    check("killed, copy lost: fwupd.conf as before", status == 0 and box.as_before(), out + box.read("etc/fwupd.conf").decode())
    box.close()

    # two at once
    box = Box(sleep=3)
    first = box.start("root", "stage", "test.msi")
    box.wait_for_call("local-install")
    status, out = box.run("root", "stage", "test.msi")
    check("a second run while one is staging is turned away and does not touch the first", status == 1 and "another sl7-firmware is staging" in out and b"OnlyTrusted=false" in box.read("etc/fwupd.conf"), out)
    status, seen = box.run("user", "status")
    check("a user's status meanwhile says a run is staging, not that one was cut off", "is staging right now" in seen and "cut off" not in seen, seen)
    out = first.communicate(timeout=60)[0].decode()
    check("the first one finishes as usual", first.returncode == 0 and box.staged() == sorted([UEFI, SAM]) and box.as_before(), out)
    box.close()

    # putting back fails (the directory of fwupd.conf cannot be written any more): said loudly, the note stays for restore
    box = Box(sleep=2)
    process = box.start("root", "stage", "test.msi", "--only", "uefi")
    box.wait_for_call("local-install")
    os.chmod(box.path("etc"), 0o555)
    out = process.communicate(timeout=60)[0].decode()
    os.chmod(box.path("etc"), 0o755)
    check("fwupd.conf cannot be put back: exit 1, says the check may still be off and how to retry", process.returncode == 1
          and "could not be put back" in out and "may still be OFF" in out and "restore" in out and "Traceback" not in out and box.state_left() != [], out)
    status, out = box.run("root", "restore")
    check("fwupd.conf cannot be put back: restore then does it", status == 0 and box.as_before(), out)
    box.close()

    # an archive that changed after it was built
    box = Box()
    box.write("out/SurfaceUEFI.cab", b"something else")
    status, out = box.run("root", "stage", "test.msi")
    check("an archive that changed since it was built is refused before anything is asked", status == 1 and "changed since it was built" in out and "Continue?" not in out and box.as_before(), out)
    box.close()

    # status as root
    box = Box()
    box.write(f"efivars/fwupd-{SAM}-0-{VARS}", b"")
    status, out = box.run("root", "status")
    check("status (root): check on, what is staged, the last attempts", status == 0 and "signature check: on" in out and f"Staged for the next reboot: {SAM}  Surface System Aggregator" in out
          and out.count("last attempt") == 3, out)
    box.close()


def prepare_files():
    """What prepare() leaves in its directory when it succeeds, fails or is interrupted, with stand-ins for the
    pack, 7-Zip and fwupdtool: three firmware packages whose archives are built one after the other."""
    packages = {f"k_inf{i}": {"guid": f"0000000{i}-1111-2222-3333-444444444444", "version": 10 + i, "file": f"Fw{i}.bin", "name": f"Firmware {i}",
                              "driver_version": f"1.0.{i}", "date": "01/01/2026", "catalog": f"fw{i}.cat"} for i in (1, 2, 3)}
    files = []
    for i in (1, 2, 3):
        files += [{"key": f"k_inf{i}", "name": f"fw{i}.inf", "folder": f"P{i}", "size": 1},
                  {"key": f"k_bin{i}", "name": f"Fw{i}.bin", "folder": f"P{i}", "size": 1}]

    class Pack:
        def __init__(self, path):
            pass

        def files(self):
            return files

        def cabinets(self, work):
            return []

    def unpack(sevenz, cabinets, keys, dest):
        os.makedirs(dest, exist_ok=True)
        for key in keys:
            with open(os.path.join(dest, key), "wb") as f:
                f.write(key.encode())

    state = {"built": 0, "fail_at": 0, "how": None, "replaced": 0, "replace_fails_at": 0}

    def build(cmd, timeout=120):
        assert cmd[1] == "build-cabinet", cmd
        state["built"] += 1
        if state["built"] == state["fail_at"]:
            if state["how"] == "interrupt":
                raise KeyboardInterrupt
            return 1, "stand-in: no archive"
        with open(cmd[2], "wb") as f:
            f.write(b"archive of " + os.path.basename(cmd[3]).encode())
        return 0, ""

    real_replace = os.replace

    def replace(source, target):
        state["replaced"] += 1
        if state["replaced"] == state["replace_fails_at"]:
            raise OSError(28, "stand-in: no space left on device")
        return real_replace(source, target)

    saved = {name: getattr(tool, name) for name in ("find_7z", "Msi", "extract", "inf_text", "firmware_in_inf", "capsule_fault", "metainfo", "run", "say")}
    real_which = shutil.which
    top = scratch("test-prepare-")
    try:
        tool.find_7z = lambda: "7z"
        tool.Msi = Pack
        tool.extract = unpack
        tool.inf_text = lambda data: data.decode()
        tool.firmware_in_inf = lambda text: ([dict(packages[text])], [])
        tool.capsule_fault = lambda entry, data, catalog: None
        tool.metainfo = lambda entry, pack: "<component/>"
        tool.run = build
        tool.say = lambda text="": None
        shutil.which = lambda name, *a, **k: "/stand-in/fwupdtool" if name == "fwupdtool" else real_which(name, *a, **k)
        msi = os.path.join(top, "pack.msi")
        with open(msi, "wb") as f:
            f.write(b"a pack")
        out = os.path.join(top, "out")
        want = ["Fw1.cab", "Fw2.cab", "Fw3.cab", "manifest.json"]

        def attempt(fail_at=0, how=None, replace_fails_at=0):
            state.update(built=0, fail_at=fail_at, how=how, replaced=0, replace_fails_at=replace_fails_at)
            os.replace = replace
            try:
                return tool.prepare(msi, out), None
            except BaseException as e:                # noqa: BLE001  what ends the run is what is looked at
                return None, e
            finally:
                os.replace = real_replace

        manifest, error = attempt()
        check("prepare: three packages give three archives and the manifest, and nothing else", error is None and manifest is not None
              and sorted(os.listdir(out)) == want and tool.load_manifest(out) == manifest and tool.archives_intact(out, manifest), f"{error!r} {os.listdir(out)}")
        with open(msi, "wb") as f:
            f.write(b"another pack")                     # so that the archives are built again
        manifest, error = attempt(fail_at=2)
        check("prepare: fwupdtool fails at the second archive: an error, and the directory is empty", isinstance(error, tool.Problem) and os.listdir(out) == [],
              f"{error!r} {os.listdir(out)}")
        manifest, error = attempt()
        check("prepare: the next run in that directory works", error is None and sorted(os.listdir(out)) == want and tool.archives_intact(out, manifest),
              f"{error!r} {os.listdir(out)}")
        with open(msi, "wb") as f:
            f.write(b"a third pack")
        manifest, error = attempt(fail_at=3, how="interrupt")
        check("prepare: interrupted at the third archive: the directory is empty", isinstance(error, KeyboardInterrupt) and os.listdir(out) == [], f"{error!r} {os.listdir(out)}")
        manifest, error = attempt(replace_fails_at=2)
        check("prepare: an error while the archives are put into place: those already there are taken back", isinstance(error, OSError) and os.listdir(out) == [],
              f"{error!r} {os.listdir(out)}")
        manifest, error = attempt(replace_fails_at=4)
        check("prepare: an error at the manifest, the last file: the three archives are taken back", isinstance(error, OSError) and os.listdir(out) == [],
              f"{error!r} {os.listdir(out)}")
        manifest, error = attempt()
        check("prepare: and the run after all of that works", error is None and sorted(os.listdir(out)) == want and tool.archives_intact(out, manifest),
              f"{error!r} {os.listdir(out)}")
        # what a version of this program that built into the directory left when it was cut off: archives, no manifest
        os.unlink(os.path.join(out, "manifest.json"))
        before = sorted(os.listdir(out))
        manifest, error = attempt()
        check("prepare: archives without a manifest are refused, left alone, and the message says what to do",
              isinstance(error, tool.Problem) and "remove the directory" in str(error) and sorted(os.listdir(out)) == before, f"{error!r} {os.listdir(out)}")
        # a run that was killed leaves its work directory: that is recognised as this program's
        os.makedirs(os.path.join(out, ".work-killed", "archives"))
        manifest, error = attempt()
        check("prepare: with the work directory of a killed run next to them, the directory is taken over", error is None and sorted(os.listdir(out)) == want,
              f"{error!r} {os.listdir(out)}")
    finally:
        for name, value in saved.items():
            setattr(tool, name, value)
        shutil.which = real_which
        os.replace = real_replace
        shutil.rmtree(top, ignore_errors=True)


def real_pack(msi):
    out = scratch("test-pack-")
    try:
        done = subprocess.run([sys.executable, "-I", "-B", TOOL, "prepare", msi, out], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
        manifest = tool.load_manifest(out)
        check("pack: prepared", done.returncode == 0 and manifest is not None and len(manifest["capsules"]) > 0, done.stdout.decode())
        if not manifest:
            return
        print(f"      {len(manifest['capsules'])} capsules, {len(manifest['skipped'])} left out")
        check("pack: one archive per capsule, as the manifest says", tool.archives_intact(out, manifest)
              and sorted(name for name in os.listdir(out)) == sorted([c["cab"] for c in manifest["capsules"]] + ["manifest.json"]), repr(os.listdir(out)))
        check("pack: each component once per version", len({(c["guid"], c["version"]) for c in manifest["capsules"]}) == len(manifest["capsules"]))
        check("pack: nothing left out", manifest["skipped"] == [], repr(manifest["skipped"]))
        sevenz = tool.find_7z()
        payload_ok = True
        for capsule_entry in manifest["capsules"]:
            with tempfile.TemporaryDirectory() as unpacked:
                subprocess.run([sevenz, "e", "-y", "-o" + unpacked, os.path.join(out, capsule_entry["cab"])], stdout=subprocess.DEVNULL, check=False)
                path = os.path.join(unpacked, capsule_entry["capsule"])
                data = open(path, "rb").read() if os.path.isfile(path) else b""
                document = minidom.parse(os.path.join(unpacked, "firmware.metainfo.xml")) if os.path.isfile(os.path.join(unpacked, "firmware.metainfo.xml")) else None
                payload_ok &= (hashlib.sha256(data).hexdigest() == capsule_entry["capsule_sha256"] and tool.capsule_targets(data) == [capsule_entry["guid"]]
                               and document is not None and document.getElementsByTagName("firmware")[0].firstChild.data == capsule_entry["guid"]
                               and document.getElementsByTagName("release")[0].getAttribute("version") == str(capsule_entry["version"]))
        check("pack: every archive holds its capsule, addressed to the GUID its metainfo names, with the version of the manifest", payload_ok)
        stamps = {name: os.stat(os.path.join(out, name)).st_mtime_ns for name in os.listdir(out)}
        done = subprocess.run([sys.executable, "-I", "-B", TOOL, "prepare", msi, out], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
        check("pack: a second run uses the archives again", done.returncode == 0 and stamps == {name: os.stat(os.path.join(out, name)).st_mtime_ns for name in os.listdir(out)}
              and b"unpacking" not in done.stdout, done.stdout.decode())
        with open(os.path.join(out, "manifest.json"), "w") as f:
            json.dump(dict(manifest, format=tool.FORMAT - 1), f)
        done = subprocess.run([sys.executable, "-I", "-B", TOOL, "prepare", msi, out], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
        again = tool.load_manifest(out)
        check("pack: archives of an older format of this program are rebuilt", done.returncode == 0 and b"unpacking" in done.stdout and again is not None
              and again["format"] == tool.FORMAT and tool.archives_intact(out, again)
              and sorted(os.listdir(out)) == sorted([c["cab"] for c in again["capsules"]] + ["manifest.json"]), done.stdout.decode())
        victim = os.path.join(out, manifest["capsules"][0]["cab"])
        with open(victim, "ab") as f:
            f.write(b"x")
        os.makedirs(os.path.join(out, ".work-left"))
        done = subprocess.run([sys.executable, "-I", "-B", TOOL, "prepare", msi, out], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
        again = tool.load_manifest(out)
        check("pack: a damaged archive is rebuilt, a leftover work directory removed", done.returncode == 0 and again is not None and tool.archives_intact(out, again)
              and not os.path.exists(os.path.join(out, ".work-left")), done.stdout.decode())
        # the real fwupdtool until the second archive, which fails, or interrupts the program that asked for it
        real_fwupdtool = shutil.which("fwupdtool")
        with tempfile.TemporaryDirectory() as stand_in:
            with open(os.path.join(stand_in, "fwupdtool"), "w") as f:
                f.write('#!/bin/sh\nn=$(cat "$SL7_TEST_COUNT" 2>/dev/null || echo 0); n=$((n + 1)); echo $n > "$SL7_TEST_COUNT"\n'
                        'if [ "$n" = 2 ]; then [ "$SL7_TEST_HOW" = interrupt ] && kill -INT $PPID; exit 1; fi\n'
                        f'exec {real_fwupdtool} "$@"\n')
            os.chmod(os.path.join(stand_in, "fwupdtool"), 0o755)
            for how in ("fail", "interrupt"):
                with open(os.path.join(out, "manifest.json"), "w") as f:
                    json.dump(dict(again, format=tool.FORMAT - 1), f)          # so that the archives are built again
                count = os.path.join(stand_in, "count")
                if os.path.exists(count):
                    os.unlink(count)
                env = dict(os.environ, PATH=stand_in + os.pathsep + os.environ["PATH"], SL7_TEST_COUNT=count, SL7_TEST_HOW=how)
                done = subprocess.run([sys.executable, "-I", "-B", TOOL, "prepare", msi, out], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False, env=env)
                check(f"pack: the second archive cut off ({how}): the run ends with an error and the directory is empty",
                      done.returncode != 0 and os.listdir(out) == [] and b"Traceback" not in done.stdout, f"{done.returncode} {os.listdir(out)} {done.stdout.decode()[-400:]}")
                done = subprocess.run([sys.executable, "-I", "-B", TOOL, "prepare", msi, out], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
                again = tool.load_manifest(out)
                check(f"pack: the run after that ({how}) builds everything", done.returncode == 0 and again is not None and tool.archives_intact(out, again)
                      and sorted(os.listdir(out)) == sorted([c["cab"] for c in again["capsules"]] + ["manifest.json"]), done.stdout.decode()[-400:])
        with tempfile.TemporaryDirectory() as foreign:
            with open(os.path.join(foreign, "mine.cab"), "w") as f:
                f.write("not yours")
            done = subprocess.run([sys.executable, "-I", "-B", TOOL, "prepare", msi, foreign], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
            check("pack: a directory with somebody's files is refused and left alone", done.returncode == 1 and os.listdir(foreign) == ["mine.cab"], done.stdout.decode())
        with tempfile.TemporaryDirectory() as spare:
            cut = os.path.join(spare, "cut.msi")
            with open(msi, "rb") as source, open(cut, "wb") as target:
                target.write(source.read(8 << 20))
            done = subprocess.run([sys.executable, "-I", "-B", TOOL, "prepare", cut, os.path.join(spare, "out")], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
            check("pack: a download that was cut short is refused with a message", done.returncode == 1 and b"error:" in done.stdout and b"Traceback" not in done.stdout, done.stdout.decode())
            done = subprocess.run([sys.executable, "-I", "-B", TOOL, "prepare", TOOL, os.path.join(spare, "out2")], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
            check("pack: a file that is no .msi is refused with a message", done.returncode == 1 and b"is not an .msi file" in done.stdout, done.stdout.decode())
    finally:
        shutil.rmtree(out, ignore_errors=True)


if __name__ == "__main__":
    parsers()
    prepare_files()
    runs()
    if len(sys.argv) > 1:
        real_pack(os.path.abspath(sys.argv[1]))
    else:
        print("(no driver pack given: the unpacking of a real pack was not checked)")
    print(f"{passed} checks passed, {len(failed)} failed")
    sys.exit(1 if failed else 0)
