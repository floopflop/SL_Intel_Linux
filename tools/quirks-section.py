#!/usr/bin/python3 -I
"""Put this repository's part into libinput's one override file, or take it out again, and leave the rest alone.

    quirks-section.py install SOURCE /etc/libinput/local-overrides.quirks
    quirks-section.py remove /etc/libinput/local-overrides.quirks

libinput reads exactly one file of local quirks, so it is shared with whatever else needs one: an external
trackpad, a tablet. install.sh used to write its copy over the file and uninstall.sh used to delete the file,
which took other people's sections with them. Now the repository's part sits between two marker lines:

    # >>> SL_Intel_Linux (install.sh writes this block; edit outside of it)
    ...
    # <<< SL_Intel_Linux

install replaces that block, or adds it at the end, and keeps every other line. A file from before the
markers is recognised by its section, [IPTSD Virtual Touchpad], which goes together with the comment lines
directly above it. remove takes the block out and deletes the file when nothing else is left in it.
Used by install.sh and uninstall.sh; needs no root for files it may write.
"""
import os
import sys
import tempfile

BEGIN = "# >>> SL_Intel_Linux (install.sh writes this block; edit outside of it)"
END = "# <<< SL_Intel_Linux"
SECTION = "[IPTSD Virtual Touchpad]"


def comment(line):
    return line.lstrip().startswith("#")


def header(line):
    return line.lstrip().startswith("[")


def without_ours(text):
    """The lines of a quirks file without this repository's part."""
    lines = text.split("\n")
    # the marked block; a start without an end is only a stray line, the section rule below does the rest
    kept, i = [], 0
    while i < len(lines):
        if lines[i].strip().startswith("# >>> SL_Intel_Linux"):
            ends = [j for j in range(i + 1, len(lines)) if lines[j].strip().startswith("# <<< SL_Intel_Linux")]
            i = ends[0] + 1 if ends else i + 1
            continue
        kept.append(lines[i])
        i += 1
    # a section of ours without markers: from the comments directly above its header to the next section,
    # whose own comments (the ones directly above that header) stay
    lines, kept, i = kept, [], 0
    while i < len(lines):
        if lines[i].strip() != SECTION:
            kept.append(lines[i])
            i += 1
            continue
        while kept and comment(kept[-1]):
            kept.pop()
        i += 1
        body = []
        while i < len(lines) and not header(lines[i]):
            body.append(lines[i])
            i += 1
        if i < len(lines):                       # another section follows: its leading comments are in body
            tail = []
            while body and comment(body[-1]):
                tail.insert(0, body.pop())
            kept += tail
    # no pile of blank lines where something was taken out
    out = []
    for line in kept:
        if line.strip() == "" and (not out or out[-1].strip() == ""):
            continue
        out.append(line)
    while out and out[-1].strip() == "":
        out.pop()
    return out


def write(path, text):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".quirks.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape") as f:
            f.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def read(path):
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            return f.read()
    except FileNotFoundError:
        return ""


def install(source, dest):
    ours = read(source).rstrip("\n")
    if SECTION not in ours:
        sys.exit(f"{source} has no {SECTION} section")
    rest = without_ours(read(dest))
    text = "".join(line + "\n" for line in rest) + ("\n" if rest else "") + f"{BEGIN}\n{ours}\n{END}\n"
    if text != read(dest):
        write(dest, text)
    if rest:
        print(f"  {dest}: kept its other {len(rest)} lines, this repository's section is at the end")


def remove(dest):
    if not os.path.exists(dest):
        return
    rest = without_ours(read(dest))
    if rest:
        write(dest, "".join(line + "\n" for line in rest))
        print(f"  {dest}: took out this repository's section, kept the other {len(rest)} lines")
    else:
        os.unlink(dest)


def main(argv):
    if len(argv) == 3 and argv[0] == "install":
        install(argv[1], argv[2])
    elif len(argv) == 2 and argv[0] == "remove":
        remove(argv[1])
    else:
        sys.exit(__doc__.strip())


if __name__ == "__main__":
    main(sys.argv[1:])
