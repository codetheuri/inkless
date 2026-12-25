import json
import select
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from inkless.core import ble, transport
from inkless.core import config as cfg
from inkless.core.escpos import encode_job
from inkless.core.transport import (
    PrinterBusy, PrinterError, PrinterInfo, merge_bluetooth, parse_printer_spec,
)
from inkless.driver import uri
from inkless.ipp.printer import path_for, printer_id

ADDRESS = "00:11:22:33:44:66"
BLE = PrinterInfo("ble", ADDRESS, "MPT-II", f"Bluetooth LE · {ADDRESS}")
CLASSIC = PrinterInfo("bluetooth", ADDRESS, "MPT-II", f"Bluetooth · {ADDRESS}")
SPP = "00001101-0000-1000-8000-00805f9b34fb"
SERVICE, WRITER, ANSWERS = ble.PORTS[0]


# ------------------------------------------------------ telling them apart


def seen(**props):
    return transport._bluetooth_printers_from(
        {"/org/bluez/hci0/dev": {"org.bluez.Device1": {"Address": ADDRESS, **props}}})


@pytest.mark.parametrize("props, kind", [
    ({"Alias": "Whatever", "UUIDs": [SERVICE]}, "ble"),
    ({"Alias": "MPT-II", "UUIDs": []}, "ble"),
    ({"Alias": "Printer001"}, "ble"),
    ({"Alias": "MPT-II", "UUIDs": [SPP, SERVICE]}, "bluetooth"),
    ({"Alias": "Whatever", "UUIDs": [SERVICE], "Class": 0x1F00}, "bluetooth"),
    ({"Alias": "MP583", "UUIDs": [SPP]}, "bluetooth"),
    # not receipt printers
    ({"Alias": "LEDDMX-03-1FF7", "UUIDs": [ble.PORTS[3][0]]}, None),
    ({"Alias": "HP OfficeJet 5200"}, None),
    ({"Alias": "Position Sensor"}, None),
    ({"Alias": "GT01", "UUIDs": [ble.CAT_SERVICE]}, None),
    ({"Alias": "Headphones", "Class": 0x240404, "UUIDs": []}, None),
])
def test_kinds(props, kind):
    assert [p.kind for p in seen(**props)] == ([kind] if kind else [])


def test_classic_bluetooth_is_never_replaced():
    assert merge_bluetooth([CLASSIC], [BLE]) == [CLASSIC]
    assert merge_bluetooth([BLE], [CLASSIC]) == [CLASSIC]
    assert merge_bluetooth([], [BLE]) == [BLE]


def test_addresses_and_settings():
    assert uri.uri_for(BLE) == "inkless://ble/00-11-22-33-44-66?name=MPT-II"
    assert uri.printer_for(uri.uri_for(BLE)) == BLE
    paper, device = printer_id(path_for("58mm", uri.uri_for(BLE)))
    assert uri.printer_for(device).kind == "ble"
    assert parse_printer_spec(f"ble:{ADDRESS}", [CLASSIC]).kind == "ble"
    assert parse_printer_spec(ADDRESS, [BLE]) == BLE
    config = cfg.load()
    cfg.remember_printer(config, BLE)
    assert cfg.remembered_bluetooth(config) == [BLE]


# --------------------------------------------------- against a pretend BlueZ


def first_line(process):
    assert select.select([process.stdout], [], [], 10)[0], "it never started"
    return process.stdout.readline().strip()


@pytest.fixture
def bluez(monkeypatch, tmp_path):
    if not shutil.which("dbus-daemon"):
        pytest.skip("dbus-daemon isn't installed")
    from gi.repository import Gio

    conf = tmp_path / "bus.conf"
    conf.write_text(
        '<busconfig><type>session</type>'
        f'<listen>unix:dir={tmp_path}</listen><policy context="default">'
        '<allow send_destination="*" eavesdrop="true"/><allow eavesdrop="true"/>'
        '<allow own="*"/></policy></busconfig>')
    daemon = subprocess.Popen(["dbus-daemon", f"--config-file={conf}", "--print-address", "--nofork"],
                              stdout=subprocess.PIPE, text=True)
    address = first_line(daemon)
    log, running = tmp_path / "log", [daemon]

    def start(**settings):
        settings = {"advertised": [SERVICE], "service": SERVICE, "mtu": 103, "characteristics": {
            WRITER: ["write", "write-without-response"], ANSWERS: ["notify"]}, **settings}
        fake = subprocess.Popen([sys.executable, str(Path(__file__).with_name("fake_bluez.py")),
                                 address, str(log), json.dumps(settings)], stdout=subprocess.PIPE, text=True)
        running.append(fake)
        assert first_line(fake) == "ready"
        flags = Gio.DBusConnectionFlags
        connection = Gio.DBusConnection.new_for_address_sync(
            address, flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION, None, None)
        monkeypatch.setattr(transport, "system_bus", lambda: connection)
        monkeypatch.setattr(ble, "system_bus", lambda: connection)
        monkeypatch.setattr(ble.BleTransport, "bytes_per_second", 1_000_000)
        monkeypatch.setattr(transport, "BUSY_SECONDS", 0)
        monkeypatch.setattr(ble, "FIND_SECONDS", 1)
        monkeypatch.setattr(ble, "LOCK_NAME", f"\0{tmp_path}-")
        return lambda: [json.loads(line) for line in log.read_text().splitlines()]

    yield start
    for process in reversed(running):
        process.terminate()
        process.wait()
        process.stdout.close()


def names(events):
    return [e["event"] for e in events if e["event"] != "WriteValue"]


def written(events):
    return [bytes.fromhex(e["data"]) for e in events if e["event"] == "WriteValue"]


def test_prints(bluez):
    from PIL import Image

    events = bluez()
    job = encode_job(Image.effect_noise((384, 40), 90).convert("1"))
    transport.send(BLE, job)
    pieces = written(events())
    assert b"".join(pieces) == job
    assert max(map(len, pieces)) == 100, "what the printer negotiated, minus 3"
    assert {e.get("type") for e in events() if e["event"] == "WriteValue"} == {"request"}
    assert names(events()) == ["Set", "Connect", "AcquireNotify", "Disconnect"]


def test_never_writes_too_much_at_once(bluez):
    events = bluez(mtu=517)
    transport.send(BLE, bytes(1000))
    assert max(map(len, written(events()))) == ble.MAX_WRITE


def test_an_old_bluez_doesnt_say_how_much(bluez):
    settings = {"characteristics": {WRITER: ["write-without-response"]}, "mtu": None}
    events = bluez(**settings)
    transport.send(BLE, bytes(50))
    assert list(map(len, written(events()))) == [20, 20, 10]
    assert {e.get("type") for e in events() if e["event"] == "WriteValue"} == {"command"}


def test_status(bluez):
    bluez(paper_out=True)
    status = transport.query_status(BLE)
    assert status.paper_out and not status.ready


def test_finds_a_printer_bluez_has_forgotten(bluez):
    events = bluez(known=False)
    transport.send(BLE, b"hello")
    assert names(events())[:2] == ["StartDiscovery", "StopDiscovery"]
    assert written(events()) == [b"hello"]


def test_a_search_finds_it(bluez):
    bluez(known=False)
    assert transport.find_bluetooth_printers(scan_seconds=1.5) == [BLE]


def test_a_printer_that_isnt_there(bluez):
    events = bluez(known=False, absent=True)
    with pytest.raises(PrinterError, match="Couldn't reach MPT-II"):
        transport.send(BLE, b"hello")
    assert names(events()) == ["StartDiscovery", "StopDiscovery"]


def test_a_connection_someone_else_made_is_left_alone(bluez):
    events = bluez(connected=True)
    transport.send(BLE, b"hello")
    assert names(events()) == ["AcquireNotify"] and written(events()) == [b"hello"]


@pytest.mark.parametrize("method, error, message", [
    ("Connect", "org.bluez.Error.Failed", "Couldn't reach"),
    ("WriteValue", "org.bluez.Error.NotPermitted", "pairing"),
    ("Connect", "org.bluez.Error.NotReady", "switched off"),
])
def test_errors(bluez, method, error, message):
    events = bluez(errors={method: error})
    with pytest.raises(PrinterError, match=message):
        transport.send(BLE, b"hello")
    assert names(events())[-1] == "Disconnect"
    with pytest.raises(PrinterError, match=message):
        transport.send(BLE, b"hello")  # not "busy": the first one cleaned up


def test_prints_without_answers(bluez):
    events = bluez(errors={"AcquireNotify": "org.bluez.Error.NotSupported"})
    with transport.open_transport(BLE) as connection:
        assert connection.query_status() is None
        connection.write(b"hello")
    assert written(events())[-1] == b"hello"


@pytest.mark.parametrize("service, message", [
    (ble.CAT_SERVICE, "cat printer"), ("0000180f-0000-1000-8000-00805f9b34fb", "doesn't offer")])
def test_other_devices(bluez, service, message):
    bluez(service=service, characteristics={"0000ae01-0000-1000-8000-00805f9b34fb": ["write"]})
    with pytest.raises(PrinterError, match=message):
        transport.send(BLE, b"hello")


def test_one_program_at_a_time(bluez):
    bluez()
    with transport.open_transport(BLE), pytest.raises(PrinterBusy):
        transport.send(BLE, b"hello")
    transport.send(BLE, b"hello")
