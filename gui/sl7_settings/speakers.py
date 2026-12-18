"""The speakers' settings: the controls of the speaker plugin that audio/install.sh sets up.

They live in two places. ~/.config/sl7-audio/speaker-graph.conf is what WirePlumber loads when the speaker
appears, so it decides what holds after the next login; audio/install.sh keeps the values it finds there.
The filter that is running takes a control through PipeWire (`pw-cli set-param`). A change goes to both.

The volume curve ("Taper") changes how loud a slider position is, so the slider is moved along with it: the
loudness stays where it was. The quieter of the two steps is always taken first.
"""
import json
import os
import queue
import re
import subprocess
import tempfile
import threading

from . import schema

GRAPH = os.environ.get("SL7_AUDIO_GRAPH", os.path.expanduser("~/.config/sl7-audio/speaker-graph.conf"))
BY_CHOICE = os.path.join(os.path.dirname(GRAPH), "stock-by-choice")     # left by audio/install.sh remove
SINK = "sl7_speaker"
DRY = bool(os.environ.get("SL7_SETTINGS_DRY"))          # tests: nothing is sent to PipeWire
CONTROL = r'^(\s*"{name}"\s*=\s*)(-?[0-9][0-9.]*)'


class Error(Exception):
    pass


def run(args, timeout=5):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None


class Speakers:
    page = schema.SPEAKERS

    def __init__(self):
        self.settings = schema.by_key(self.page)
        self.text = ""
        self.values = {}
        self.sent = []             # what went to the running filter: (control, value), for tests
        self.pending = {}          # controls changed since the last save
        self.node = None
        self.jobs = None           # what is on its way to the running filter, done by one thread in order
        self.load()

    # ------------------------------------------------------------------ reading
    def load(self):
        try:
            self.text = open(GRAPH, encoding="utf-8").read()
        except OSError:
            self.text = ""
        self.values = {}
        for key in self.settings:
            m = re.search(CONTROL.format(name=re.escape(key)), self.text, re.M)
            if m:
                self.values[key] = float(m.group(2))
        self.pending = {}

    def default(self, key):
        return self._typed(key, self.settings[key].default)

    def value(self, key):
        value = self.values.get(key)
        return self.default(key) if value is None else self._typed(key, value)

    def _typed(self, key, value):
        if value is None:
            return None
        if self.settings[key].kind == schema.SWITCH:
            return bool(float(value) >= 0.5)
        return float(value)

    def is_set(self, key):
        return self.settings[key].kind != schema.INFO and self.value(key) != self.default(key)

    # ------------------------------------------------------------------ changing
    def set(self, key, value):
        setting = self.settings[key]
        if setting.kind == schema.INFO or key not in self.values:
            return
        old = self.values[key]
        new = float(bool(value)) if setting.kind == schema.SWITCH else float(schema.snap(setting, value))
        if new == old:
            return
        self.values[key] = new
        self.pending.setdefault(key, old)          # the value it had when the file was last written

    def reset(self, key):
        if self.settings[key].kind != schema.INFO:
            self.set(key, self.default(key))

    def reset_all(self):
        for key in self.settings:
            self.reset(key)

    # ------------------------------------------------------------------ writing
    def save(self):
        if not self.pending:
            return
        pending, self.pending = self.pending, {}
        text = self.text
        for key in pending:
            value = self.values[key]
            shown = f"{value:.4f}".rstrip("0")
            shown += "0" if shown.endswith(".") else ""
            text, n = re.subn(CONTROL.format(name=re.escape(key)), lambda m: m.group(1) + shown, text, count=1, flags=re.M)
            if n != 1:
                raise Error(f"No control \"{key}\" in {GRAPH}: run ./audio/install.sh")
        try:
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(GRAPH), prefix=".speaker-graph.")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            os.chmod(tmp, os.stat(GRAPH).st_mode & 0o777)
            os.replace(tmp, GRAPH)
        except OSError as e:
            raise Error(f"Could not write {GRAPH}: {e.strerror}")
        self.text = text
        changes = {key: (old, self.values[key]) for key, old in pending.items()}
        if DRY:
            self.apply_live(changes)
            return
        # PipeWire is asked by a thread of its own: the window must not wait for it
        if self.jobs is None:
            self.jobs = queue.Queue()
            threading.Thread(target=self.worker, daemon=True).start()
        self.jobs.put(changes)

    def worker(self):
        while True:
            changes = self.jobs.get()
            try:
                self.apply_live(changes)
            except Exception:                              # noqa: BLE001  the file is written; the filter gets it at its next start
                pass

    def apply_live(self, changes):
        """The running filter. A missing sink is no error: the file holds for when it appears.
        changes: {control: (the value it had, the value it has now)}."""
        order = list(changes)
        if "Taper" in changes:
            old, new = changes["Taper"]
            position = self.sink_position()
            moved = position ** (old / new) if position and position > 0 else None
            # a lower power is louder at the same position: then the slider goes down first
            steps = [("volume", moved), ("Taper", new)] if new < old else [("Taper", new), ("volume", moved)]
            order.remove("Taper")
            for what, value in steps:
                if what == "Taper":
                    self.send("Taper", value)
                elif value is not None:
                    self.set_sink_position(value)
        for key in order:
            self.send(key, changes[key][1])

    def send(self, key, value):
        self.sent.append((key, value))
        if DRY:
            return
        for attempt in (0, 1):
            node = self.node or self.find_node()
            if node is None:
                return
            r = run(["pw-cli", "set-param", str(node), "Props", f'{{ params = [ "sl7:{key}" {value:g} ] }}'])
            if r is not None and r.returncode == 0:
                self.node = node
                return
            self.node = None                         # the filter was started again under another number

    def find_node(self):
        r = run(["pw-dump"])
        if r is None or r.returncode != 0:
            return None
        try:
            for o in json.loads(r.stdout):
                if ((o.get("info") or {}).get("props") or {}).get("node.name") == SINK:
                    return o["id"]
        except (ValueError, KeyError, TypeError):
            pass
        return None

    def sink_position(self):
        """The volume slider's position, 0 to 1 and beyond, or None when the sink is not there."""
        if DRY:
            return getattr(self, "dry_position", None)
        r = run(["pactl", "get-sink-volume", SINK])
        m = re.search(r"(\d+(?:\.\d+)?)%", r.stdout) if r is not None and r.returncode == 0 else None
        return float(m.group(1)) / 100 if m else None

    def set_sink_position(self, position):
        position = min(max(position, 0.0), 1.0)
        self.sent.append(("volume", round(position, 4)))
        if DRY:
            self.dry_position = position
            return
        run(["pactl", "set-sink-volume", SINK, f"{position * 100:.0f}%"])

    # ------------------------------------------------------------------ state
    def changed_elsewhere(self):
        try:
            return open(GRAPH, encoding="utf-8").read() != self.text
        except OSError:
            return False

    def paths(self):
        return [GRAPH]

    def removed_by_choice(self):
        """Whether the user took the speaker tuning out again, as opposed to never having installed it."""
        return not self.values and os.path.exists(BY_CHOICE)

    def available(self):
        if not self.values:
            return False, ("The speaker tuning is not installed for you. It is set up per user, without sudo:\n"
                           "~/SL_Intel_Linux/install.sh audio")
        return True, ""

    def notes(self):
        if DRY:
            return []
        if self.find_node() is None:
            return ["The speaker device is not running right now. Changes are saved and hold when it starts."]
        return []
