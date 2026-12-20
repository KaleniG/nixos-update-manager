"""A top bar icon: StatusNotifierItem + com.canonical.dbusmenu over plain D-Bus.

GTK 4 has no tray API, so this talks the protocol GNOME's AppIndicator
extension (and KDE) understand directly.
"""

import os

from gi.repository import Gio, GLib

SNI_XML = """
<node>
  <interface name="org.kde.StatusNotifierItem">
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="IconThemePath" type="s" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="Menu" type="o" access="read"/>
    <method name="Activate"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
    <method name="SecondaryActivate"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
    <method name="ContextMenu"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
    <method name="Scroll"><arg name="delta" type="i" direction="in"/><arg name="orientation" type="s" direction="in"/></method>
    <signal name="NewIcon"/>
    <signal name="NewTitle"/>
    <signal name="NewToolTip"/>
    <signal name="NewStatus"><arg name="status" type="s"/></signal>
  </interface>
</node>
"""

MENU_XML = """
<node>
  <interface name="com.canonical.dbusmenu">
    <property name="Version" type="u" access="read"/>
    <property name="TextDirection" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconThemePath" type="as" access="read"/>
    <method name="GetLayout">
      <arg type="i" name="parentId" direction="in"/>
      <arg type="i" name="recursionDepth" direction="in"/>
      <arg type="as" name="propertyNames" direction="in"/>
      <arg type="u" name="revision" direction="out"/>
      <arg type="(ia{sv}av)" name="layout" direction="out"/>
    </method>
    <method name="GetGroupProperties">
      <arg type="ai" name="ids" direction="in"/>
      <arg type="as" name="propertyNames" direction="in"/>
      <arg type="a(ia{sv})" name="properties" direction="out"/>
    </method>
    <method name="GetProperty">
      <arg type="i" name="id" direction="in"/>
      <arg type="s" name="name" direction="in"/>
      <arg type="v" name="value" direction="out"/>
    </method>
    <method name="Event">
      <arg type="i" name="id" direction="in"/>
      <arg type="s" name="eventId" direction="in"/>
      <arg type="v" name="data" direction="in"/>
      <arg type="u" name="timestamp" direction="in"/>
    </method>
    <method name="EventGroup">
      <arg type="a(isvu)" name="events" direction="in"/>
      <arg type="ai" name="idErrors" direction="out"/>
    </method>
    <method name="AboutToShow">
      <arg type="i" name="id" direction="in"/>
      <arg type="b" name="needUpdate" direction="out"/>
    </method>
    <method name="AboutToShowGroup">
      <arg type="ai" name="ids" direction="in"/>
      <arg type="ai" name="updatesNeeded" direction="out"/>
      <arg type="ai" name="idErrors" direction="out"/>
    </method>
    <signal name="ItemsPropertiesUpdated">
      <arg type="a(ia{sv})" name="updatedProps"/>
      <arg type="a(ias)" name="removedProps"/>
    </signal>
    <signal name="LayoutUpdated"><arg type="u" name="revision"/><arg type="i" name="parent"/></signal>
    <signal name="ItemActivationRequested"><arg type="i" name="id"/><arg type="u" name="timestamp"/></signal>
  </interface>
</node>
"""

SNI_PATH = "/StatusNotifierItem"
MENU_PATH = "/MenuBar"
WATCHER = "org.kde.StatusNotifierWatcher"


def _once(callback):
    callback()
    return False


class Tray:
    """items: list of (label, enabled, callback) tuples, or None for a separator."""

    def __init__(self, app_id, title, on_activate):
        self._app_id = app_id
        self._title = title
        self._on_activate = on_activate
        self._icon = app_id + "-symbolic"
        self._status = "Active"
        self._tooltip = ""
        self._items = []
        self._revision = 1

        self._bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self._name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
        sni = Gio.DBusNodeInfo.new_for_xml(SNI_XML).interfaces[0]
        menu = Gio.DBusNodeInfo.new_for_xml(MENU_XML).interfaces[0]
        self._registrations = [
            self._bus.register_object(SNI_PATH, sni, self._sni_call, self._sni_get, None),
            self._bus.register_object(MENU_PATH, menu, self._menu_call, self._menu_get, None),
        ]
        self._owner = Gio.bus_own_name_on_connection(self._bus, self._name, Gio.BusNameOwnerFlags.NONE, None, None)
        # (re)register whenever the watcher appears, e.g. after GNOME Shell restarts
        self._watch = Gio.bus_watch_name_on_connection(
            self._bus, WATCHER, Gio.BusNameWatcherFlags.NONE, self._register, None)

    def destroy(self):
        Gio.bus_unwatch_name(self._watch)
        Gio.bus_unown_name(self._owner)
        for reg in self._registrations:
            self._bus.unregister_object(reg)

    # ---- public

    def set_state(self, icon, status, tooltip):
        if icon != self._icon:
            self._icon = icon
            self._emit(SNI_PATH, "org.kde.StatusNotifierItem", "NewIcon", None)
        if tooltip != self._tooltip:
            self._tooltip = tooltip
            self._emit(SNI_PATH, "org.kde.StatusNotifierItem", "NewToolTip", None)
        if status != self._status:
            self._status = status
            self._emit(SNI_PATH, "org.kde.StatusNotifierItem", "NewStatus", GLib.Variant("(s)", (status,)))

    def set_menu(self, items):
        if [(i[0], i[1]) if i else None for i in items] == [(i[0], i[1]) if i else None for i in self._items]:
            self._items = items  # same look, maybe new callbacks
            return
        self._items = items
        self._revision += 1
        self._emit(MENU_PATH, "com.canonical.dbusmenu", "LayoutUpdated",
                   GLib.Variant("(ui)", (self._revision, 0)))

    # ---- D-Bus plumbing

    def _register(self, conn, _name, _owner):
        conn.call(WATCHER, "/StatusNotifierWatcher", WATCHER, "RegisterStatusNotifierItem",
                  GLib.Variant("(s)", (self._name,)), None, Gio.DBusCallFlags.NONE, -1, None, None)

    def _emit(self, path, iface, signal, params):
        try:
            self._bus.emit_signal(None, path, iface, signal, params)
        except GLib.Error:
            pass

    def _sni_get(self, _conn, _sender, _path, _iface, prop):
        values = {
            "Category": GLib.Variant("s", "SystemServices"),
            "Id": GLib.Variant("s", self._app_id),
            "Title": GLib.Variant("s", self._title),
            "Status": GLib.Variant("s", self._status),
            "IconName": GLib.Variant("s", self._icon),
            "IconThemePath": GLib.Variant("s", ""),
            "ToolTip": GLib.Variant("(sa(iiay)ss)", (self._icon, [], self._title, self._tooltip)),
            "ItemIsMenu": GLib.Variant("b", False),
            "Menu": GLib.Variant("o", MENU_PATH),
        }
        return values.get(prop)

    def _sni_call(self, _conn, _sender, _path, _iface, method, _params, invocation):
        if method in ("Activate", "SecondaryActivate"):
            GLib.idle_add(_once, self._on_activate)
        invocation.return_value(None)

    def _menu_get(self, _conn, _sender, _path, _iface, prop):
        return {
            "Version": GLib.Variant("u", 3),
            "TextDirection": GLib.Variant("s", "ltr"),
            "Status": GLib.Variant("s", "normal"),
            "IconThemePath": GLib.Variant("as", []),
        }.get(prop)

    def _props(self, index):
        if index == 0:
            return {"children-display": GLib.Variant("s", "submenu")}
        item = self._items[index - 1]
        if item is None:
            return {"type": GLib.Variant("s", "separator")}
        return {"label": GLib.Variant("s", item[0]), "enabled": GLib.Variant("b", item[1])}

    def _menu_call(self, _conn, _sender, _path, _iface, method, params, invocation):
        ids = list(range(1, len(self._items) + 1))
        if method == "GetLayout":
            children = [GLib.Variant("(ia{sv}av)", (i, self._props(i), [])) for i in ids]
            invocation.return_value(GLib.Variant("(u(ia{sv}av))", (self._revision, (0, self._props(0), children))))
        elif method == "GetGroupProperties":
            wanted = [i for i in params.unpack()[0] if i in ids or i == 0] or ids
            invocation.return_value(GLib.Variant("(a(ia{sv}))", ([(i, self._props(i)) for i in wanted],)))
        elif method == "GetProperty":
            item_id, name = params.unpack()
            value = self._props(item_id).get(name) if item_id == 0 or item_id in ids else None
            invocation.return_value(GLib.Variant("(v)", (value or GLib.Variant("s", ""),)))
        elif method == "Event":
            item_id, event = params.unpack()[:2]
            self._clicked(item_id, event)
            invocation.return_value(None)
        elif method == "EventGroup":
            for item_id, event, _data, _ts in params.unpack()[0]:
                self._clicked(item_id, event)
            invocation.return_value(GLib.Variant("(ai)", ([],)))
        elif method == "AboutToShow":
            invocation.return_value(GLib.Variant("(b)", (False,)))
        elif method == "AboutToShowGroup":
            invocation.return_value(GLib.Variant("(aiai)", ([], [])))
        else:
            invocation.return_value(None)

    def _clicked(self, item_id, event):
        if event != "clicked" or not 1 <= item_id <= len(self._items):
            return
        item = self._items[item_id - 1]
        if item and item[1]:
            GLib.idle_add(_once, item[2])
