from gi.repository import Adw, Gtk

from .backend import read_inputs

INTERVALS = [(1, "Every hour"), (6, "Every 6 hours"), (24, "Every day"), (168, "Every week")]
TRAY = [("always", "Always"), ("updates", "Only when updates are available")]


class PreferencesDialog(Adw.PreferencesDialog):
    def __init__(self, settings):
        super().__init__(title="Preferences", search_enabled=False)
        self.settings = settings
        page = Adw.PreferencesPage()
        self.add(page)

        checks = Adw.PreferencesGroup(title="Automatic Checks")
        checks.add(self._switch("auto_check", "Check for updates automatically"))
        checks.add(self._combo("interval_hours", "How often", INTERVALS))
        checks.add(self._switch("skip_metered", "Skip on metered connections",
                                "Like a phone hotspot or a limited data plan"))
        checks.add(self._switch("notify", "Notify when updates are available"))
        page.add(checks)

        background = Adw.PreferencesGroup(title="Background")
        background.add(self._switch("background", "Keep running in the background",
                                    "Check for updates and show the top bar icon after the window is closed"))
        background.add(self._combo("tray", "Top bar icon", TRAY))
        page.add(background)

        config = Adw.PreferencesGroup(
            title="Configuration",
            description="Defaults come from programs.update-manager in your NixOS configuration")
        config.add(self._entry("flake", "Flake directory"))
        config.add(self._entry("host", "Host (empty: this computer's name)"))
        config.add(self._switch("commit", "Commit flake.lock after installing",
                                "Only flake.lock is committed, with the updated sources in the message"))
        page.add(config)

        inputs = read_inputs(settings.flake)
        if inputs:
            sources = Adw.PreferencesGroup(
                title="Sources",
                description="Sources that are checked for updates. Turn one off to keep it where it is.")
            for name in inputs:
                row = Adw.SwitchRow(title=name, active=name not in settings.get("excluded_inputs"))
                row.connect("notify::active", self._on_source, name)
                sources.add(row)
            page.add(sources)

    def _switch(self, key, title, subtitle=""):
        row = Adw.SwitchRow(title=title, subtitle=subtitle, active=self.settings.get(key))
        row.connect("notify::active", lambda r, _p: self.settings.set(key, r.get_active()))
        return row

    def _combo(self, key, title, choices):
        values = [v for v, _ in choices]
        row = Adw.ComboRow(title=title, model=Gtk.StringList.new([label for _, label in choices]))
        current = self.settings.get(key)
        row.set_selected(values.index(current) if current in values else 0)
        row.connect("notify::selected", lambda r, _p: self.settings.set(key, values[r.get_selected()]))
        return row

    def _entry(self, key, title):
        row = Adw.EntryRow(title=title, text=self.settings.get(key), show_apply_button=True)
        row.connect("apply", lambda r: self.settings.set(key, r.get_text().strip()))
        return row

    def _on_source(self, row, _pspec, name):
        excluded = [n for n in self.settings.get("excluded_inputs") if n != name]
        if not row.get_active():
            excluded.append(name)
        self.settings.set("excluded_inputs", sorted(excluded))
