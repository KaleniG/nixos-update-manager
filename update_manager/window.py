import datetime

from gi.repository import Adw, Gio, GLib, Gtk, Pango

from . import APP_ID
from .backend import format_time, generations, restart_pending


def _date(epoch):
    if not epoch:
        return "?"
    dt = datetime.datetime.fromtimestamp(epoch)
    return f"{dt:%b} {dt.day}" + ("" if dt.year == datetime.date.today().year else f", {dt.year}")


def _clear(box):
    while child := box.get_first_child():
        box.remove(child)


def _tag(text, style="accent"):
    return Gtk.Label(label=text, valign=Gtk.Align.CENTER, css_classes=["caption-heading", style, "tag"])


def _package_rows(entries, show):
    rows = []
    for e in entries:
        row = Adw.ActionRow(title=GLib.markup_escape_text(e["name"]), subtitle=show(e),
                            subtitle_selectable=True)
        if e["size"]:
            row.add_suffix(Gtk.Label(label=e["size"], css_classes=["dim-label", "caption", "numeric"]))
        rows.append(row)
    return rows


class UpdatesPage(Gtk.Stack):
    def __init__(self, window):
        super().__init__(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.window = window
        self.updater = window.updater
        self._shown = None

        # status: up to date / error / restart needed
        self.status = Adw.StatusPage()
        self.status_buttons = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
        self.status.set_child(self.status_buttons)
        self.add_named(self.status, "status")

        # busy
        self.busy = Adw.StatusPage()
        self.busy.set_paintable(Adw.SpinnerPaintable(widget=self.busy))
        self.cancel = Gtk.Button(label="Cancel", halign=Gtk.Align.CENTER, css_classes=["pill"],
                                 action_name="app.cancel")
        self.busy.set_child(self.cancel)
        self.add_named(self.busy, "busy")

        # available
        view = Adw.ToolbarView()
        self.banner = Adw.Banner(title="A restart is needed to finish this update (new kernel)")
        view.add_top_bar(self.banner)
        self.list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24,
                            margin_top=24, margin_bottom=24, margin_start=12, margin_end=12)
        view.set_content(Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            child=Adw.Clamp(maximum_size=720, child=self.list)))
        bar = Gtk.Box(spacing=12, margin_top=12, margin_bottom=12, margin_start=18, margin_end=18)
        self.summary = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END,
                                 css_classes=["dim-label"])
        bar.append(self.summary)
        bar.append(Gtk.Button(label="Install Updates", action_name="app.install",
                              css_classes=["suggested-action", "pill"]))
        view.add_bottom_bar(bar)
        self.add_named(view, "available")

        self.refresh()

    def progress(self):
        self.busy.set_title(self.updater.phase)
        self.busy.set_description(GLib.markup_escape_text(self.updater.detail))

    def refresh(self):
        u = self.updater
        if u.busy:
            self.progress()
            self.cancel.set_visible(u.job == "check")
            self.set_visible_child_name("busy")
        elif u.error:
            self._status("dialog-warning-symbolic", u.error.title, str(u.error).split("\n\n")[0],
                         [("Try Again", "app.check", True), ("Details", "win.details", False)])
        elif u.update:
            self._show_update(u.update)
            self.set_visible_child_name("available")
        elif u.stale:
            self._status(APP_ID + "-symbolic", "Your Configuration Changed",
                         "The update that was ready no longer matches it. Check again to include your changes.",
                         [("Check for Updates", "app.check", True)])
        elif restart_pending():
            self._status("system-reboot-symbolic", "Restart to Finish Updating",
                         "The new kernel is used after a restart.",
                         [("Restart…", "app.restart", True)])
        else:
            checked = u.last_checked
            self._status(APP_ID + "-symbolic", "Your System Is Up to Date" if checked else "Check for Updates",
                         f"Last checked {format_time(checked)}" if checked else
                         "See what's new for your system, then install it in one go.",
                         [("Check for Updates", "app.check", True)])

    def _status(self, icon, title, description, buttons):
        self.status.set_icon_name(icon)
        self.status.set_title(title)
        self.status.set_description(GLib.markup_escape_text(description))
        _clear(self.status_buttons)
        for label, action, main in buttons:
            self.status_buttons.append(Gtk.Button(
                label=label, action_name=action, css_classes=["pill"] + (["suggested-action"] if main else [])))
        self.set_visible_child_name("status")

    def _show_update(self, update):
        if self._shown is update:
            return
        self._shown = update
        _clear(self.list)
        pk = update["packages"]
        self.banner.set_revealed(update["reboot"])

        sources = Adw.PreferencesGroup(title="Sources",
                                       description="Where your packages come from, and how far each moves forward")
        for c in update["inputs"]:
            subtitle = f"{_date(c['old_date'])} → {_date(c['new_date'])}"
            if c["ref"]:
                subtitle = f"{c['ref']} · {subtitle}"
            row = Adw.ActionRow(title=c["name"], subtitle=subtitle)
            if c["url"]:
                button = Gtk.Button(icon_name="adw-external-link-symbolic", valign=Gtk.Align.CENTER,
                                    tooltip_text="See What Changed", css_classes=["flat"])
                button.connect("clicked", lambda _b, url=c["url"]: Gtk.UriLauncher(uri=url).launch(
                    self.get_root(), None, None))
                row.add_suffix(button)
            sources.add(row)
        self.list.append(sources)

        if pk["updated"]:
            group = Adw.PreferencesGroup(title=f"Updates ({len(pk['updated'])})")
            for row in _package_rows(pk["updated"], lambda e: GLib.markup_escape_text(f"{e['old']} → {e['new']}")):
                group.add(row)
            self.list.append(group)

        other = Adw.PreferencesGroup(title="Other Changes")
        for key, title, show in (("added", "New", "new"), ("removed", "Removed", "old")):
            if pk[key]:
                expander = Adw.ExpanderRow(title=f"{title} ({len(pk[key])})")
                for row in _package_rows(pk[key], lambda e, s=show: GLib.markup_escape_text(e[s] or "—")):
                    expander.add_row(row)
                other.add(expander)
        if pk["rebuilt"]:
            other.set_description(f"{pk['rebuilt']} more packages are rebuilt without a version change")
        if pk["added"] or pk["removed"] or pk["rebuilt"]:
            self.list.append(other)

        if update["same_system"]:
            self.list.append(Gtk.Label(
                label="No installed package changes. Installing only saves the newer flake.lock.",
                wrap=True, css_classes=["dim-label"]))

        n = len(pk["updated"])
        parts = [f"{n} update{'s' if n != 1 else ''}" if n else "Source updates"]
        if update["reboot"]:
            parts.append("restart needed")
        parts.append(f"checked {format_time(self.updater.last_checked)}")
        self.summary.set_label(" · ".join(parts))


class HistoryPage(Gtk.ScrolledWindow):
    def __init__(self, window):
        super().__init__(hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.window = window
        self.group = Adw.PreferencesGroup(
            title="System Versions",
            description="Every install adds a version. You can go back to an earlier one, "
                        "and each one is also in the boot menu.")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_top=24, margin_bottom=24,
                      margin_start=12, margin_end=12)
        box.append(self.group)
        self.set_child(Adw.Clamp(maximum_size=720, child=box))
        self._rows = []

    def refresh(self):
        for row in self._rows:
            self.group.remove(row)
        self._rows = []
        busy = self.window.updater.busy
        for g in generations():
            details = [format_time(g["date"]).capitalize()]
            if g["version"]:
                details.append(f"NixOS {g['version']}")
            if g["kernel"]:
                details.append(f"Linux {g['kernel']}")
            row = Adw.ActionRow(title=f"Version {g['number']}", subtitle=" · ".join(details))
            if g["running"]:
                row.add_suffix(_tag("Running"))
            elif g["default"]:
                row.add_suffix(_tag("Next Boot"))
            if not g["running"]:
                button = Gtk.Button(label="Restore…", valign=Gtk.Align.CENTER, sensitive=not busy)
                button.connect("clicked", lambda _b, g=g: self._confirm(g))
                row.add_suffix(button)
            self.group.add(row)
            self._rows.append(row)
        if not self._rows:
            row = Adw.ActionRow(title="No system versions found")
            self.group.add(row)
            self._rows.append(row)

    def _confirm(self, g):
        dialog = Adw.AlertDialog(
            heading=f"Restore Version {g['number']}?",
            body=f"Your system goes back to how it was {format_time(g['date'])}. Your files and your "
                 "configuration are not changed, so the next update brings the system forward again.")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("restore", "Restore")
        dialog.set_response_appearance("restore", Adw.ResponseAppearance.SUGGESTED)
        dialog.connect("response", lambda _d, r: r == "restore" and self.window.rollback(g["number"]))
        dialog.present(self.window)


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Update Manager", default_width=640, default_height=720)
        self.updater = app.updater
        self.toasts = Adw.ToastOverlay()

        self.stack = Adw.ViewStack()
        self.updates = UpdatesPage(self)
        self.history = HistoryPage(self)
        self.stack.add_titled_with_icon(self.updates, "updates", "Updates", APP_ID + "-symbolic")
        self.stack.add_titled_with_icon(self.history, "history", "History", "document-open-recent-symbolic")
        self.stack.connect("notify::visible-child-name", lambda *_: self._on_page())

        header = Adw.HeaderBar(title_widget=Adw.ViewSwitcher(stack=self.stack, policy=Adw.ViewSwitcherPolicy.WIDE))
        header.pack_start(Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Check for Updates",
                                     action_name="app.check"))
        menu = Gio.Menu()
        menu.append("_Preferences", "app.preferences")
        menu.append("_About Update Manager", "app.about")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, primary=True,
                                       tooltip_text="Main Menu"))

        view = Adw.ToolbarView(content=self.stack)
        view.add_top_bar(header)
        self.toasts.set_child(view)
        self.set_content(self.toasts)

        details = Gio.SimpleAction.new("details", None)
        details.connect("activate", lambda *_: self._details())
        self.add_action(details)

        self._handlers = [
            self.updater.connect("changed", lambda *_: self._on_changed()),
            self.updater.connect("progress", lambda *_: self.updates.progress()),
        ]
        self.connect("destroy", lambda *_: [self.updater.disconnect(h) for h in self._handlers])

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text), timeout=4))

    def rollback(self, number):
        if self.updater.rollback(number):
            self.stack.set_visible_child_name("updates")

    def _on_changed(self):
        self.updates.refresh()
        if self.stack.get_visible_child_name() == "history":
            self.history.refresh()

    def _on_page(self):
        if self.stack.get_visible_child_name() == "history":
            self.history.refresh()

    def _details(self):
        error = self.updater.error
        text = (str(error) + "\n\n" if error else "") + "\n".join(self.updater.log[-400:])
        view = Gtk.TextView(editable=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                            top_margin=12, bottom_margin=12, left_margin=12, right_margin=12)
        view.get_buffer().set_text(text)
        toolbar = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=view, vexpand=True))
        toolbar.add_top_bar(Adw.HeaderBar())
        dialog = Adw.Dialog(title="Details", content_width=720, content_height=520, child=toolbar)
        dialog.present(self)
