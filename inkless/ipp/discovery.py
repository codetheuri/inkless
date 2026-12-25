"""Announcing the shared printer on the network (DNS-SD, "Bonjour").

Avahi does the talking; most Linux desktops run it. We ask it over D-Bus, and
it withdraws the announcement by itself when our process ends.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

from ..core.transport import PrinterError

SERVICE_TYPE = "_ipp._tcp"
# iPhones only look for the first subtype; the second is for IPP Everywhere.
SUBTYPES = ("_universal._sub._ipp._tcp", "_print._sub._ipp._tcp")

_AVAHI = "org.freedesktop.Avahi"
_ANY_INTERFACE, _IPV4 = -1, 0
_SERVER_RUNNING = 2
_GROUP_ESTABLISHED, _GROUP_COLLISION, _GROUP_FAILURE = 2, 3, 4

RUNNING, STOPPED, MISSING = "running", "stopped", "missing"
TURN_ON_COMMAND = "sudo systemctl enable --now avahi-daemon"


def state() -> str:
    """Whether Avahi can announce anything."""
    from gi.repository import Gio, GLib

    try:
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        if bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                         "NameHasOwner", GLib.Variant("(s)", (_AVAHI,)), None,
                         Gio.DBusCallFlags.NONE, 3000, None).unpack()[0]:
            return RUNNING
    except GLib.Error:
        pass
    path = os.environ.get("PATH", "") + ":/usr/sbin:/sbin"
    return STOPPED if shutil.which("avahi-daemon", path=path) else MISSING


def turn_on() -> None:
    """Start Avahi, now and at every start. The system asks for permission."""
    try:
        result = subprocess.run(["systemctl", "enable", "--now", "avahi-daemon.service"],
                                capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired):
        raise PrinterError(f"That didn't work. Try it in a terminal: {TURN_ON_COMMAND}") from None
    if result.returncode != 0:
        raise PrinterError(f"Network discovery didn't start: {result.stderr.strip()}")


class Announcer:
    """Keeps the printer announced, also when Avahi starts later or restarts.
    Needs a running GLib main loop."""

    def __init__(self, name: str, port: int, txt: dict[str, str]) -> None:
        self.name, self._port = name, port
        self._txt = [f"{key}={value}".encode()[:255] for key, value in txt.items()]
        self._bus = None
        self._group: str | None = None
        self._subscriptions: list[int] = []

    def start(self) -> None:
        from gi.repository import Gio

        Gio.bus_watch_name(Gio.BusType.SYSTEM, _AVAHI, Gio.BusNameWatcherFlags.NONE,
                           self._appeared, self._vanished)

    def _log(self, message: str) -> None:
        print(message, file=sys.stderr, flush=True)

    def _call(self, path: str, interface: str, method: str, signature: str = "()", *args):
        from gi.repository import Gio, GLib

        return self._bus.call_sync(_AVAHI, path, f"{_AVAHI}.{interface}", method,
                                   GLib.Variant(signature, args), None,
                                   Gio.DBusCallFlags.NONE, 5000, None).unpack()

    def _listen(self, path: str, interface: str, callback) -> None:
        from gi.repository import Gio

        self._subscriptions.append(self._bus.signal_subscribe(
            _AVAHI, f"{_AVAHI}.{interface}", "StateChanged", path, None,
            Gio.DBusSignalFlags.NONE,
            lambda _bus, _sender, _path, _interface, _signal, values: callback(values.unpack()[0])))

    def _appeared(self, bus, _name, _owner) -> None:
        self._bus = bus
        self._listen("/", "Server", self._server_changed)
        self._publish()

    def _vanished(self, _bus, _name) -> None:
        for subscription in self._subscriptions:
            self._bus.signal_unsubscribe(subscription)
        self._subscriptions, self._group = [], None
        self._log("Avahi isn't running, so devices can't find the printer by themselves.")

    def _server_changed(self, state: int) -> None:
        if state == _SERVER_RUNNING:  # for example, with a new host name
            self._publish()

    def _group_changed(self, state: int) -> None:
        if state == _GROUP_ESTABLISHED:
            self._log(f"Announced as “{self.name}”.")
        elif state == _GROUP_COLLISION:
            self._rename()
            self._publish()
        elif state == _GROUP_FAILURE:
            self._log("Avahi couldn't announce the printer.")

    def _rename(self) -> None:
        self.name = self._call("/", "Server", "GetAlternativeServiceName", "(s)", self.name)[0]

    def _publish(self) -> None:
        from gi.repository import GLib

        try:
            if self._group is None:
                self._group = self._call("/", "Server", "EntryGroupNew")[0]
                self._listen(self._group, "EntryGroup", self._group_changed)
            for _ in range(10):
                self._call(self._group, "EntryGroup", "Reset")
                try:
                    self._add()
                    return
                except GLib.Error as exc:
                    if "CollisionError" not in str(exc):
                        raise
                    self._rename()
        except GLib.Error as exc:
            self._log(f"Couldn't announce the printer: {exc.message}")

    def _add(self) -> None:
        where = (_ANY_INTERFACE, _IPV4, 0, self.name, SERVICE_TYPE)
        self._call(self._group, "EntryGroup", "AddService", "(iiussssqaay)", *where, "", "",
                   self._port, self._txt)
        for subtype in SUBTYPES:
            self._call(self._group, "EntryGroup", "AddServiceSubtype", "(iiussss)", *where, "",
                       subtype)
        self._call(self._group, "EntryGroup", "Commit")
