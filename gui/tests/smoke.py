#!/usr/bin/python3 -I
"""The window of sl7-settings, started without a screen and driven through its own widgets: gui/tests/smoke.py [DIR]

It runs on GTK's Broadway backend (gtk4-broadwayd), on copies of the settings files in a temporary directory,
and sends nothing to PipeWire or systemd (SL7_SETTINGS_DRY). With DIR, a picture of every page is saved there.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
SHOTS = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else None
TMP = tempfile.mkdtemp(prefix="sl7-settings-smoke.")
ETC = os.path.join(TMP, "etc", "iptsd.d")
os.makedirs(ETC)

display = f":{90 + os.getpid() % 100}"
broadway = subprocess.Popen(["gtk4-broadwayd", display], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(0.8)
os.environ.update({
    "GDK_BACKEND": "broadway", "BROADWAY_DISPLAY": display, "GSK_RENDERER": "cairo",
    "SL7_TOUCHPAD_CONFIG_DIR": ETC, "SL7_AUDIO_GRAPH": os.path.join(TMP, "speaker-graph.conf"),
    "SL7_CAMERA_TUNING": os.path.join(TMP, "ov02c10.yaml"), "SL7_SETTINGS_DRY": "1", "SL7_IPTSD": os.path.join(TMP, "iptsd"),
})
sys.path.insert(0, os.path.dirname(HERE))

SHIPPED = os.path.join(REPO, "configs/etc/iptsd.d/99-surface-laptop-7-touchpad.conf")
shutil.copy(SHIPPED, ETC)
OWN = os.path.join(ETC, "99-zz-touchpad-settings.conf")
open(OWN, "w").write("[Touchpad]\nClickForce = 110\nClickAdaptive = true\nHapticIntensity = 75\n")
open(os.environ["SL7_IPTSD"], "wb").write(b"Settings changed: applied")
installed = os.path.expanduser("~/.config/sl7-audio/speaker-graph.conf")
if os.path.exists(installed):
    shutil.copy(installed, os.environ["SL7_AUDIO_GRAPH"])
shutil.copy(os.path.join(REPO, "libcamera/tuning/ov02c10.yaml"), os.environ["SL7_CAMERA_TUNING"])
ORIGINAL_TUNING = open(os.environ["SL7_CAMERA_TUNING"]).read()

import gi                                                          # noqa: E402
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")
from gi.repository import Adw, Gdk, GLib, Graphene, Gsk, Gtk       # noqa: E402

from sl7_settings import app, schema                               # noqa: E402

bad = 0


def check(ok, what):
    global bad
    print(("ok    " if ok else "FAIL  ") + what, flush=True)
    bad += not ok


def read(path):
    return open(path, encoding="utf-8").read()


def shot(widget, name):
    """A picture of a widget as it is laid out, also of what a scrolled window around it would cut off."""
    if not SHOTS:
        return
    os.makedirs(SHOTS, exist_ok=True)
    width, height = widget.get_width(), widget.get_height()
    # Without a browser attached, Broadway does not always get round to a new layout, and a widget that
    # waits for one paints nothing: it is laid out here, at the size it has.
    widget.allocate(width, height, -1, None)
    rect = Graphene.Rect().init(0, 0, width, height)
    snapshot = Gtk.Snapshot()
    background = Gdk.RGBA()
    background.parse("#222226" if Adw.StyleManager.get_default().get_dark() else "#fafafb")
    snapshot.append_color(background, rect)
    # drawn now, by the widget itself: a paintable of the widget would show what was drawn for the last frame,
    # and without a browser attached that may be nothing
    widget.get_parent().snapshot_child(widget, snapshot)
    renderer = Gsk.CairoRenderer()
    renderer.realize_for_display(widget.get_display())
    renderer.render_texture(snapshot.to_node(), rect).save_to_png(os.path.join(SHOTS, name + ".png"))
    renderer.unrealize()


def inside(widget, kind):
    """The first widget of a kind below a widget."""
    if isinstance(widget, kind):
        return widget
    child = widget.get_first_child()
    while child is not None:
        found = inside(child, kind)
        if found is not None:
            return found
        child = child.get_next_sibling()
    return None


def whole(page):
    """What a page scrolls: all of it."""
    return inside(page, Gtk.Viewport).get_child()


def scroll_controllers(widget, found):
    if isinstance(widget, (Gtk.Scale, Gtk.SpinButton)):
        controllers = widget.observe_controllers()
        for i in range(controllers.get_n_items()):
            c = controllers.get_item(i)
            if isinstance(c, Gtk.EventControllerScroll):
                found.append(c.get_propagation_phase())
    child = widget.get_first_child()
    while child is not None:
        scroll_controllers(child, found)
        child = child.get_next_sibling()
    return found


def drive(window):
    pad, spk, cam = (window.pages[n] for n in ("touchpad", "speakers", "camera"))
    Gtk.Settings.get_default().set_property("gtk-enable-animations", False)      # expanders open at once
    if os.environ.get("SL7_SMOKE_LIGHT"):
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)

    def steps():
        yield 600
        check(all(p.widgets for p in (pad, spk, cam)) and len(pad.widgets) == 30 and len(spk.widgets) == 8 and len(cam.widgets) == 8,
              f"the window has all three pages with {len(pad.widgets)}, {len(spk.widgets)} and {len(cam.widgets)} settings")
        phases = scroll_controllers(window, [])
        check(len(phases) >= 30 and all(p == Gtk.PropagationPhase.NONE for p in phases),
              f"none of the {len(phases)} sliders and number fields takes scrolling for itself")
        check(read(OWN) == "[Touchpad]\nClickForce = 110\nClickAdaptive = true\nHapticIntensity = 75\n"
              and read(os.environ["SL7_CAMERA_TUNING"]) == ORIGINAL_TUNING and not spk.backend.sent,
              "opening the window writes nothing and sends nothing")

        for name in ("touchpad", "speakers", "camera", "status"):
            window.stack.set_visible_child_name(name)
            yield 400
            shot(window.get_content(), name)

        # --- touchpad: a slider, its reset button, a number field, a switch, a constraint
        window.stack.set_visible_child_name("touchpad")
        put, button = pad.widgets["ClickForce"]
        check(not button.get_sensitive(), "click weight at its default: no reset button")
        # the first change of the session, and the Status page opened before it is saved: opening it looks
        # for changes by others, and must not take the file as it was for one
        put(125)
        window.stack.set_visible_child_name("status")
        yield 400
        check("ClickForce = 125" in read(OWN) and pad.backend.value("ClickForce") == 125
              and any("125 g" in row.get_subtitle() for row in window.status.rows),
              "the first change, with the Status page opened before it was saved: 125 g is written and shown, not lost")
        window.stack.set_visible_child_name("touchpad")
        check("ClickForce = 125" in read(OWN) and button.get_sensitive() and "110 g" in button.get_tooltip_text(),
              "moving the click weight slider to 125 g writes it and offers to go back to 110 g")
        button.emit("clicked")
        yield 400
        check("ClickForce" not in read(OWN) and not button.get_sensitive() and pad.backend.value("ClickForce") == 110,
              "the reset button takes it out of the file again: the repository's 110 g")
        pad.widgets["FilterBeta"][0](0.8)
        pad.widgets["ClickAdaptive"][0](False)
        pad.widgets["ActivationThreshold"][0](18)
        yield 400
        text = read(OWN)
        check(all(x in text for x in ("FilterBeta = 0.8", "ClickAdaptive = false", "[Contacts]\nActivationThreshold = 18\nDeactivationThreshold = 18"))
              and "HapticIntensity = 75" in text,
              "a number field, a switch and a threshold are written; the deactivation threshold came down with the activation threshold")

        # --- sl7-touchpad writes the same file while the window is open
        as_saved = open(OWN, "rb").read()
        subprocess.run([sys.executable, "-I", os.path.join(REPO, "tools/sl7-touchpad"), "click", "firm"], capture_output=True, env=dict(os.environ))
        yield 800
        check(pad.backend.value("ClickForce") == 190 and "FilterBeta = 0.8" in read(OWN),
              "sl7-touchpad click firm in a terminal: the window shows 190 g, and the tool kept the window's values")
        # ... and the file goes back to exactly what the window had saved: that is a change too
        with open(OWN, "wb") as f:
            f.write(as_saved)
        yield 800
        check(pad.backend.value("ClickForce") == 110 and not pad.widgets["ClickForce"][1].get_sensitive(),
              "the file put back byte for byte to what the window last saved: the window shows 110 g again, not 190")
        pad.widgets["FilterBeta"][0](0.7)
        yield 400
        check("ClickForce" not in read(OWN) and "FilterBeta = 0.7" in read(OWN),
              "and the next change in the window does not write the 190 g back")
        for expander in pad.expanders:
            expander.set_expanded(True)
        yield 500
        shot(whole(pad), "touchpad-all")
        pad.reset_all()
        yield 400
        check(read(OWN).strip() == "# Written by sl7-settings and sl7-touchpad; iptsd applies changes to this file while it runs.",
              "Reset This Page empties the settings file")

        # --- speakers
        window.stack.set_visible_child_name("speakers")
        if spk.widgets:
            graph = read(os.environ["SL7_AUDIO_GRAPH"])
            spk.widgets["Bass limit"][0](40)
            spk.widgets["Stages"][0](27)
            yield 400
            now = read(os.environ["SL7_AUDIO_GRAPH"])
            differ = [y for x, y in zip(graph.split("\n"), now.split("\n")) if x != y]
            check(len(differ) == 2 and sorted(spk.backend.sent) == [("Bass limit", 40.0), ("Stages", 27.0)],
                  "speakers: bass lift and one stage switched off are two changed lines and two controls sent")
            for expander in getattr(spk, "expanders", []):
                expander.set_expanded(True)
            yield 400
            shot(whole(spk), "speakers-all")
            spk.reset_all()
            yield 400
            check(all(not spk.backend.is_set(k) for k in spk.backend.settings), "speakers: Reset This Page puts the controls back")

        # --- camera
        window.stack.set_visible_child_name("camera")
        check(not cam.restart_banner.get_revealed(), "camera: no restart is offered before anything changed")
        cam.widgets["Agc.exposureValue"][0](-0.2)
        cam.widgets["Agc.flickerPeriod"][0](10000)
        yield 400
        text = read(os.environ["SL7_CAMERA_TUNING"])
        check("exposureValue: -0.2" in text and "flickerPeriod: 10000" in text and "(default -0.5)" in text and cam.restart_banner.get_revealed(),
              "camera: brightness and mains frequency are written, and the restart of the camera service is offered")
        shot(window.get_content(), "camera-changed")
        shot(whole(cam), "camera-all")
        cam.restart_banner.emit("button-clicked")
        yield 300
        check(cam.backend.restarts == 1 and not cam.restart_banner.get_revealed(), "camera: Restart now restarts it once and the banner goes")
        cam.reset_all()
        yield 400
        check(read(os.environ["SL7_CAMERA_TUNING"]) == ORIGINAL_TUNING, "camera: Reset This Page gives back the repository's tuning byte for byte")

        window.close()
        yield 200

    runner = steps()

    def advance():
        try:
            delay = next(runner)
        except StopIteration:
            return GLib.SOURCE_REMOVE
        except Exception:                                  # noqa: BLE001
            import traceback
            traceback.print_exc()
            global bad
            bad += 1
            window.close()
            return GLib.SOURCE_REMOVE
        GLib.timeout_add(delay, advance)
        return GLib.SOURCE_REMOVE

    GLib.idle_add(advance)


try:
    application = app.Application(on_ready=drive)
    application.run([])
finally:
    broadway.terminate()
    shutil.rmtree(TMP, ignore_errors=True)
print("FAILED" if bad else "ALL OK")
sys.exit(1 if bad else 0)
