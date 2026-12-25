import threading
import time

import pytest
from PIL import Image

from inkless.core import ble, cat, printers, transport
from inkless.core import config as cfg
from inkless.core.escpos import cut, encode_job, feed, raster
from inkless.core.transport import (
    Cancelled, PrinterError, PrinterInfo, bluetooth_info, merge_bluetooth,
)
from inkless.core.tuning import COMMANDS, DARKNESS, SPEED, Tuning
from inkless.driver import backend, uri

ADDRESS = "00:11:22:33:44:66"
UUID = "0000{}-0000-1000-8000-00805f9b34fb".format
SPP = "00001101-0000-1000-8000-00805f9b34fb"
CLASSIC = {UUID("ae01"): ["write-without-response"], UUID("ae02"): ["notify"]}
NEW = {**CLASSIC, UUID("ae03"): ["write-without-response"]}


def info(name):
    return bluetooth_info("ble", ADDRESS, name, cat=True)


# ------------------------------------------------------ telling them apart


def seen(**props):
    return transport._bluetooth_printers_from(
        {"/org/bluez/hci0/dev": {"org.bluez.Device1": {"Address": ADDRESS, **props}}})


@pytest.mark.parametrize("props, expected", [
    ({"Alias": "Whatever", "UUIDs": [UUID("ae30")]}, True),
    ({"Alias": "Whatever", "UUIDs": [UUID("af30")]}, True),
    ({"Alias": "GT01"}, True),
    ({"Alias": "MX10-3F2A", "UUIDs": []}, True),
    ({"Alias": "GB03PL-1A2B"}, True),
    ({"Alias": "X6h-1A2B"}, True),
    ({"Alias": "MXW01"}, True),
    ({"Alias": "X6h-1A2B", "UUIDs": [SPP, UUID("ae30")], "Class": 0x040680}, True),
    # receipt printers
    ({"Alias": "MPT-II", "UUIDs": [ble.RECEIPT_SERVICE, UUID("ae30")]}, False),
    ({"Alias": "MP583", "UUIDs": [SPP]}, False),
    # neither
    ({"Alias": "GT01", "Class": 0x240404}, None),
    ({"Alias": "MX Master 3"}, None),
    ({"Alias": "X6"}, None),
])
def test_kinds(props, expected):
    assert [p.cat for p in seen(**props)] == ([] if expected is None else [expected])


def test_remembered():
    config = cfg.load()
    cfg.remember_printer(config, info("GB02"))
    cfg.save(config)
    assert cfg.saved_printer(cfg.load()) == info("GB02")
    assert info("GB02").detail == f"Cat printer · {ADDRESS}"
    assert uri.printer_for(uri.uri_for(info("GB02"))).kind == "ble"
    assert not PrinterInfo.from_dict({"kind": "ble", "address": ADDRESS}).cat, "settings from 0.8"
    classic = PrinterInfo("bluetooth", ADDRESS, "X6h-1A2B")
    assert merge_bluetooth([classic], [info("X6h-1A2B")]) == [info("X6h-1A2B")]


# ------------------------------------------------------- the picture inside


def picture(rows):
    return Image.effect_noise((384, rows), 90).convert("1")


def lines(image):
    """What should come out: each line as 48 bytes, the leftmost dot lowest."""
    dots = image.convert("1").load()
    return [bytes(sum((not dots[x + bit, y]) << bit for bit in range(8)) for x in range(0, 384, 8))
            for y in range(image.height)]


def test_reads_the_job():
    image = picture(300)
    job = cat.read_job(encode_job(image, feed_dots=300, cut_paper=True))
    assert [row.translate(cat._MIRROR) for row in job.rows] == lines(image) + [bytes(48)] * 300
    assert job.tuning == Tuning()
    narrow = cat.read_job(raster(Image.new("1", (8, 2), 0)))
    assert narrow.rows == [b"\xff" + bytes(47)] * 2


@pytest.mark.parametrize("commands", COMMANDS)
@pytest.mark.parametrize("speed", SPEED)
@pytest.mark.parametrize("darkness", DARKNESS)
def test_reads_darkness_and_speed(darkness, speed, commands):
    data = Tuning(darkness, speed, commands).wrap(encode_job(picture(2), feed_dots=5))
    job = cat.read_job(data)
    assert (job.tuning.darkness, job.tuning.speed, len(job.rows)) == (darkness, speed, 7)


@pytest.mark.parametrize("data, message", [
    (raster(Image.new("1", (576, 9))), "58 mm"),
    (raster(Image.new("1", (384, 9)))[:-1], "damaged"),
    (b"Hello\n", "prepared"),
    (b"\x1b", "prepared"),
])
def test_other_data(data, message):
    with pytest.raises(PrinterError, match=message):
        cat.read_job(data)


def test_messages():
    # Known from several projects: asking for the status, and "please wait".
    assert cat.message(b"\x51\x78", 0xA3, b"\0") == bytes.fromhex("5178a30001000000ff")
    assert cat.message(b"\x51\x78", 0xAE, b"\x10")[-2:] == b"\x70\xff"
    assert cat.message(b"\x51\x78", 0xA4, b"\x32")[-2:] == b"\x9e\xff"
    first, second = cat.message(b"\x51\x78", 1, b"ab"), cat.message(b"\x51\x78", 2, b"c")
    both = b"noise" + first + second
    assert cat.read_messages(b"\x51\x78", both) == ([(1, b"ab"), (2, b"c")], b"")
    found, rest = cat.read_messages(b"\x51\x78", first + second[:4])
    assert (found, rest) == ([(1, b"ab")], second[:4])
    assert cat.read_messages(b"\x51\x78", rest + second[4:])[0] == [(2, b"c")]


def test_heat_stays_reasonable():
    assert max(cat.ClassicCat._ENERGIES.values()) <= 0x6000
    assert max(cat.NewCat._INTENSITIES.values()) <= 0x64
    for levels in (cat.ClassicCat._ENERGIES, cat.NewCat._INTENSITIES):
        order = [levels[name] for name in ("light", "normal", "dark", "darker", "darkest")]
        assert order == sorted(set(order)) and set(levels) == set(DARKNESS)


# ------------------------------------------- against a pretend cat printer


@pytest.fixture
def cats(bluez, monkeypatch):
    for language in (cat.ClassicCat, cat.NewCat):
        monkeypatch.setattr(language, "bytes_per_second", 1_000_000)
    monkeypatch.setattr(cat, "ANSWER_SECONDS", 0.3)

    def start(kind="Classic", name="GB02", characteristics=None, mtu=103, **settings):
        events = bluez(cat=kind, name=name, service=UUID("ae30"), advertised=[UUID("af30")], mtu=mtu,
                       characteristics=characteristics or (NEW if kind == "New" else CLASSIC),
                       cat_settings=settings)

        def happened(event):
            assert not [e for e in events() if e["event"] in ("wrong", "lost")]
            return [e for e in events() if e["event"] == event]
        return happened
    return start


def printed(happened):
    return [bytes.fromhex(e["data"]) for e in happened("row")]


def commands(happened):
    return {e["command"]: e["data"] for e in happened("command")}


@pytest.mark.parametrize("mtu", [None, 63, 247])
@pytest.mark.parametrize("kind, name", [("Classic", "GB02"), ("New", "MXW01"),
                                        ("Classic", "Whatever"), ("New", "Whatever")])
def test_prints(cats, kind, name, mtu):
    # Some classic ones have the third channel too, so it doesn't tell.
    happened = cats(kind, name, characteristics=NEW, mtu=mtu)
    image = picture(150)
    transport.send(info(name), encode_job(image, feed_dots=20))
    assert printed(happened) == lines(image) + [bytes(48)] * 20
    assert happened("Disconnect")


def test_waits_when_the_printer_says_so(cats):
    happened = cats(memory=30, slow=True)  # which loses lines if we don't wait
    image = picture(80)
    transport.send(info("GB02"), encode_job(image))
    assert printed(happened) == lines(image)
    assert happened("pause")


def test_a_printer_that_never_goes_on(cats, monkeypatch):
    monkeypatch.setattr(cat, "PAUSE_SECONDS", 0.5)
    cats(memory=30, slow=True, never_resumes=True)
    with pytest.raises(PrinterError, match="stopped in the middle"):
        transport.send(info("GB02"), encode_job(picture(400)))


def test_switched_off_while_printing(cats):
    cats(memory=30, slow=True, switched_off=True)
    with pytest.raises(PrinterError, match="Lost the connection to GB02"):
        transport.send(info("GB02"), encode_job(picture(400)))


def test_without_a_way_to_answer(cats):
    """It still prints, without keeping the computer busy while waiting."""
    happened = cats(characteristics={UUID("ae01"): ["write-without-response"]}, memory=1000)
    before = time.process_time()
    transport.send(info("GB02"), encode_job(picture(30)))
    assert time.process_time() - before < 1
    assert len(printed(happened)) == 30


def test_darkness_and_speed(cats):
    happened = cats()
    transport.send(info("GB02"), encode_job(picture(5)))
    sent = commands(happened)
    assert (sent[0xAF], sent[0xBD], sent[0xBE]) == ("e02e", "20", "01")
    transport.send(info("GB02"), Tuning("darkest", "slow").wrap(encode_job(picture(5))))
    assert (commands(happened)[0xAF], commands(happened)[0xBD]) == ("c05d", "30")


def test_darkness_of_the_new_ones(cats):
    happened = cats("New", "MXW01")
    transport.send(info("MXW01"), Tuning("light").wrap(encode_job(picture(5))))
    assert commands(happened) == {0xA2: "58", 0xA9: "5a003000"}
    assert printed(happened)[5:] == [bytes(48)] * 85, "it needs at least 90 lines"


def test_darkness_test(cats):
    happened = cats()
    image_rows = [strip.height for _, strip in printers.darkness_strips("58mm", "common", True)]
    printers.print_darkness_test(info("GB02"), {**cfg.load(), "feed_mm": 0}, "common")
    assert [e["data"] for e in happened("command") if e["command"] == 0xAF] == [
        "e02e", "401f", "803e", "204e", "c05d"]
    assert len(printed(happened)) == sum(image_rows) + 5 * 16


def test_status(cats):
    cats(status=0x01)
    assert transport.query_status(info("GB02")).summary == "Out of paper"


@pytest.mark.parametrize("flags, summary, ready", [
    (0x00, "Ready", True), (0x02, "Cover open", False), (0x04, "Too hot, let it cool down", False),
    (0x08, "Battery low", True), (0x10, "Ready", True), (0x80, "Ready", True)])
def test_classic_status(flags, summary, ready):
    status, moving = cat.ClassicCat(None)._read_status(bytes([flags, 0, 0x27]))
    assert (status.summary, status.ready, moving) == (summary, ready, flags == 0x80)


@pytest.mark.parametrize("payload, summary", [
    ("0000005019000000", "Ready"), ("0000005019000109", "Out of paper"),
    ("0000005019000104", "Too hot, let it cool down"), ("0000005019000108", "Battery low"),
    ("0000005019000177", "Printer error"), ("00", "Ready")])
def test_new_status(payload, summary):
    status, _ = cat.NewCat(None)._read_status(bytes.fromhex(payload))
    assert status.summary == summary and status.ready == (summary == "Ready")


def test_paper_runs_out(cats):
    happened = cats(stop_after=100)
    with pytest.raises(PrinterError, match="GB02: Out of paper"):
        transport.send(info("GB02"), encode_job(picture(400)))
    assert len(printed(happened)) < 400


def test_a_busy_printer(cats):
    happened = cats("New", "MXW01", busy=2)
    transport.send(info("MXW01"), encode_job(picture(100)))
    assert len(printed(happened)) == 100
    assert happened("done"), "waits until it's on paper"


def test_a_printer_that_refuses(cats):
    cats("New", "MXW01", refuses=True)
    with pytest.raises(PrinterError, match="refused"):
        transport.send(info("MXW01"), encode_job(picture(100)))


def test_answers_without_an_ending(cats):
    happened = cats("New", "MXW01", short=True)
    transport.send(info("MXW01"), encode_job(picture(100)))
    assert len(printed(happened)) == 100


def test_a_known_printer_that_says_nothing(cats):
    happened = cats(silent=True, memory=1000)
    with transport.open_transport(info("GB02")) as connection:
        assert connection.query_status() is None
        connection._cat.query_status = lambda *_: None  # not to wait in this test
        connection.write(encode_job(picture(30)))
        time.sleep(0.3)
    assert len(printed(happened)) == 30


def test_another_gadget_with_the_same_chip(cats):
    cats(silent=True, name="Desk Lamp")
    with pytest.raises(PrinterError, match="doesn't offer"):
        transport.send(info("Desk Lamp"), encode_job(picture(30)))


@pytest.mark.parametrize("kind, name, stop", [("Classic", "GB02", (0xA6, "aa55170000000000000017")),
                                              ("New", "MXW01", (0xAC, "00"))])
def test_cancel(cats, kind, name, stop):
    happened = cats(kind, name)
    cancel = threading.Event()

    def progress(sent, total):
        if sent > total / 2:
            cancel.set()

    with pytest.raises(Cancelled):
        transport.send(info(name), encode_job(picture(400)), progress, cancel)
    last = happened("command")[-1]
    assert (last["command"], last["data"]) == stop
    transport.send(info(name), encode_job(picture(100)))  # and it still works
    assert printed(happened)[-50:]


def test_progress(cats):
    cats()
    data, steps = encode_job(picture(200)), []
    transport.send(info("GB02"), data, lambda sent, total: steps.append((sent, total)))
    assert steps[0] == (0, len(data)) and steps[-1] == (len(data), len(data))
    assert steps == sorted(steps)


def test_nothing_to_print(cats):
    happened = cats()
    transport.send(info("GB02"), feed(0) + cut())
    assert not happened("row") and not happened("command")


def test_from_other_apps(cats):
    """What CUPS runs for Ctrl+P."""
    happened = cats()
    image = picture(100)
    assert backend.send_job(uri.uri_for(info("GB02")), encode_job(image), copies=2) == backend.OK
    assert printed(happened) == lines(image) * 2
