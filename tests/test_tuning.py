import io
import struct

import pytest
from PIL import Image

from inkless import cli
from inkless.core import config as cfg
from inkless.core import printers, transport
from inkless.core.escpos import INITIALIZE, encode_job
from inkless.core.transport import BluetoothTransport, PrinterInfo
from inkless.core.tuning import COMMANDS, DARKNESS, SPEED, Tuning, slowdown
from inkless.driver import ppd
from inkless.driver.filter import convert
from inkless.driver.raster import Page
from inkless.ipp import printer as ipp_printer
from inkless.web import jobs

BT = PrinterInfo("bluetooth", "00:11:22:33:44:55", "MP583")
USB = PrinterInfo("usb", "/dev/usb/lp0", "Till", usb_id="0483:5840")
IMAGE = Image.new("L", (384, 20), 0)
DARK = Tuning("dark")


def commands_in(data):
    """The commands in ESC/POS output, without the pixels."""
    found, i = [], 0
    while i < len(data):
        if data[i:i + 3] == b"\x1dv0":
            width, height = struct.unpack("<HH", data[i + 4:i + 8])
            found.append("image")
            i += 8 + width * height
            continue
        size = {b"\x1b@": 2, b"\x1bJ": 3, b"\x1dV": 3, b"\x1b7": 5, b"\x1d(": 7}[data[i:i + 2]]
        found.append(data[i:i + size])
        i += size
    return found


# --------------------------------------------------------------- commands


def test_normal_sends_nothing():
    data = encode_job(IMAGE)
    assert Tuning().wrap(data) == data
    assert Tuning(commands="epson").wrap(data) == data


def test_common_commands():
    assert commands_in(DARK.wrap(encode_job(IMAGE))) == [
        b"\x1b@", b"\x1b7\x07\x6e\x02", "image", b"\x1b7\x07\x50\x02"]
    times = [Tuning(level).begin()[3] for level in ("light", "dark", "darker", "darkest")]
    assert times == sorted(times) and times[0] < 80 < times[1]
    assert Tuning(speed="slow").begin()[4] > 2


def test_epson_commands():
    tuning = Tuning("light", "slow", "epson")
    assert commands_in(tuning.wrap(encode_job(IMAGE))) == [
        b"\x1b@", b"\x1d(K\x02\x001\xfd", b"\x1d(K\x02\x002\x04", "image",
        b"\x1d(K\x02\x001\x00", b"\x1d(K\x02\x002\x00"]


def test_never_heats_more_dots_at_once():
    """That would need more current than a battery or USB port may give."""
    for level in DARKNESS:
        for speed in SPEED:
            tuning = Tuning(level, speed)
            assert (tuning.begin() or b"\x1b7\x07")[2] == 7


# ----------------------------------------------------------------- pacing


def test_bluetooth_waits_for_slower_prints(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(transport.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(transport.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(BluetoothTransport, "_write_chunk", lambda self, chunk: None)
    monkeypatch.setattr(BluetoothTransport, "drain", lambda self: None)

    def seconds(data):
        clock[0] = 0.0
        BluetoothTransport(BT).write(data)
        return clock[0]

    job = encode_job(Image.new("L", (384, 1000), 0))
    normal = seconds(job)
    assert normal == pytest.approx(len(job) / 16_000, rel=0.05)
    assert seconds(DARK.wrap(job)) == pytest.approx(normal * 112 / 82, rel=0.05)
    assert seconds(Tuning(speed="slow", commands="epson").wrap(job)) > normal * 1.9


@pytest.mark.parametrize("data", [b"", b"\x1b@", b"\x1b7", b"\x1b@\x1b7\x07", b"\x1d(K\x02\x00",
                                  b"\x1d(K\x02\x002", b"plain text", Tuning("light").begin()])
def test_pace_of_anything_else_is_normal(data):
    assert slowdown(data) == 1.0


# --------------------------------------------------------------- settings


def test_settings_belong_to_a_printer():
    config = cfg.load()
    cfg.set_tuning(config, USB, DARK)
    cfg.save(config)
    config = cfg.load()
    replugged = PrinterInfo("usb", "/dev/usb/lp3", "Till", usb_id="0483:5840")
    assert cfg.tuning_for(config, replugged) == DARK
    assert cfg.tuning_for(config, BT) == Tuning()


@pytest.mark.parametrize("stored", [
    None, [], "dark", {"bluetooth:00:11:22:33:44:55": "dark"},
    {"bluetooth:00:11:22:33:44:55": {"darkness": "black", "speed": 5, "commands": ["epson"]}},
])
def test_damaged_settings(stored):
    assert cfg.tuning_for({"tuning": stored}, BT) == Tuning()


# ------------------------------------------------- every way of printing


@pytest.fixture
def dark():
    config = cfg.load()
    cfg.set_tuning(config, BT, DARK)
    cfg.save(config)
    return config


def test_from_the_app_and_command_line(dark, monkeypatch):
    sent = []
    monkeypatch.setattr(printers, "send", lambda info, data, *_: sent.append(data))
    printers.print_image(IMAGE, BT, dark)
    printers.print_image(IMAGE, USB, dark)
    assert commands_in(sent[0])[1] == DARK.begin() and "image" in commands_in(sent[1])[1]


def test_from_websites(dark):
    data = jobs.encode(IMAGE, BT, "58mm", cut=True, feed_mm=0)
    assert commands_in(data) == [b"\x1b@", DARK.begin(), "image", b"\x1dV\x01", DARK.end()]


def test_from_phones(dark, device):
    queue = ipp_printer.Printer(ipp_printer.PAPERS["58mm"], "inkless://bluetooth/00-11-22-33-44-55",
                                "/ipp/print")
    job = queue.create("x", "jane", "", 1, ipp_printer.PageOptions())
    file = io.BytesIO()
    IMAGE.save(file, "PNG")
    queue.submit(job, *queue.convert(io.BytesIO(file.getvalue()), job.options))
    for _ in range(200):
        if job.over:
            break
        job.cancel.wait(0.02)
    (data,) = device.received
    assert commands_in(data)[:2] == [b"\x1b@", DARK.begin()] and data.endswith(DARK.end())


def test_from_other_apps():
    def page(darkness, speed, commands):
        integers = [0] * 16
        integers[ppd.SLOT_DARKNESS:ppd.SLOT_COMMANDS + 1] = darkness, speed, commands
        return Page(IMAGE, tuple(integers))

    data = b"".join(convert(iter([page(2, 0, 0), page(2, 0, 0)])))
    found = commands_in(data)
    assert found[:2] == [b"\x1b@", DARK.begin()] and found[-1] == DARK.end()
    assert found.count(DARK.begin()) == 1
    assert b"\x1b7" not in b"".join(convert(iter([page(0, 0, 1)])))[:20]
    data = b"".join(convert(iter([page(1, 1, 1)])))
    assert commands_in(data)[1:3] == [b"\x1d(K\x02\x001\xfd", b"\x1d(K\x02\x002\x04"]


def test_system_printers_start_with_the_same_settings(dark, monkeypatch):
    from inkless.core import system

    calls = []
    monkeypatch.setattr(system, "_lpadmin", calls.append)
    monkeypatch.setattr(system, "driver_installed", lambda: True)
    monkeypatch.setattr(system, "ppd_path", lambda paper: "/x.ppd")
    monkeypatch.setattr(system, "queues", dict)
    system.add_printer(BT, "58mm")
    system.add_printer(USB, "58mm")
    assert "InkDarkness=Dark" in calls[0]
    assert not any(a.startswith("Ink") for a in calls[1])
    text = ppd.generate(ipp_printer.PAPERS["58mm"])
    for option in ppd.tuning_options(Tuning("darkest", "slow", "epson")):
        assert f"*{option.replace('=', ' ')}/" in text


# ------------------------------------------------------------------- test


@pytest.mark.parametrize("commands", COMMANDS)
def test_darkness_test(monkeypatch, commands):
    sent = []
    monkeypatch.setattr(printers, "send_parts", lambda info, parts, *_: sent.extend(parts))
    printers.print_darkness_test(BT, cfg.load(), commands)
    assert len(sent) == len(DARKNESS)
    assert sent[0].startswith(INITIALIZE + b"\x1dv0"), "the first strip is an untouched printer"
    for level, part in zip(list(DARKNESS)[1:], sent[1:]):
        tuning = Tuning(level, commands=commands)
        assert part.startswith(tuning.begin()) and tuning.end() in part


def test_command_line(monkeypatch, capsys):
    config = cfg.load()
    cfg.remember_printer(config, BT)
    cfg.save(config)
    monkeypatch.setattr(printers, "find_usb_printers", lambda: [])
    monkeypatch.setattr(printers, "find_bluetooth_printers", lambda: [])
    assert cli.main(["darkness", "darker", "--speed", "slow"]) == 0
    assert cfg.tuning_for(cfg.load(), BT) == Tuning("darker", "slow")
    capsys.readouterr()
    assert cli.main(["darkness"]) == 0
    assert "darker" in capsys.readouterr().out
    assert cli.main(["darkness", "dark", "--test"]) == 1
