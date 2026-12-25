import json
import select
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from inkless.core import ble, transport
from inkless.core.transport import PrinterError
from inkless.ipp import printer as ipp_printer


@pytest.fixture(autouse=True)
def own_settings(monkeypatch, tmp_path_factory):
    """Tests neither read nor change the settings of whoever runs them."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path_factory.mktemp("config")))


class FakeDevice:
    def __init__(self):
        self.received, self.error, self.status, self.opened = [], None, None, 0

    def open_transport(self, info):
        device = self

        opened_info = info

        class Transport:
            info = opened_info

            def open(self):
                device.opened += 1
                if device.error:
                    raise PrinterError(device.error)

            def query_status(self):
                return device.status

            def write(self, data):
                device.received.append(data)

            def close(self):
                pass

        return Transport()


@pytest.fixture
def device(monkeypatch):
    device = FakeDevice()
    monkeypatch.setattr(ipp_printer, "open_transport", device.open_transport)
    monkeypatch.setattr(ipp_printer.Printer.__init__, "__defaults__", (0.02,))
    return device


# --------------------------------------------------------- a pretend BlueZ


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
    service, writer, answers = ble.PORTS[0]
    log, running = tmp_path / "log", [daemon]

    def start(**settings):
        settings = {"advertised": [service], "service": service, "mtu": 103, "characteristics": {
            writer: ["write", "write-without-response"], answers: ["notify"]}, **settings}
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
