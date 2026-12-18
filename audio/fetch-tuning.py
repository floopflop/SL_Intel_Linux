#!/usr/bin/python3 -I
"""Fetch Microsoft's speaker tuning for this laptop out of the Surface driver pack.

    fetch-tuning.py [--msi FILE] [--subsystem 3072] [--dest DIR] [--drop-msi]

Microsoft publishes the Windows drivers for the Surface Laptop 7 with Intel as one MSI. Among them is
the "Surface APO" extension with one SurfaceAPO_<subsystem>.json per model: the speaker tuning that
gen-tuning.py reads. This script downloads the MSI (about 0.9 GB) into the cache directory, pulls the
JSON files out and prints the path of the one for this machine. The files stay in
~/.cache/sl7-driverpack: Microsoft's files are not part of the repository.

Installing does not need this for a model whose numbers are in the repository already
(tuning/SurfaceAPO_<subsystem>.h, made from these files by gen-tuning.py). It is for a model that has
no header there, and for making or checking the headers against a pack.

Needs 7z (Fedora: dnf install 7zip) and curl.
"""
import argparse
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile

PAGE = "https://www.microsoft.com/download/details.aspx?id=108014"   # Surface Laptop for Business 7th Edition with Intel
CACHE = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "sl7-driverpack")
UA = "Mozilla/5.0 (X11; Linux x86_64) curl"


def subsystem_id():
    """PCI subsystem device of the audio controller: selects the model's tuning (3072 = 13.8", 3074 = 15")."""
    for dev in ("0000:00:1f.3",):
        try:
            return open(f"/sys/bus/pci/devices/{dev}/subsystem_device").read().strip().removeprefix("0x").upper()
        except OSError:
            pass
    return None


def pack_version(url):
    """Sort key for the packs on the page: the numbers in the file name (Windows build, then pack version).
    The rest of the URL is a GUID that says nothing about which pack is newer."""
    return [int(n) for n in re.findall(r"\d+", url.rsplit("/", 1)[-1])]


def download(dest_dir):
    if not shutil.which("curl"):
        raise SystemExit("curl not found")
    os.makedirs(dest_dir, exist_ok=True)
    page = subprocess.run(["curl", "-sL", "--max-time", "60", "-A", UA, PAGE], capture_output=True, text=True, check=True).stdout
    urls = sorted(set(re.findall(r'https://download\.microsoft\.com/download/[^"\\ ]+?\.msi', page)), key=pack_version)
    if not urls:
        raise SystemExit(f"no .msi link found on {PAGE}; download the pack by hand and pass --msi")
    url = urls[-1]
    if len(urls) > 1:
        print("packs on the page: " + ", ".join(u.rsplit("/", 1)[-1] for u in urls) + "; taking the last", file=sys.stderr)
    out = os.path.join(dest_dir, url.rsplit("/", 1)[-1])
    if os.path.exists(out):
        print(f"using cached {out}", file=sys.stderr)
        return out
    # Into a .part file that gets its name only when it is complete: a download that was interrupted is
    # then continued by the next run, not taken for the whole pack.
    part = out + ".part"
    print(f"downloading {url}" + (" (continuing)" if os.path.exists(part) else ""), file=sys.stderr)
    subprocess.run(["curl", "-L", "--fail", "--retry", "3", "-C", "-", "-A", UA, "-o", part, url], check=True)
    os.replace(part, out)
    return out


# --- MSI database: just enough to map the cabinet's file keys back to install paths -----------------------
def msi_tables(streams):
    """Decode the File, Component and Directory tables from the streams 7z extracts from an MSI."""
    def rd(name):
        return open(os.path.join(streams, name), "rb").read()

    pool, data = rd("!_StringPool"), rd("!_StringData")
    strings, off, i, n = [""], 0, 1, len(pool) // 4
    while i < n:
        ln, ref = struct.unpack_from("<HH", pool, i * 4)
        if ln == 0 and ref != 0:                    # long string: the real length is in the next entry
            i += 1
            hi, lo = struct.unpack_from("<HH", pool, i * 4)
            ln = (lo << 16) | hi
        strings.append(data[off:off + ln].decode("cp1252", "replace"))
        off += ln
        i += 1
    sw = 3 if len(strings) > 0xFFFF else 2

    def table(name, cols):                          # stored column by column
        raw = rd(name)
        width = sum(sw if c == "s" else int(c[1]) for c in cols)
        rows = len(raw) // width
        out = [[None] * len(cols) for _ in range(rows)]
        p = 0
        for ci, c in enumerate(cols):
            for r in range(rows):
                if c == "s":
                    v = int.from_bytes(raw[p:p + sw], "little")
                    out[r][ci] = strings[v] if v < len(strings) else ""
                    p += sw
                else:
                    p += int(c[1])
        return out

    files = table("!File", ["s", "s", "s", "i4", "s", "s", "i2", "i4"])
    comps = {c[0]: c[2] for c in table("!Component", ["s", "s", "s", "i2", "s", "s"])}
    dirs = {r[0]: (r[1], r[2]) for r in table("!Directory", ["s", "s", "s"])}

    def longname(s):
        return s.split(":")[0].split("|")[-1]

    def dirpath(k, depth=0):
        if k not in dirs or depth > 40:
            return ""
        parent, name = dirs[k]
        name = longname(name)
        if not parent or parent == k:
            return name
        base = dirpath(parent, depth + 1)
        return base if name == "." else (f"{base}/{name}" if base else name)

    return {f[0]: f"{dirpath(comps.get(f[1], ''))}/{longname(f[2])}" for f in files}


def sevenzip_exe():
    exe = shutil.which("7z") or shutil.which("7zz") or shutil.which("7za")
    if not exe:
        raise SystemExit("7z not found (Fedora: sudo dnf install 7zip)")
    return exe


def sevenzip(*args):
    subprocess.run([sevenzip_exe(), *args], check=True, stdout=subprocess.DEVNULL)


def extract(msi, dest):
    """Copy every SurfaceAPO_*.json from the pack into dest/apoextension/. Returns the list written."""
    out_dir = os.path.join(dest, "apoextension")
    os.makedirs(out_dir, exist_ok=True)
    written = []
    with tempfile.TemporaryDirectory(prefix="unpack-", dir=dest) as tmp:
        streams = os.path.join(tmp, "streams")
        sevenzip("x", "-y", f"-o{streams}", msi)
        names = msi_tables(streams)
        wanted = {k: p for k, p in names.items() if re.search(r"/apoextension/SurfaceAPO_[0-9A-Fa-f]+\.json$", p)}
        if not wanted:
            raise SystemExit("this pack has no apoextension/SurfaceAPO_*.json; is it the Intel model's pack?")
        for cab in sorted(f for f in os.listdir(streams) if f.lower().endswith(".cab")):
            got = os.path.join(tmp, "got")
            # the cabinet stores files under their MSI keys; ask for our keys only
            sevenzip("e", "-y", f"-o{got}", os.path.join(streams, cab), *wanted.keys())
            for key, path in wanted.items():
                src = os.path.join(got, key)
                if os.path.exists(src):
                    dst = os.path.join(out_dir, path.rsplit("/", 1)[-1])
                    shutil.copyfile(src, dst)
                    written.append(dst)
    return sorted(set(written))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--msi", help="driver pack already downloaded")
    ap.add_argument("--subsystem", help="tuning to select, default: this machine's audio subsystem id")
    ap.add_argument("--dest", default=os.path.join(CACHE, "audio"), help="where the JSON files go")
    ap.add_argument("--drop-msi", action="store_true", help="delete the downloaded pack afterwards")
    a = ap.parse_args()

    sub = (a.subsystem or subsystem_id() or "").upper()
    target = os.path.join(a.dest, "apoextension", f"SurfaceAPO_{sub}.json")
    if not os.path.exists(target) or a.msi:
        sevenzip_exe()                      # before 0.9 GB are downloaded, not after
        msi = a.msi or download(os.path.join(CACHE, "msi"))
        try:
            files = extract(msi, a.dest)
        except subprocess.CalledProcessError:
            if a.msi:
                raise SystemExit(f"7z could not unpack {msi}: not a complete driver pack?")
            # a pack from before downloads went to a .part file may be a download that was cut off
            os.remove(msi)
            raise SystemExit(f"7z could not unpack the cached pack {msi} (an interrupted download?). "
                             "It was removed; run this again to download it afresh.")
        print("extracted: " + ", ".join(os.path.basename(f) for f in files), file=sys.stderr)
        if a.drop_msi and not a.msi:
            os.remove(msi)
    if not os.path.exists(target):
        have = sorted(os.listdir(os.path.join(a.dest, "apoextension")))
        raise SystemExit(f"no tuning for subsystem {sub or '?'} in the pack (it has: {', '.join(have)}); pass --subsystem")
    print(target)


if __name__ == "__main__":
    main()
