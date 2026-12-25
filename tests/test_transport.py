import threading

import pytest

from inkless.core import config as cfg
from inkless.core import transport
from inkless.core.printers import default_printer
from inkless.core.transport import Cancelled, PrinterInfo, Transport, parse_printer_spec

USB = PrinterInfo("usb", "/dev/usb/lp0", "MIAOBAO 58Printer", "USB")
BT = PrinterInfo("bluetooth", "00:11:22:33:44:55", "MP583", "Bluetooth")


class FakeTransport(Transport):
    chunk_size = 10

    def __init__(self, replies=()):
        super().__init__(BT)
        self.sent = bytearray()
        self.replies = list(replies)

    def open(self):
        pass

    def close(self):
        pass

    def _write_chunk(self, chunk):
        self.sent += chunk

    def read(self, size, timeout):
        return bytes([self.replies.pop(0)]) if self.replies else b""


def test_write_sends_everything_and_reports_progress():
    t = FakeTransport()
    seen = []
    t.write(b"x" * 35, progress=lambda sent, total: seen.append((sent, total)))
    assert bytes(t.sent) == b"x" * 35
    assert seen[0] == (0, 35) and seen[-1] == (35, 35)


def test_write_can_be_cancelled():
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        FakeTransport().write(b"data", cancel=cancel)


def test_status_query():
    assert FakeTransport([0x12, 0x12, 0x72]).query_status().paper_out
    assert FakeTransport([]).query_status() is None


@pytest.mark.parametrize(
    "spec, expected",
    [
        ("usb", USB),
        ("bt", BT),
        ("MP583", BT),
        ("mp5", BT),
        ("00:11:22:33:44:55", BT),
        ("bt:00:11:22:33:44:55", BT),
        ("/dev/usb/lp0", USB),
    ],
)
def test_parse_printer_spec(spec, expected):
    assert parse_printer_spec(spec, [USB, BT]) == expected


def test_parse_unknown_bluetooth_address():
    info = parse_printer_spec("AA:BB:CC:DD:EE:FF", [])
    assert info.kind == "bluetooth" and info.address == "AA:BB:CC:DD:EE:FF"


def test_default_printer_prefers_saved_then_usb():
    config = dict(cfg.DEFAULTS)
    assert default_printer(config, [BT, USB]) == USB
    cfg.remember_printer(config, BT)
    assert default_printer(config, [USB]) == BT  # Bluetooth needn't be "present"
    assert config["bluetooth_printers"][0]["address"] == BT.address


def test_printer_info_round_trip():
    assert PrinterInfo.from_dict(BT.to_dict()) == BT
    assert PrinterInfo.from_dict({"nope": 1}) is None


def test_waits_for_a_busy_printer(monkeypatch):
    monkeypatch.setattr(transport.time, "sleep", lambda seconds: None)
    attempts = []

    class Busy(FakeTransport):
        def open(self):
            attempts.append(1)
            if len(attempts) < 4:
                raise transport.PrinterBusy("busy")

    with Busy():
        assert len(attempts) == 4
