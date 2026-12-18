"""What is installed and running: a few facts for the Status page, and the report of install.sh."""
import os
import subprocess

from . import camera, speakers, touchpad

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_NOTE = os.path.join(os.path.dirname(HERE), "repository")     # written by install.sh: where the checkout is


def repository():
    """The checkout of SL_Intel_Linux, or None: next to this program when it runs from the checkout, else where
    install.sh said it was."""
    candidates = [os.path.dirname(os.path.dirname(HERE))]
    try:
        candidates.append(open(REPO_NOTE, encoding="utf-8").read().strip())
    except OSError:
        pass
    candidates.append(os.path.expanduser("~/SL_Intel_Linux"))
    for path in candidates:
        if path and os.path.isfile(os.path.join(path, "install.sh")) and os.path.isdir(os.path.join(path, "iptsd")):
            return path
    return None


def facts(backends):
    """(title, text, good) for the rows of the Status page."""
    rows = []
    pad = backends["touchpad"]
    ok, why = pad.available()
    notes = pad.notes() if ok else [why.split("\n")[0]]
    units = touchpad.daemon_units()
    if ok and not notes:
        rows.append(("Touchpad daemon", f"running ({', '.join(units) if units else 'iptsd'}); every setting applies "
                     "while it runs", True))
    else:
        rows.append(("Touchpad daemon", " ".join(notes), False))
    if ok:
        adaptive = "adaptive" if pad.value("ClickAdaptive") else "fixed"
        rows.append(("Click", f"{pad.value('ClickForce'):.0f} g, {adaptive}, feedback {pad.value('HapticIntensity'):.0f}", True))

    spk = backends["speakers"]
    ok, why = spk.available()
    if ok:
        notes = spk.notes()
        rows.append(("Speaker tuning", notes[0] if notes else ("active" if spk.value("Enable") else "installed, switched off"),
                     not notes))
    else:
        # the second step of an installation, per user: missing is something to do, taken out is a choice
        if spk.removed_by_choice():
            rows.append(("Speaker tuning", "taken out by you; back with:  ~/SL_Intel_Linux/install.sh audio", None))
        else:
            rows.append(("Speaker tuning", "not installed for you. Run, without sudo:  ~/SL_Intel_Linux/install.sh audio", False))

    cam = backends["camera"]
    ok, why = cam.available()
    if ok:
        notes = cam.notes()
        changed = len(cam.marks)
        text = notes[0] if notes else ("installed" + (f", {changed} value{'s' if changed != 1 else ''} changed here" if changed else ""))
        rows.append(("Camera tuning", text, not notes))
    else:
        rows.append(("Camera tuning", why.replace("\n", "  "), False))
    return rows


def report():
    """The output of `install.sh status`, which needs no root, or why there is none."""
    repo = repository()
    if repo is None:
        return "The checkout of SL_Intel_Linux was not found, so its report cannot be run.\n(expected in ~/SL_Intel_Linux)"
    try:
        r = subprocess.run([os.path.join(repo, "install.sh"), "status"], capture_output=True, text=True, timeout=120,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        return f"{repo}/install.sh status did not run: {e}"
    return (r.stdout + r.stderr).strip() or "(no output)"
