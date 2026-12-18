"""The window of sl7-settings (GTK 4 and libadwaita).

One page per backend, built from the table in schema.py. A change is put into the backend at once and saved
a moment later (SAVE_DELAY_MS), so that dragging a slider writes when the hand pauses and not at every step.
The backends say where the values go and when they hold; nothing here knows about files.
"""
import os
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk      # noqa: E402

from . import APP_ID, VERSION, WEBSITE, camera, schema, speakers, status, touchpad      # noqa: E402

SAVE_DELAY_MS = 150
DRY = bool(os.environ.get("SL7_SETTINGS_DRY"))


def no_scroll(widget):
    """Sliders and number fields take the scroll wheel and two-finger scrolling for themselves, so scrolling a
    page would change whatever setting passes under the pointer. Their scroll controllers are switched off and
    the page scrolls instead."""
    if isinstance(widget, (Gtk.Scale, Gtk.SpinButton)):        # not every Gtk.Range: the scrollbars are ranges too
        controllers = widget.observe_controllers()
        for i in range(controllers.get_n_items()):
            controller = controllers.get_item(i)
            if isinstance(controller, Gtk.EventControllerScroll):
                controller.set_propagation_phase(Gtk.PropagationPhase.NONE)
    child = widget.get_first_child()
    while child is not None:
        no_scroll(child)
        child = child.get_next_sibling()


def shown(setting, value):
    text = schema.fmt(setting, value)
    return f"{text} {setting.unit}" if setting.unit else text


class SettingsPage(Gtk.Box):
    """The page of one backend: its banners, and its settings or why there are none."""

    def __init__(self, window, backend):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.window, self.backend, self.page = window, backend, backend.page
        self.widgets = {}                  # key: (set the widget from a value, the reset button or None)
        self.updating = False
        self.save_timer = 0
        self.monitors = []

        self.banners = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.append(self.banners)
        self.restart_banner = None

        ok, why = backend.available()
        if not ok:
            self.append(self.missing(why))
            return

        self.prefs = Adw.PreferencesPage(vexpand=True)
        self.append(self.prefs)
        self.build()
        no_scroll(self.prefs)
        self.refresh()
        self.show_notes()
        self.watch()

    # ------------------------------------------------------------------ building
    def missing(self, why):
        lines = why.split("\n")
        page = Adw.StatusPage(icon_name=self.page.icon, title=lines[0], vexpand=True)
        if len(lines) > 1:
            command = Gtk.Label(label="\n".join(lines[1:]), selectable=True, halign=Gtk.Align.CENTER)
            command.add_css_class("monospace")
            page.set_child(command)
        return page

    def build(self):
        card = None
        for group in self.page.groups:
            if not group.expander or group.card or card is None:
                card = Adw.PreferencesGroup(title=group.card if group.expander else group.title, description=group.description)
                self.prefs.add(card)
            if group.expander:
                expander = Adw.ExpanderRow(title=group.title, subtitle=group.expander)
                card.add(expander)
                for setting in group.settings:
                    expander.add_row(self.row(setting))
                self.expanders = getattr(self, "expanders", []) + [expander]
            else:
                for setting in group.settings:
                    card.add(self.row(setting))
        if self.page.name == "touchpad":
            card = Adw.PreferencesGroup(title="Desktop")
            row = Adw.ActionRow(title="Pointer speed, tap to click, scroll direction",
                                subtitle="These belong to the desktop: Settings, Mouse and Touchpad", activatable=True)
            row.add_suffix(Gtk.Image(icon_name="adw-external-link-symbolic"))
            row.connect("activated", lambda *_: self.window.open_desktop_settings())
            card.add(row)
            self.prefs.add(card)

    def row(self, setting):
        make = {schema.SWITCH: self.switch_row, schema.CHOICE: self.choice_row, schema.FLAGS: self.flags_row,
                schema.INFO: self.info_row}.get(setting.kind, self.slider_row if setting.slider else self.spin_row)
        row = make(setting)
        where = self.backend.paths()[0]
        row.set_tooltip_text(f"{setting.key} in {where}")
        return row

    def reset_button(self, setting):
        button = Gtk.Button(icon_name="edit-undo-symbolic", valign=Gtk.Align.CENTER)
        button.add_css_class("flat")
        button.connect("clicked", lambda *_: self.reset(setting.key))
        return button

    def slider_row(self, setting):
        """Title, value and reset button in one line, the explanation below it, the slider below that: all
        of them as wide as the row."""
        row = Adw.PreferencesRow(title=setting.title, activatable=False, focusable=False)
        adjustment = Gtk.Adjustment(lower=setting.lo, upper=setting.hi, step_increment=setting.step,
                                    page_increment=setting.step * 4)
        scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=adjustment, draw_value=False, hexpand=True)
        for value, label in setting.marks:
            scale.add_mark(value, Gtk.PositionType.BOTTOM, label)
        label = Gtk.Label(xalign=1.0, valign=Gtk.Align.CENTER)
        label.add_css_class("numeric")
        button = self.reset_button(setting)
        title = Gtk.Label(label=setting.title, xalign=0.0, hexpand=True, ellipsize=3)
        head = Gtk.Box(spacing=6)
        for widget in (title, label, button):
            head.append(widget)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_top=6, margin_bottom=8, margin_start=12, margin_end=12)
        box.append(head)
        if setting.subtitle:
            subtitle = Gtk.Label(label=setting.subtitle, xalign=0.0, wrap=True, margin_end=40)
            subtitle.add_css_class("dim-label")
            subtitle.add_css_class("caption")
            box.append(subtitle)
        box.append(scale)
        row.set_child(box)

        def snapped(value):
            steps = round((value - setting.lo) / setting.step)
            return min(max(round(setting.lo + steps * setting.step, 6), setting.lo), setting.hi)

        def on_change(_scale, _scroll, value):
            scale.set_value(snapped(value))        # the slider moves on the setting's grid
            return True

        def on_value(_scale):
            label.set_label(shown(setting, scale.get_value()))
            self.changed(setting.key, scale.get_value())

        scale.connect("change-value", on_change)
        scale.connect("value-changed", on_value)

        def put(value):
            scale.set_value(value)
            label.set_label(shown(setting, value))

        self.widgets[setting.key] = (put, button)
        return row

    def spin_row(self, setting):
        adjustment = Gtk.Adjustment(lower=setting.lo, upper=setting.hi, step_increment=setting.step,
                                    page_increment=setting.step * 5)
        title = f"{setting.title} ({setting.unit})" if setting.unit else setting.title
        row = Adw.SpinRow(title=title, subtitle=setting.subtitle, adjustment=adjustment, digits=setting.digits,
                          numeric=True)
        button = self.reset_button(setting)
        row.add_suffix(button)
        row.connect("notify::value", lambda *_: self.changed(setting.key, row.get_value()))
        self.widgets[setting.key] = (row.set_value, button)
        return row

    def switch_row(self, setting):
        row = Adw.SwitchRow(title=setting.title, subtitle=setting.subtitle)
        button = self.reset_button(setting)
        row.add_suffix(button)
        row.connect("notify::active", lambda *_: self.changed(setting.key, row.get_active()))
        self.widgets[setting.key] = (row.set_active, button)
        return row

    def choice_row(self, setting):
        values = [value for value, _ in setting.choices]
        row = Adw.ComboRow(title=setting.title, subtitle=setting.subtitle,
                           model=Gtk.StringList.new([label for _, label in setting.choices]))
        button = self.reset_button(setting)
        row.add_suffix(button)
        row.connect("notify::selected", lambda *_: self.changed(setting.key, values[row.get_selected()]))

        def put(value):
            nearest = min(range(len(values)), key=lambda i: abs(values[i] - value))
            row.set_selected(nearest)

        self.widgets[setting.key] = (put, button)
        return row

    def flags_row(self, setting):
        row = Adw.ExpanderRow(title=setting.title, subtitle=setting.subtitle)
        button = self.reset_button(setting)
        row.add_suffix(button)
        switches = []

        def on_switch(*_):
            self.changed(setting.key, sum(bit for bit, switch in switches if switch.get_active()))

        for bit, title, subtitle in setting.choices:
            switch = Adw.SwitchRow(title=title, subtitle=subtitle)
            switch.connect("notify::active", on_switch)
            switches.append((bit, switch))
            row.add_row(switch)

        def put(value):
            for bit, switch in switches:
                switch.set_active(bool(int(value) & bit))

        self.widgets[setting.key] = (put, button)
        self.expanders = getattr(self, "expanders", []) + [row]
        return row

    def info_row(self, setting):
        row = Adw.ActionRow(title=setting.title, subtitle=setting.subtitle)
        label = Gtk.Label(valign=Gtk.Align.CENTER)
        label.add_css_class("dim-label")
        row.add_suffix(label)

        def put(value):
            names = dict(setting.choices)
            label.set_label("" if value is None else names.get(value, shown(setting, value)))

        self.widgets[setting.key] = (put, None)
        return row

    # ------------------------------------------------------------------ values
    def refresh(self):
        """Every widget from the backend, without that counting as a change."""
        self.updating = True
        try:
            for key, (put, button) in self.widgets.items():
                value = self.backend.value(key)
                if value is not None:
                    put(value)
                if button is not None:
                    changed = self.backend.is_set(key)
                    button.set_sensitive(changed)
                    button.set_opacity(1.0 if changed else 0.0)
                    button.set_tooltip_text(f"Back to {shown(self.backend.settings[key], self.backend.default(key))}"
                                            if changed and self.backend.settings[key].kind == schema.NUMBER else "Back to the default")
        finally:
            self.updating = False

    def changed(self, key, value):
        if self.updating:
            return
        if value == self.backend.value(key):
            return
        self.backend.set(key, value)
        self.refresh()                     # the reset buttons, and what a constraint moved along
        self.schedule_save()

    def reset(self, key):
        self.backend.reset(key)
        self.refresh()
        self.schedule_save()

    def reset_all(self):
        self.backend.reset_all()
        self.refresh()
        self.schedule_save()

    def schedule_save(self):
        if self.save_timer:
            GLib.source_remove(self.save_timer)
        self.save_timer = GLib.timeout_add(SAVE_DELAY_MS, self.save)

    def save(self):
        self.save_timer = 0
        try:
            self.backend.save()
        except (touchpad.Error, speakers.Error, camera.Error) as e:
            self.window.toast(str(e))
        self.show_restart()
        return GLib.SOURCE_REMOVE

    def flush(self):
        """Before the window goes: what is still waiting is written."""
        if self.save_timer:
            GLib.source_remove(self.save_timer)
            self.save()

    # ------------------------------------------------------------------ banners
    def show_notes(self):
        for note in self.backend.notes():
            banner = Adw.Banner(title=note, revealed=True)
            self.banners.append(banner)
        if isinstance(self.backend, camera.Camera):
            self.restart_banner = Adw.Banner(title="Saved. The camera uses the new values once its service has started again; "
                                             "sound pauses for a moment.", button_label="Restart now", revealed=False)
            self.restart_banner.connect("button-clicked", lambda *_: self.restart_camera())
            self.banners.append(self.restart_banner)

    def show_restart(self):
        if self.restart_banner is not None:
            self.restart_banner.set_revealed(self.backend.needs_restart)

    def restart_camera(self):
        self.flush()
        self.restart_banner.set_revealed(False)

        def work():
            ok = self.backend.restart()
            GLib.idle_add(self.window.toast, "The camera service was started again." if ok else
                          "The camera service could not be restarted:  systemctl --user restart wireplumber")

        if DRY:
            work()
        else:
            threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------------ changes from elsewhere
    def watch(self):
        """sl7-touchpad, an installer or an editor may write the same files: the page then shows what they hold."""
        for path in self.backend.paths():
            try:
                monitor = Gio.File.new_for_path(path).monitor_file(Gio.FileMonitorFlags.NONE, None)
            except GLib.Error:
                continue
            monitor.connect("changed", self.file_changed)
            self.monitors.append(monitor)

    def file_changed(self, _monitor, _file, _other, event):
        if event in (Gio.FileMonitorEvent.CHANGES_DONE_HINT, Gio.FileMonitorEvent.CREATED, Gio.FileMonitorEvent.RENAMED):
            self.reload_if_changed()

    def reload_if_changed(self):
        """Takes over what somebody else wrote into the backend's files, widgets included. Not while a change
        made here is waiting to be saved: that one is the newer, and loading would throw it away."""
        if self.save_timer or not self.backend.changed_elsewhere():
            return
        self.backend.load()
        self.refresh()


class StatusPage(Adw.PreferencesPage):
    def __init__(self, window, backends):
        super().__init__()
        self.window, self.backends = window, backends
        self.now = Adw.PreferencesGroup(title="Now")
        refresh = Gtk.Button(icon_name="view-refresh-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Look again")
        refresh.add_css_class("flat")
        refresh.connect("clicked", lambda *_: self.refresh())
        self.now.set_header_suffix(refresh)
        self.add(self.now)
        self.rows = []

        group = Adw.PreferencesGroup(title="Report", description="What install.sh status says about the whole installation: "
                                     "kernel modules, touchpad, camera, speakers, sleep. It takes a few seconds.")
        self.run_button = Gtk.Button(label="Run the report", valign=Gtk.Align.CENTER)
        self.run_button.connect("clicked", lambda *_: self.run_report())
        self.copy_button = Gtk.Button(icon_name="edit-copy-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Copy the report",
                                      sensitive=False)
        self.copy_button.add_css_class("flat")
        self.copy_button.connect("clicked", lambda *_: self.copy_report())
        box = Gtk.Box(spacing=6)
        box.append(self.copy_button)
        box.append(self.run_button)
        group.set_header_suffix(box)
        # the report is a table: its lines are not wrapped, the box scrolls sideways instead
        self.text = Gtk.TextView(editable=False, cursor_visible=False, monospace=True, top_margin=12, bottom_margin=12,
                                 left_margin=12, right_margin=12)
        self.report = Gtk.ScrolledWindow(child=self.text, vscrollbar_policy=Gtk.PolicyType.NEVER,
                                         hscrollbar_policy=Gtk.PolicyType.AUTOMATIC, propagate_natural_height=True)
        self.report.add_css_class("card")
        self.report.set_visible(False)
        group.add(self.report)
        self.add(group)
        self.refresh()

    def refresh(self):
        for row in self.rows:
            self.now.remove(row)
        self.rows = []
        # through the pages: a backend that is loaded behind its page's back leaves the widgets with the old
        # values, and one that is loaded while a change waits to be saved loses that change
        for page in self.window.pages.values():
            page.reload_if_changed()
        for title, text, good in status.facts(self.backends):
            row = Adw.ActionRow(title=title, subtitle=text, subtitle_selectable=True)
            icon = {True: "object-select-symbolic", False: "dialog-warning-symbolic", None: "list-remove-symbolic"}[good]
            row.add_prefix(Gtk.Image(icon_name=icon))
            self.now.add(row)
            self.rows.append(row)

    def run_report(self):
        self.run_button.set_sensitive(False)
        self.run_button.set_label("Running…")

        def work():
            text = status.report()
            GLib.idle_add(done, text)

        def done(text):
            self.text.get_buffer().set_text(text)
            self.report.set_visible(True)
            self.copy_button.set_sensitive(True)
            self.run_button.set_sensitive(True)
            self.run_button.set_label("Run the report")

        threading.Thread(target=work, daemon=True).start()

    def copy_report(self):
        buffer = self.text.get_buffer()
        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)
        Gdk.Display.get_default().get_clipboard().set(text)
        self.window.toast("Report copied")


class Window(Adw.ApplicationWindow):
    def __init__(self, app, first_page=None):
        super().__init__(application=app, title="Surface Laptop 7", default_width=820, default_height=860)
        self.set_size_request(360, 400)
        self.backends = {"touchpad": touchpad.Touchpad(), "speakers": speakers.Speakers(), "camera": camera.Camera()}

        self.stack = Adw.ViewStack()
        self.pages = {}
        for page in schema.PAGES:
            widget = SettingsPage(self, self.backends[page.name])
            self.pages[page.name] = widget
            self.stack.add_titled_with_icon(widget, page.name, page.title, page.icon)
        self.status = StatusPage(self, self.backends)
        self.stack.add_titled_with_icon(self.status, "status", "Status", "dialog-information-symbolic")
        self.stack.connect("notify::visible-child-name", self.page_changed)

        menu = Gio.Menu()
        menu.append("Reset This Page…", "win.reset-page")
        menu.append("About", "win.about")
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.ViewSwitcher(stack=self.stack, policy=Adw.ViewSwitcherPolicy.WIDE))
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="Main menu", primary=True))

        self.toasts = Adw.ToastOverlay(child=self.stack)
        view = Adw.ToolbarView(content=self.toasts)
        view.add_top_bar(header)
        bar = Adw.ViewSwitcherBar(stack=self.stack)
        view.add_bottom_bar(bar)
        self.set_content(view)

        # narrow: the page switcher moves from the header to the bottom
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 620sp"))
        narrow.add_setter(bar, "reveal", True)
        narrow.add_setter(header, "title-widget", Adw.WindowTitle(title="Surface Laptop 7"))
        self.add_breakpoint(narrow)

        for name, callback in (("reset-page", self.reset_page), ("about", self.about)):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.add_action(action)
        self.reset_action = self.lookup_action("reset-page")
        self.connect("close-request", self.closing)

        if first_page in self.pages or first_page == "status":
            self.stack.set_visible_child_name(first_page)
        self.page_changed()

    def page_changed(self, *_):
        name = self.stack.get_visible_child_name()
        page = self.pages.get(name)
        self.reset_action.set_enabled(page is not None and bool(page.widgets))
        if name == "status":
            self.status.refresh()

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=text, timeout=6))
        return GLib.SOURCE_REMOVE

    def reset_page(self, *_):
        name = self.stack.get_visible_child_name()
        page = self.pages.get(name)
        if page is None:
            return
        title = page.page.title
        dialog = Adw.AlertDialog(heading=f"Reset {title}?",
                                 body=f"Every setting on the {title} page goes back to the default of this project.")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("reset", "Reset")
        dialog.set_response_appearance("reset", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", lambda _d, response: page.reset_all() if response == "reset" else None)
        dialog.present(self)

    def about(self, *_):
        dialog = Adw.AboutDialog(application_name="Surface Laptop 7 Settings", application_icon=APP_ID, version=VERSION,
                                 website=WEBSITE, issue_url=WEBSITE + "/issues", license_type=Gtk.License.GPL_2_0,
                                 developer_name="SL_Intel_Linux",
                                 comments="Touchpad, speakers and camera of the Surface Laptop 7 with Intel processors "
                                          "under Linux: the settings of the fixes in SL_Intel_Linux.")
        dialog.present(self)

    def open_desktop_settings(self):
        try:
            Gio.Subprocess.new(["gnome-control-center", "mouse"], Gio.SubprocessFlags.NONE)
        except GLib.Error:
            self.toast("Open the desktop's settings and look for Mouse and Touchpad.")

    def closing(self, *_):
        for page in self.pages.values():
            page.flush()
        return False


class Application(Adw.Application):
    def __init__(self, first_page=None, on_ready=None):
        flags = Gio.ApplicationFlags.NON_UNIQUE if DRY else Gio.ApplicationFlags.DEFAULT_FLAGS
        super().__init__(application_id=APP_ID, flags=flags)
        self.first_page, self.on_ready = first_page, on_ready
        self.window = None
        self.set_accels_for_action("window.close", ["<Control>w", "<Control>q"])

    def do_activate(self):
        if self.window is None:
            self.window = Window(self, self.first_page)
            if self.on_ready:
                self.on_ready(self.window)
        self.window.present()


def main(argv):
    first_page = None
    if len(argv) >= 2 and argv[0] == "--page":
        first_page = argv[1].lower()
    return Application(first_page).run([])
