"""The touchpad's settings: the configuration files of iptsd.

iptsd reads /etc/iptsd.conf and then /etc/iptsd.d/*.conf in the order of their names, and applies a change
to any of them while it runs (our fork, floopflop/iptsd). This program only writes the last of them,
99-zz-touchpad-settings.conf, which `sudo ./install.sh iptsd` makes writable for the administrators' group
and which tools/sl7-touchpad writes as well. It holds only what was changed: a value that is put back to
what the other files say is taken out again, so the defaults of the repository keep applying to it.
"""
import grp
import os
import re
import subprocess

from . import schema

CONFIG_DIR = os.environ.get("SL7_TOUCHPAD_CONFIG_DIR", "/etc/iptsd.d")        # another directory: for tests
MAIN_CONFIG = os.path.join(os.path.dirname(CONFIG_DIR.rstrip("/")), "iptsd.conf")
SETTINGS_NAME = "99-zz-touchpad-settings.conf"
SETTINGS = os.path.join(CONFIG_DIR, SETTINGS_NAME)
DAEMON = os.environ.get("SL7_IPTSD", "/usr/local/bin/iptsd")
LIVE_MARK = b"Settings changed: applied"       # a message of the iptsd that applies every setting while it runs
HEADER = "# Written by sl7-settings and sl7-touchpad; iptsd applies changes to this file while it runs."
SECTIONS = ("Touchpad", "Contacts")


class Error(Exception):
    pass


def parse(path):
    """One configuration file as {section: {key: (name as written, value)}}, both in lower case, read the way
    iptsd reads it: names without regard to case, a comment after a value only behind " ;", the first of two
    lines for one key."""
    try:
        with open(path, "rb") as f:
            return parse_text(f.read())
    except OSError:
        return {}


def parse_text(data):
    """parse() for the bytes of a file."""
    found, section = {}, None
    for line in data.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if line.startswith("["):
            section = line.strip("[]").strip().lower()
        elif section and line and not line.startswith(("#", ";")):
            m = re.match(r"([^=:\s]+)\s*[=:]\s*(.*)", line)
            if m:
                value = re.split(r"\s;", m.group(2), maxsplit=1)[0].strip()
                found.setdefault(section, {}).setdefault(m.group(1).lower(), (m.group(1), value))
    return found


def number(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def truth(text):
    return str(text).strip().lower() in ("true", "1", "yes", "on")


class Touchpad:
    page = schema.TOUCHPAD

    def __init__(self):
        self.settings = schema.by_key(self.page)
        self.shipped = {}          # what the other files say: {section: {key: (name, value)}}
        self.own = {}              # what the settings file says, the same shape
        self.on_disk = None        # the bytes of the settings file as this program last read or wrote them
        self.load()

    # ------------------------------------------------------------------ reading
    def load(self):
        merged = parse(MAIN_CONFIG)
        try:
            names = sorted(os.listdir(CONFIG_DIR))
        except OSError:
            names = []
        for name in names:
            if name == SETTINGS_NAME or not name.endswith(".conf"):
                continue
            for section, keys in parse(os.path.join(CONFIG_DIR, name)).items():
                merged.setdefault(section, {}).update(keys)
        self.shipped = merged
        self.on_disk = self._settings_bytes()
        self.own = parse_text(self.on_disk or b"")

    @staticmethod
    def _settings_bytes():
        try:
            with open(SETTINGS, "rb") as f:
                return f.read()
        except OSError:
            return None

    def _text(self, where, setting):
        entry = where.get(setting.section.lower(), {}).get(setting.key.lower())
        return entry[1] if entry else None

    def _convert(self, setting, text):
        if text is None:
            return None
        if setting.kind == schema.SWITCH:
            return truth(text)
        return number(text)

    def default(self, key):
        """What holds when the settings file says nothing: the other files, or iptsd's own default."""
        setting = self.settings[key]
        value = self._convert(setting, self._text(self.shipped, setting))
        if value is None:
            value = setting.default
        return self._shown(key, value, self.shipped)

    def value(self, key):
        setting = self.settings[key]
        value = self._convert(setting, self._text(self.own, setting))
        if value is None:
            return self.default(key)
        return self._shown(key, value, self.own)

    def _shown(self, key, value, where):
        """Values that mean "not set" to iptsd are shown as what the pad then does."""
        if key == "ClickForce" and value <= 0:
            return 150.0
        if key == "HapticIntensity" and value < 0:
            return 50.0
        if key == "TwoFingerMotionScale" and value < 0:
            return self.value("MultiFingerMotionScale") if where is self.own else self.default("MultiFingerMotionScale")
        return value

    def is_set(self, key):
        return self.value(key) != self.default(key)

    # ------------------------------------------------------------------ changing
    def set(self, key, value):
        setting = self.settings[key]
        value = schema.snap(setting, value)
        section = self.own.setdefault(setting.section.lower(), {})
        if value == self.default(key) and not self._pinned(key):
            section.pop(key.lower(), None)
        else:
            section[key.lower()] = (key, schema.fmt(setting, value))
        # the adaptive thresholds start from a click weight: without one iptsd leaves the click to the firmware
        if key == "ClickAdaptive" and self._text(self.shipped, self.settings["ClickForce"]) is None \
                and self._text(self.own, self.settings["ClickForce"]) is None:
            section["clickforce"] = ("ClickForce", "150")
        for low, high in self.page.constraints:
            if key == low and self.value(high) < value:
                self.set(high, value)
            elif key == high and self.value(low) > value:
                self.set(low, value)

    def _pinned(self, key):
        """A value that iptsd would not use by itself is written even when it is what is shown."""
        if key not in ("ClickForce", "HapticIntensity"):
            return False
        # no other file sets it, or sets it to "the firmware's own": then iptsd sends nothing, and with a
        # click weight in this file it does (and follows the situation on the pad, if adaptive is on)
        raw = number(self._text(self.shipped, self.settings[key]))
        return raw is None or raw < 0 or (key == "ClickForce" and raw == 0)

    def reset(self, key):
        self.own.get(self.settings[key].section.lower(), {}).pop(key.lower(), None)

    def reset_all(self):
        for setting in self.settings.values():
            self.reset(setting.key)

    # ------------------------------------------------------------------ writing
    def text(self):
        lines = [HEADER]
        names = list(SECTIONS) + sorted(s for s in self.own if s not in [n.lower() for n in SECTIONS])
        for name in names:
            keys = self.own.get(name.lower(), {})
            if not keys:
                continue
            lines.append(f"[{name if name in SECTIONS else name.capitalize()}]")
            # in the order of the pages, then whatever else was in the file
            known = [s.key.lower() for s in schema.settings_of(self.page) if s.section.lower() == name.lower()]
            for k in known + sorted(k for k in keys if k not in known):
                if k in keys:
                    lines.append(f"{keys[k][0]} = {keys[k][1]}")
        return "\n".join(lines) + "\n"

    def save(self):
        data = self.text().encode()
        try:
            fd = os.open(SETTINGS, os.O_WRONLY)              # in place: the directory belongs to root
        except FileNotFoundError:
            raise Error("The touchpad's settings file does not exist yet. Run once:  sudo ~/SL_Intel_Linux/install.sh iptsd")
        except PermissionError:
            try:
                group = grp.getgrgid(os.stat(SETTINGS).st_gid).gr_name
            except (OSError, KeyError):
                group = "administrators'"
            raise Error(f"The touchpad's settings file is not writable for you (it is for the {group} group).")
        try:
            # One write that leaves a file iptsd can read whenever it looks: the new text, and blank lines over
            # what is left of the old one. Then the blank lines are cut off.
            old = os.fstat(fd).st_size
            os.pwrite(fd, data + b"\n" * max(0, old - len(data)), 0)
            os.ftruncate(fd, len(data))
        finally:
            os.close(fd)
        self.on_disk = data

    def changed_elsewhere(self):
        """Whether the settings file holds something else than this program last read or wrote: sl7-touchpad,
        an installer or an editor has been at it.

        The comparison is with what was last READ as well, not only with what was last written. Compared with
        the last write alone, a file that somebody changed and then put back byte for byte looked unchanged
        although the values in between had been loaded, and before the first write every file looked changed,
        so that a reload could throw away a change that was waiting to be saved."""
        return self._settings_bytes() != self.on_disk

    # ------------------------------------------------------------------ state of the daemon
    def paths(self):
        return [SETTINGS]

    def available(self):
        if not os.path.exists(SETTINGS):
            return False, ("The touchpad daemon of this project is not installed.\n"
                           "sudo ~/SL_Intel_Linux/install.sh iptsd")
        return True, ""

    def notes(self):
        """Things that keep a setting from doing anything, for a banner."""
        notes = []
        if not os.access(SETTINGS, os.W_OK):
            notes.append("The settings file is not writable for you: changes cannot be saved.")
        try:
            with open(DAEMON, "rb") as f:
                if LIVE_MARK not in f.read():
                    notes.append("The installed touchpad daemon only applies the click settings while it runs. "
                                 "For the rest:  sudo ~/SL_Intel_Linux/install.sh iptsd")
        except OSError:
            notes.append("The touchpad daemon is not installed:  sudo ~/SL_Intel_Linux/install.sh iptsd")
        running = daemon_units()
        if running is not None and not running:
            notes.append("The touchpad daemon is not running, so nothing applies the settings.")
        return notes


def daemon_units():
    """The iptsd units that are running, or None when systemd cannot be asked."""
    if os.environ.get("SL7_SETTINGS_DRY"):
        return ["iptsd@test.service"]
    try:
        out = subprocess.run(["systemctl", "list-units", "--plain", "--no-legend", "--state=running", "iptsd@*.service"],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return [line.split()[0] for line in out.splitlines() if line.strip()]
