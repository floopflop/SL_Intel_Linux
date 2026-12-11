"""The camera's settings: values in the tuning file of the patched libcamera.

/usr/share/libcamera/ipa/simple/ov02c10.yaml is read when libcamera sets the camera up, which for desktop
applications happens inside WirePlumber, so a change holds after `systemctl --user restart wireplumber`
(restart(), the button in the window). `sudo ./install.sh gui` makes the file writable for the
administrators' group.

Only single values are changed, in place, and everything else in the file stays byte for byte. What was
changed is noted at the end of the file together with the value it replaced:

    # sl7-settings: Agc.exposureValue = -0.2 (default -0.5)

so that a setting can be put back, and so that `install.sh libcamera` can carry the changes over into a new
version of the tuning (keep(), `sl7-settings --keep-camera OLD NEW`): a value that was never changed follows
the repository, one that was changed stays.
"""
import os
import re
import subprocess

from . import schema

PLACES = ("/usr/share/libcamera/ipa/simple/ov02c10.yaml", "/usr/local/share/libcamera/ipa/simple/ov02c10.yaml")
TUNING = os.environ.get("SL7_CAMERA_TUNING") or next((p for p in PLACES if os.path.exists(p)), PLACES[0])
DRY = bool(os.environ.get("SL7_SETTINGS_DRY"))
MARK = "# sl7-settings: "
MARK_HEAD = "# Changed with sl7-settings (kept when the tuning is installed again), with the values they replaced:"
MARK_LINE = re.compile(r"^# sl7-settings: (\S+) = (\S+) \(default (\S+)\)\s*$")
NUMBER = r"[-+]?[0-9]*\.?[0-9]+(?:[eE][-+]?[0-9]+)?"


class Error(Exception):
    pass


def locate(lines, key):
    """The line of `Section.key` and the match that splits it into (before, value, after), or (None, None)."""
    section, name = key.split(".", 1)
    start = indent = None
    for i, line in enumerate(lines):
        m = re.match(rf"^(\s*)-\s*{re.escape(section)}\s*:\s*(#.*)?$", line)
        if m:
            start, indent = i, len(m.group(1))
            break
    if start is None:
        return None, None
    for i in range(start + 1, len(lines)):
        line = lines[i]
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.strip() == "..." or len(line) - len(line.lstrip()) <= indent:
            break                                          # the next algorithm, or the end of the document
        m = re.match(rf"^(\s+{re.escape(name)}\s*:\s*)({NUMBER})(\s*(?:#.*)?)$", line)
        if m:
            return i, m
    return None, None


def read_value(lines, key):
    i, m = locate(lines, key)
    return m.group(2) if m else None


def write_value(lines, key, text):
    i, m = locate(lines, key)
    if m is None:
        return False
    lines[i] = m.group(1) + text + m.group(3)
    return True


def split_marks(text):
    """(the lines of the tuning without the notes of this program, {key: default as text})."""
    lines, marks = [], {}
    for line in text.split("\n"):
        m = MARK_LINE.match(line)
        if m:
            marks[m.group(1)] = m.group(3)
        elif line != MARK_HEAD:
            lines.append(line)
    return lines, marks


def join_marks(lines, marks):
    """The text of the file: the notes go in front of the document's end mark, or at the end."""
    lines = list(lines)
    while lines and lines[-1] == "":
        lines.pop()
    notes = []
    if marks:
        notes.append(MARK_HEAD)
        for key in sorted(marks):
            notes.append(f"{MARK}{key} = {read_value(lines, key)} (default {marks[key]})")
    end = len(lines) - 1 if lines and lines[-1].strip() == "..." else len(lines)
    return "\n".join(lines[:end] + notes + lines[end:]) + "\n"


def same_number(a, b):
    try:
        return abs(float(a) - float(b)) < 1e-9
    except (TypeError, ValueError):
        return a == b


def keep(old_text, new_text):
    """A new version of the tuning with the values that were changed in the old one."""
    old_lines, old_marks = split_marks(old_text)
    lines, _ = split_marks(new_text)
    marks = {}
    for key in old_marks:
        mine, theirs = read_value(old_lines, key), read_value(lines, key)
        if mine is None or theirs is None or same_number(mine, theirs):
            continue                                       # gone from the tuning, or the same as the new default
        write_value(lines, key, mine)
        marks[key] = theirs
    return join_marks(lines, marks)


class Camera:
    page = schema.CAMERA

    def __init__(self):
        self.settings = schema.by_key(self.page)
        self.lines, self.marks = [], {}
        self.on_disk = ""
        self.needs_restart = False
        self.restarts = 0
        self.load()

    # ------------------------------------------------------------------ reading
    def load(self):
        try:
            self.on_disk = open(TUNING, encoding="utf-8").read()
        except OSError:
            self.on_disk = ""
        self.lines, self.marks = split_marks(self.on_disk)

    def _number(self, text, key):
        try:
            return float(text)
        except (TypeError, ValueError):
            return self.settings[key].default

    def value(self, key):
        return self._number(read_value(self.lines, key), key)

    def default(self, key):
        return self._number(self.marks[key], key) if key in self.marks else self.value(key)

    def is_set(self, key):
        return key in self.marks and self.value(key) != self.default(key)

    def present(self, key):
        return read_value(self.lines, key) is not None

    # ------------------------------------------------------------------ changing
    def set(self, key, value):
        setting = self.settings[key]
        if not self.present(key):
            return
        value = float(value) if setting.kind == schema.CHOICE else schema.snap(setting, value)
        default = self.marks.get(key, read_value(self.lines, key))
        text = schema.fmt(setting, value)
        if same_number(text, default):
            text = default                                 # exactly as the repository wrote it
            self.marks.pop(key, None)
        else:
            self.marks[key] = default
        write_value(self.lines, key, text)
        for low, high in self.page.constraints:
            if key == low and self.value(high) < value:
                self.set(high, value)
            elif key == high and self.value(low) > value:
                self.set(low, value)

    def reset(self, key):
        if key in self.marks:
            write_value(self.lines, key, self.marks.pop(key))

    def reset_all(self):
        for key in list(self.marks):
            self.reset(key)

    # ------------------------------------------------------------------ writing
    def text(self):
        return join_marks(self.lines, self.marks)

    def save(self):
        text = self.text()
        if text == self.on_disk:
            return
        self.check(text)
        data = text.encode()
        try:
            fd = os.open(TUNING, os.O_WRONLY)              # in place: the directory belongs to root
        except FileNotFoundError:
            raise Error("The camera's tuning file is not installed:  sudo ~/SL_Intel_Linux/install.sh libcamera")
        except PermissionError:
            raise Error("The camera's tuning file is not writable for you. Run once:  sudo ~/SL_Intel_Linux/install.sh gui")
        try:
            old = os.fstat(fd).st_size
            os.pwrite(fd, data + b"\n" * max(0, old - len(data)), 0)
            os.ftruncate(fd, len(data))
        finally:
            os.close(fd)
        self.on_disk = text
        self.needs_restart = True

    def check(self, text):
        """Refuses to write a file that libcamera could not read. Without PyYAML the check is skipped."""
        try:
            import yaml
        except ImportError:
            return
        try:
            doc = yaml.safe_load(text)
            algorithms = {name: body for entry in doc["algorithms"] for name, body in entry.items()}
            for key in self.settings:
                if self.present(key):
                    section, name = key.split(".", 1)
                    if abs(float(algorithms[section][name]) - self.value(key)) > 1e-9:
                        raise ValueError(key)
        except Exception as e:                             # noqa: BLE001  whatever is wrong, the file is not written
            raise Error(f"The changed tuning would not be readable ({type(e).__name__}: {e}); nothing was written.")

    def restart(self):
        """Starts the camera service again so that the tuning is read. Sound stops for a moment."""
        self.restarts += 1
        self.needs_restart = False
        if DRY:
            return True
        try:
            return subprocess.run(["systemctl", "--user", "restart", "wireplumber"], timeout=20).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    # ------------------------------------------------------------------ state
    def changed_elsewhere(self):
        try:
            return open(TUNING, encoding="utf-8").read() != self.on_disk
        except OSError:
            return False

    def paths(self):
        return [TUNING]

    def available(self):
        if not self.on_disk or not any(self.present(k) for k in self.settings):
            return False, ("The camera tuning of this project is not installed.\n"
                           "sudo ~/SL_Intel_Linux/install.sh libcamera")
        return True, ""

    def notes(self):
        if self.on_disk and not os.access(TUNING, os.W_OK):
            return ["The camera's tuning file is not writable for you yet. Run once:  sudo ~/SL_Intel_Linux/install.sh gui"]
        return []
