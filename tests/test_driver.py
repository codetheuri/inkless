import io
import shutil
import struct
import subprocess

import pytest
from PIL import Image

from inkless.core import escpos, system
from inkless.core.escpos import PrinterStatus
from inkless.core.paper import PAPERS
from inkless.core.transport import PrinterError, PrinterInfo
from inkless.driver import backend, ppd, uri
from inkless.driver import filter as cups_filter
from inkless.driver.raster import Page, RasterError, read_pages

USB = PrinterInfo("usb", "/dev/usb/lp0", "MIAOBAO 58Printer", usb_id="0483:5840")
BT = PrinterInfo("bluetooth", "00:11:22:33:44:55", "My Printer & co")


def header(width, height, bits=8, line=None, space=18, integers=(), order="<"):
    data = bytearray(1796)
    struct.pack_into(order + "2I", data, 372, width, height)
    struct.pack_into(order + "4I", data, 388, bits, line or (width * bits + 7) // 8, 0, space)
    struct.pack_into(order + "16I", data, 452, *(list(integers) + [0] * 16)[:16])
    return bytes(data)


def options(dither=0, trim=0, feed=0, cut=0, dots=384):
    return (dither, trim, feed, cut, dots) + (0,) * 11


# --------------------------------------------------------------- raster


def test_reads_pages_and_options():
    stream = b"3SaR" + (header(2, 2, integers=(1, 2, 3)) + b"\x00\xff\xff\x00") * 2
    pages = list(read_pages(io.BytesIO(stream)))
    assert len(pages) == 2
    assert pages[0].image.tobytes() == b"\x00\xff\xff\x00"
    assert pages[0].integers[:3] == (1, 2, 3)


def test_black_color_space_big_endian_and_padding():
    stream = b"RaS3" + header(2, 1, line=4, space=3, order=">") + b"\xff\x00\x00\x00"
    page = next(read_pages(io.BytesIO(stream)))
    assert page.image.tobytes() == b"\x00\xff"  # K: 255 means full black


def test_reads_compressed_pages():
    # Two identical lines: 3 repeated pixels, then 2 literal ones.
    body = bytes([1, 2, 0x10, 255, 0x20, 0x30])
    page = next(read_pages(io.BytesIO(b"2SaR" + header(5, 2) + body)))
    assert page.image.tobytes() == b"\x10\x10\x10\x20\x30" * 2


@pytest.mark.parametrize("stream", [
    b"nope", b"3SaR" + b"\0" * 10, b"3SaR" + header(4, 4) + b"\0",
    b"3SaR" + header(0, 4), b"3SaR" + header(4, 4, bits=16),
])
def test_bad_raster_is_rejected(stream):
    with pytest.raises(RasterError):
        list(read_pages(io.BytesIO(stream)))


def test_empty_job_has_no_pages():
    assert list(read_pages(io.BytesIO(b""))) == []


# --------------------------------------------------------------- filter


def sheet(height=100, box=(10, 40, 50, 60), width=384):
    image = Image.new("L", (width, height), 255)
    if box:
        image.paste(0, box)
    return image


def rows_printed(data):
    return sum(data[i + 6] | data[i + 7] << 8 for i in range(len(data)) if data[i:i + 3] == b"\x1dv0")


def run(*pages):
    return b"".join(cups_filter.convert(iter(pages)))


def test_trimming():
    assert rows_printed(run(Page(sheet(), options(trim=ppd.TRIM_ALL)))) == 20
    assert rows_printed(run(Page(sheet(), options(trim=ppd.TRIM_END)))) == 60
    assert rows_printed(run(Page(sheet(), options(trim=ppd.TRIM_NONE)))) == 100


def test_blank_pages_use_no_paper():
    assert run(Page(sheet(box=None), options())) == escpos.INITIALIZE


def test_cutting():
    pages = [Page(sheet(), options(cut=ppd.CUT_PAGE))] * 2
    assert run(*pages).count(escpos.cut()) == 2
    pages = [Page(sheet(), options(cut=ppd.CUT_JOB))] * 2
    assert run(*pages).endswith(escpos.cut()) and run(*pages).count(escpos.cut()) == 1
    assert escpos.cut() not in run(Page(sheet(), options()))


def test_fit_width():
    assert cups_filter.fit_width(sheet(width=383), 384).width == 384
    assert cups_filter.fit_width(sheet(width=768, height=200), 384).size == (384, 100)


def test_filter_reports_bad_input(capsys):
    assert cups_filter.run(io.BytesIO(b"junk"), io.BytesIO()) == 1
    assert "ERROR:" in capsys.readouterr().err


# ------------------------------------------------------------------ ppd


@pytest.mark.parametrize("paper", PAPERS.values(), ids=lambda p: p.id)
def test_ppd_is_valid(paper, tmp_path):
    if not shutil.which("cupstestppd"):
        pytest.skip("cupstestppd not installed")
    path = tmp_path / "test.ppd"
    path.write_text(ppd.generate(paper))
    result = subprocess.run(["cupstestppd", "-W", "filters", str(path)], capture_output=True, text=True)
    assert "FAIL" not in result.stdout, result.stdout


def test_ppd_choices_match_filter_tables():
    counts = {o.slot: len(o.choices) for o in ppd.OPTIONS}
    assert counts[ppd.SLOT_DITHER] == len(ppd.DITHER_CHOICES)
    assert counts[ppd.SLOT_FEED] == len(ppd.FEED_MM)


# -------------------------------------------------------- uri + backend


def test_uris_round_trip(monkeypatch):
    monkeypatch.setattr(uri, "find_usb_printers", lambda: [USB])
    assert uri.uri_for(USB) == "inkless://usb/0483/5840"
    assert uri.printer_for(uri.uri_for(USB)) == USB
    found = uri.printer_for(uri.uri_for(BT))
    assert (found.address, found.name) == (BT.address, BT.name)
    assert " " not in uri.uri_for(BT)


def test_uri_errors(monkeypatch):
    monkeypatch.setattr(uri, "find_usb_printers", lambda: [])
    with pytest.raises(PrinterError):
        uri.printer_for("inkless://usb/0483/5840")
    for bad in ("inkless://usb/zz", "inkless://bluetooth/1234", "ipp://x/y"):
        with pytest.raises(ValueError):
            uri.printer_for(bad)


class FakePrinter:
    def __init__(self, statuses, fail_open=0):
        self.statuses, self.fail_open, self.sent = list(statuses), fail_open, b""

    def open(self):
        if self.fail_open:
            self.fail_open -= 1
            raise PrinterError("unreachable")

    def close(self):
        pass

    def query_status(self):
        return self.statuses.pop(0)

    def write(self, data):
        self.sent += data


@pytest.fixture
def printer(monkeypatch):
    def install(fake):
        monkeypatch.setattr(backend, "open_transport", lambda info: fake)
        monkeypatch.setattr(backend, "RETRY_SECONDS", 0)
        return fake
    return install


def test_backend_waits_for_the_printer(printer, capsys):
    fake = printer(FakePrinter([PrinterStatus(paper_out=True), PrinterStatus()], fail_open=2))
    assert backend.send_job(uri.uri_for(BT), b"data") == backend.OK
    assert fake.sent == b"data"
    err = capsys.readouterr().err
    assert "+offline-report" in err and "+media-empty-error" in err and "-media-empty-error" in err


def test_backend_stops_on_nonsense_uri(printer):
    assert backend.send_job("inkless://nowhere", b"data") == backend.STOP


def test_device_list(monkeypatch, capsys):
    monkeypatch.setattr(backend, "find_usb_printers", lambda: [USB])
    monkeypatch.setattr(backend, "find_bluetooth_printers", lambda: [BT])
    assert backend.main(["inkless"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2
    assert all(line.startswith("direct inkless://") and line.count('"') == 8 for line in lines)


# --------------------------------------------------------- system queues


def test_queue_names():
    assert system.queue_name("MIAOBAO 58Printer") == "MIAOBAO-58Printer"
    assert system.queue_name("-x / #") == "x"
    assert system.queue_name("你好") == "Inkless"


def test_parse_queues_ignores_other_printers():
    text = "device for L3250: usb://EPSON/L3250\ndevice for MP583: inkless://usb/0483/5840\n"
    assert system.parse_queues(text) == {"MP583": "inkless://usb/0483/5840"}


@pytest.fixture
def lpadmin_calls(monkeypatch):
    calls = []
    monkeypatch.setattr(system, "_lpadmin", calls.append)
    monkeypatch.setattr(system, "queues", lambda: {"MP583": "inkless://usb/0483/5840"})
    monkeypatch.setattr(system.service, "active", lambda unit: False)
    return calls


def test_only_our_own_queues_can_be_removed(lpadmin_calls):
    with pytest.raises(PrinterError):
        system.remove_printer("OfficePrinter")
    assert lpadmin_calls == []
    system.remove_printer("MP583")
    assert lpadmin_calls == [["-x", "MP583"]]


def test_add_printer_needs_the_driver(monkeypatch, lpadmin_calls):
    monkeypatch.setattr(system, "driver_installed", lambda: False)
    with pytest.raises(PrinterError, match="driver isn't installed"):
        system.add_printer(USB, "58mm")
    assert lpadmin_calls == []


def test_adding_again_updates_the_same_queue(monkeypatch, lpadmin_calls):
    monkeypatch.setattr(system, "driver_installed", lambda: True)
    monkeypatch.setattr(system, "ppd_path", lambda paper: "/x/inkless-58mm.ppd")
    assert system.add_printer(USB, "58mm") == "MP583"
    assert lpadmin_calls[0][:5] == ["-p", "MP583", "-E", "-v", "inkless://usb/0483/5840"]
