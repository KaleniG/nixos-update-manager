import json
import os

from gi.repository import GLib, GObject

FILE = os.path.join(GLib.get_user_config_dir(), "update-manager", "settings.json")
# written by the NixOS module (programs.update-manager.{flake,host})
SYSTEM_FILE = "/etc/update-manager/config.json"

DEFAULTS = {
    "flake": "/etc/nixos",
    "host": "",
    "auto_check": True,
    "interval_hours": 6,
    "skip_metered": True,
    "notify": True,
    "background": True,
    "tray": "always",  # "always" | "updates"
    "commit": True,
    "excluded_inputs": [],
}


def _load(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


class Settings(GObject.Object):
    __gsignals__ = {"changed": (GObject.SignalFlags.RUN_FIRST, None, (str,))}

    def __init__(self):
        super().__init__()
        self._defaults = dict(DEFAULTS)
        self._defaults.update({k: v for k, v in _load(SYSTEM_FILE).items() if k in DEFAULTS})
        self._values = {k: v for k, v in _load(FILE).items() if k in DEFAULTS}

    def get(self, key):
        return self._values.get(key, self._defaults[key])

    def set(self, key, value):
        if self.get(key) == value:
            return
        self._values[key] = value
        os.makedirs(os.path.dirname(FILE), exist_ok=True)
        tmp = FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._values, f, indent=2)
        os.replace(tmp, FILE)
        self.emit("changed", key)

    @property
    def flake(self):
        return os.path.abspath(os.path.expanduser(self.get("flake")))
