import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from . import APP_ID, __version__  # noqa: E402
from .backend import Updater  # noqa: E402
from .preferences import PreferencesDialog  # noqa: E402
from .settings import Settings  # noqa: E402
from .tray import Tray  # noqa: E402
from .window import Window  # noqa: E402

TICK = 10 * 60          # how often to see whether a check is due
FIRST_TICK = 2 * 60     # after login, give the network a moment


class Application(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.add_main_option("background", ord("b"), GLib.OptionFlags.NONE, GLib.OptionArg.NONE,
                             "Start in the background, without a window", None)
        self._held = False
        self.tray = None
        self._notified = None

    def do_startup(self):
        Adw.Application.do_startup(self)
        GLib.set_application_name("Update Manager")
        self.settings = Settings()
        self.updater = Updater(self.settings)

        for name, callback, accels in (
            ("check", lambda *_: self.updater.check(), ["<Control>r", "F5"]),
            ("install", lambda *_: self.updater.install(), []),
            ("cancel", lambda *_: self.updater.cancel(), []),
            ("show", lambda *_: self.activate(), []),
            ("restart", self._restart, []),
            ("preferences", self._preferences, ["<Control>comma"]),
            ("about", self._about, []),
            ("quit", self._quit, ["<Control>q"]),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.add_action(action)
            if accels:
                self.set_accels_for_action(f"app.{name}", accels)
        self.set_accels_for_action("window.close", ["<Control>w"])

        self.updater.connect("changed", lambda *_: self._sync())
        self.updater.connect("progress", lambda *_: self._sync_tray())
        self.updater.connect("finished", self._on_finished)
        self.settings.connect("changed", self._on_setting)
        self._apply_background()
        self._sync()

        GLib.timeout_add_seconds(FIRST_TICK, lambda: self._tick() and False)
        GLib.timeout_add_seconds(TICK, self._tick)

    def do_command_line(self, command_line):
        if not command_line.get_options_dict().contains("background"):
            self.activate()
        return 0

    def do_activate(self):
        self.updater.verify()
        windows = self.get_windows()
        window = windows[0] if windows else Window(self)
        window.present()

    # ---- background mode and the top bar icon

    def _apply_background(self):
        wanted = self.settings.get("background")
        if wanted and not self._held:
            self.hold()
        elif not wanted and self._held:
            self.release()
        self._held = wanted
        if wanted and not self.tray:
            try:
                self.tray = Tray(APP_ID, "Update Manager", self.activate)
            except GLib.Error:
                self.tray = None
        elif not wanted and self.tray:
            self.tray.destroy()
            self.tray = None
        self._sync_tray()

    def _sync(self):
        self._sync_tray()
        actions = {"check": not self.updater.busy, "install": bool(self.updater.update) and not self.updater.busy,
                   "cancel": self.updater.job == "check"}
        for name, enabled in actions.items():
            self.lookup_action(name).set_enabled(enabled)
        if not self.updater.update:
            # GNOME restores old notifications at login without a banner, leaving
            # just a badge on the dock icon until the app withdraws them
            self.withdraw_notification("updates")

    def _sync_tray(self):
        if not self.tray:
            return
        u = self.updater
        if u.busy:
            icon, tooltip = APP_ID + "-symbolic", u.phase
        elif u.update:
            n = len(u.update["packages"]["updated"])
            icon = APP_ID + "-available-symbolic"
            tooltip = f"{n} update{'s' if n != 1 else ''} available" if n else "Source updates available"
        elif u.error:
            icon, tooltip = APP_ID + "-symbolic", u.error.title
        elif u.stale:
            icon, tooltip = APP_ID + "-symbolic", "Your configuration changed since the last check"
        else:
            icon, tooltip = APP_ID + "-symbolic", "Your system is up to date"
        hidden = self.settings.get("tray") == "updates" and not u.update and not u.busy
        self.tray.set_state(icon, "Passive" if hidden else "Active", tooltip)
        self.tray.set_menu([
            ("Check for Updates", not u.busy, self.updater.check),
            ("Install Updates", bool(u.update) and not u.busy, self.updater.install),
            None,
            ("Open Update Manager", True, self.activate),
            ("Quit", True, self._quit),
        ])

    # ---- automatic checks

    def _tick(self):
        s = self.settings
        self.updater.verify()
        if not s.get("auto_check") or self.updater.busy or not self.updater.check_due():
            return True
        monitor = Gio.NetworkMonitor.get_default()
        if not monitor.get_network_available():
            return True
        if s.get("skip_metered") and monitor.get_network_metered():
            return True
        self.updater.check()
        return True

    def _on_finished(self, _updater, job, ok, message):
        window = self.get_active_window()
        if job == "check":
            update = self.updater.update
            if update and self.settings.get("notify") and update["lock"] != self._notified and not window:
                self._notified = update["lock"]
                n = len(update["packages"]["updated"])
                note = Gio.Notification.new("Updates Available")
                note.set_body(f"{n} package update{'s' if n != 1 else ''} ready to install"
                              if n else "Newer sources are ready to install")
                note.set_icon(Gio.ThemedIcon.new(APP_ID))
                note.set_default_action("app.show")
                note.add_button("Install", "app.install")
                self.send_notification("updates", note)
            elif ok and window:
                window.toast(message)
        elif ok:
            self.withdraw_notification("updates")
            if window:
                window.toast(message)
            if job == "install" and self.updater.state.get("installed") and not window:
                note = Gio.Notification.new("Updates Installed")
                note.set_body(message)
                note.set_icon(Gio.ThemedIcon.new(APP_ID))
                self.send_notification("installed", note)
        elif not message and window:
            window.toast("Cancelled")

    def _on_setting(self, _settings, key):
        if key == "background":
            self._apply_background()
        elif key == "tray":
            self._sync_tray()

    # ---- actions

    def _restart(self, *_):
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        bus.call("org.gnome.SessionManager", "/org/gnome/SessionManager", "org.gnome.SessionManager",
                 "Reboot", None, None, Gio.DBusCallFlags.NONE, -1, None, None)

    def _preferences(self, *_):
        PreferencesDialog(self.settings).present(self.get_active_window())

    def _about(self, *_):
        Adw.AboutDialog(
            application_name="Update Manager",
            application_icon=APP_ID,
            version=__version__,
            developer_name="KaleniG",
            developers=["KaleniG"],
            website="https://github.com/KaleniG/nixos-update-manager",
            comments="Check for, preview and install updates to your NixOS system.",
            license_type=Gtk.License.MIT_X11,
        ).present(self.get_active_window())

    def _quit(self, *_):
        if self.updater.job in ("install", "rollback"):
            window = self.get_active_window()
            if window:
                window.toast("Wait for the installation to finish")
            return
        self.updater.cancel()
        self.quit()


def main():
    return Application().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
