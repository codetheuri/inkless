"""A pretend BlueZ with one Low Energy printer, for test_ble.py and test_cat.py.

    fake_bluez.py BUS_ADDRESS LOG JSON_SETTINGS

Writes what the printer is told to LOG, one JSON line per event.
"""

import json
import os
import socket
import sys

from gi.repository import Gio, GLib

import fake_cat

BUS, LOG, SETTINGS = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
ADAPTER = "/org/bluez/hci0"
DEVICE = ADAPTER + "/dev_00_11_22_33_44_66"
SERVICE = DEVICE + "/service0010"
XML = """<node>
<interface name="org.freedesktop.DBus.ObjectManager">
  <method name="GetManagedObjects"><arg type="a{oa{sa{sv}}}" direction="out"/></method>
</interface>
<interface name="org.freedesktop.DBus.Properties">
  <method name="Set"><arg type="s" direction="in"/><arg type="s" direction="in"/>
    <arg type="v" direction="in"/></method>
</interface>
<interface name="org.bluez.Adapter1">
  <method name="SetDiscoveryFilter"><arg type="a{sv}" direction="in"/></method>
  <method name="StartDiscovery"/><method name="StopDiscovery"/>
</interface>
<interface name="org.bluez.Device1"><method name="Connect"/><method name="Disconnect"/></interface>
<interface name="org.bluez.GattCharacteristic1">
  <method name="WriteValue"><arg type="ay" direction="in"/><arg type="a{sv}" direction="in"/></method>
  <method name="AcquireNotify"><arg type="a{sv}" direction="in"/>
    <arg type="h" direction="out"/><arg type="q" direction="out"/></method>
</interface></node>"""

state = {"known": SETTINGS.get("known", True), "connected": SETTINGS.get("connected", False),
         "resolved": SETTINGS.get("connected", False), "answers": None}


def log(event, **more):
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"event": event, **more}) + "\n")


def variant(value):
    if isinstance(value, bool):
        return GLib.Variant("b", value)
    if isinstance(value, int):
        return GLib.Variant("u", value)
    return GLib.Variant("as" if isinstance(value, list) else "s", value)


def say(data):
    if not data:  # it was switched off
        state["answers"].close()
        state["answers"] = None
    elif state["answers"]:
        state["answers"].send(data)


cat = (getattr(fake_cat, SETTINGS["cat"])(say, log, lambda ms, do: GLib.timeout_add(ms, do),
                                          **SETTINGS.get("cat_settings", {}))
       if SETTINGS.get("cat") else None)


def objects():
    found = {ADAPTER: {"org.bluez.Adapter1": {"Powered": variant(True)}}}
    if state["known"]:
        props = {"Address": "00:11:22:33:44:66", "Alias": SETTINGS.get("name", "MPT-II"), "Connected": state["connected"],
                 "ServicesResolved": state["resolved"], "UUIDs": SETTINGS["advertised"]}
        found[DEVICE] = {"org.bluez.Device1": {k: variant(v) for k, v in props.items()}}
    if state["resolved"]:
        found[SERVICE] = {"org.bluez.GattService1": {"UUID": variant(SETTINGS["service"])}}
        for i, (uuid, flags) in enumerate(SETTINGS["characteristics"].items()):
            props = {"UUID": variant(uuid), "Service": GLib.Variant("o", SERVICE),
                     "Flags": variant(flags)}
            if SETTINGS["mtu"]:
                props["MTU"] = GLib.Variant("q", SETTINGS["mtu"])
            found[f"{SERVICE}/char{i}"] = {"org.bluez.GattCharacteristic1": props}
    return found


def later(change, milliseconds=150):
    GLib.timeout_add(milliseconds, lambda: (state.update(change), False)[1])


def called(_bus, _sender, path, _interface, method, args, invocation):
    values = args.unpack()
    if method == "GetManagedObjects":
        invocation.return_value(GLib.Variant("(a{oa{sa{sv}}})", (objects(),)))
        return
    if method in SETTINGS.get("errors", {}):
        log(method + " refused")
        invocation.return_dbus_error(SETTINGS["errors"][method], "no")
        return
    if method == "StartDiscovery" and not SETTINGS.get("absent"):
        later({"known": True})
    elif method == "Connect":
        state["connected"] = True
        later({"resolved": True})
    elif method == "Disconnect":
        state.update(connected=False, resolved=False)
    elif method == "AcquireNotify":
        state["answers"], theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        handles = Gio.UnixFDList.new_from_array([theirs.detach()])
        log(method)
        invocation.return_value_with_unix_fd_list(GLib.Variant("(hq)", (0, 100)), handles)
        return
    elif method == "WriteValue":
        data = bytes(values[0])
        log(method, data=data.hex(), type=values[1].get("type"), path=path)
        if data[:2] == b"\x10\x04" and state["answers"]:
            state["answers"].send(bytes([0x72 if data[2] == 4 and SETTINGS.get("paper_out")
                                         else 0x12]))
        if cat:
            number = int(path.rpartition("char")[2])
            cat.hears(list(SETTINGS["characteristics"])[number][4:8], data)
        invocation.return_value(None)
        return
    log(method)
    invocation.return_value(None)


bus = Gio.DBusConnection.new_for_address_sync(
    BUS, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
    | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
node = Gio.DBusNodeInfo.new_for_xml(XML)


def export(path, *names):
    for name in names:
        bus.register_object(path, node.lookup_interface(name), called, None, None)


export("/", "org.freedesktop.DBus.ObjectManager")
export(ADAPTER, "org.bluez.Adapter1")
export(DEVICE, "org.bluez.Device1", "org.freedesktop.DBus.Properties")
for number in range(len(SETTINGS["characteristics"])):
    export(f"{SERVICE}/char{number}", "org.bluez.GattCharacteristic1")
Gio.bus_own_name_on_connection(
    bus, "org.bluez", Gio.BusNameOwnerFlags.NONE,
    lambda *_: os.write(1, b"ready\n"), None)
GLib.MainLoop().run()
