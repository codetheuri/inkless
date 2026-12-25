import ctypes
import ctypes.util
import http.client
import io
import json
import os
import shutil
import struct
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from inkless.core import service
from inkless.core.transport import PrinterError, PrinterInfo
from inkless.driver.raster import RasterError, read_pages
from inkless.ipp import discovery, sharing
from inkless.ipp import protocol as ipp
from inkless.ipp.protocol import attr
from test_ipp import Client, page, printed_rows, raster

INFO = PrinterInfo("bluetooth", "00:11:22:33:44:55", "Till")
SHARE = sharing.Share("inkless://bluetooth/00-11-22-33-44-55", "Till", "58mm")


def apple(*pages, bits=8, space=0):
    """Apple raster, compressed the plain way."""
    out = bytearray(b"UNIRAST\0" + struct.pack(">I", len(pages)))
    size = bits // 8
    for image in pages:
        out += bytes([bits, space, 1, 4]) + bytes(8)
        out += struct.pack(">3I", image.width, image.height, 203) + bytes(8)
        for y in range(image.height):
            row = image.crop((0, y, image.width, y + 1)).tobytes()
            out.append(0)
            for start in range(0, len(row), size):
                out += b"\0" + row[start:start + size]
    return bytes(out)


class SharedClient(Client):
    def __init__(self, server, host="127.0.0.1"):
        super().__init__(server)
        self.host = f"{host}:{self.port}"
        self.uri = f"ipp://{self.host}{sharing.PATH}"

    def post(self, body, chunked=False, **headers):
        return super().post(body, chunked, **{"Host": self.host, **headers})


@pytest.fixture
def server(device):
    server = sharing.SharedServer(sharing.SharedPrinter(SHARE), 0)
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def client(server):
    return SharedClient(server)


# ------------------------------------------------------------ Apple raster


def test_reads_apple_raster():
    gray, color = page(), page().convert("RGB")
    first, second = read_pages(io.BytesIO(apple(gray, gray)))
    assert first.image.tobytes() == second.image.tobytes() == gray.tobytes()
    (only,) = read_pages(io.BytesIO(apple(color, bits=24, space=1)))
    assert only.image.tobytes() == color.convert("L").tobytes()


def test_broken_apple_raster_is_refused():
    whole = apple(page())
    for broken in (whole[:9], whole[:30], whole[:500], b"UNIRXXX\0" + whole[8:],
                   apple(page(), bits=32, space=6),
                   whole[:24] + struct.pack(">2I", 90_000, 90_000) + whole[32:]):
        with pytest.raises(RasterError):
            list(read_pages(io.BytesIO(broken)))


@pytest.mark.parametrize("mode, bits, space", [("L", 8, 18), ("RGB", 24, 19)])
def test_reads_what_cups_writes(tmp_path, mode, bits, space):
    """An independent check: libcups knows the format too."""
    name = ctypes.util.find_library("cupsimage")
    if not name:
        pytest.skip("libcupsimage isn't installed")
    lib = ctypes.CDLL(name)
    lib.cupsRasterOpen.restype = ctypes.c_void_p
    lib.cupsRasterWriteHeader2.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    lib.cupsRasterWritePixels.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint]
    lib.cupsRasterClose.argtypes = [ctypes.c_void_p]
    noise = Image.effect_noise((464, 60), 90)
    noise.paste(255, (0, 20, 464, 40))
    image = Image.merge("RGB", (noise, page(60), noise)) if mode == "RGB" else noise
    header = bytearray(1796)
    struct.pack_into("2I", header, 276, 203, 203)
    struct.pack_into("2I", header, 372, image.width, image.height)
    struct.pack_into("4I", header, 384, 8, bits, image.width * bits // 8, 0)
    struct.pack_into("I", header, 400, space)
    struct.pack_into("I", header, 420, bits // 8)
    path = tmp_path / "page.urf"
    with open(path, "wb") as fh:
        out = lib.cupsRasterOpen(fh.fileno(), 4)  # CUPS_RASTER_WRITE_APPLE
        assert lib.cupsRasterWriteHeader2(out, bytes(header))
        data = image.tobytes()
        assert lib.cupsRasterWritePixels(out, data, len(data)) == len(data)
        lib.cupsRasterClose(out)
    assert path.read_bytes().startswith(b"UNIRAST\0")
    with open(path, "rb") as fh:
        (result,) = read_pages(fh)
    assert result.image.tobytes() == image.convert("L").tobytes()


# --------------------------------------------------------------- printing


@pytest.mark.parametrize("make, kind", [(raster, "image/pwg-raster"), (apple, "image/urf")])
def test_prints_from_phones(client, device, make, kind):
    client.wait(client.print(make(page()), kind), 9)
    rows = printed_rows(device.received[0])
    assert len(rows) == 30 and rows[0].index(b"\xff") == (200 - 40) // 8


def test_large_pages_lose_their_margins_not_their_text(client, device):
    first, second = Image.new("L", (1654, 400), 255), Image.new("L", (1654, 400), 255)
    ImageDraw.Draw(first).rectangle([200, 50, 1351, 349], fill=0)
    ImageDraw.Draw(second).rectangle([200, 50, 500, 349], fill=0)
    client.wait(client.print(apple(first, second), "image/urf"), 9)
    rows = printed_rows(device.received[0])
    # 1152 dots of ink become 384. The second page keeps the scale of the first.
    assert 200 <= len(rows) <= 204  # smooth edges may add a row
    assert rows[50] == b"\xff" * 48
    assert rows[150].startswith(b"\xff" * 12) and rows[150].endswith(b"\0" * 34)


def test_a_phone_sized_page_isnt_scaled(client, device):
    card = Image.new("L", (432, 100), 255)  # 54 mm
    ImageDraw.Draw(card).rectangle([40, 10, 391, 59], fill=0)
    client.wait(client.print(raster(card)), 9)
    rows = printed_rows(device.received[0])
    assert len(rows) == 50 and sum(byte.bit_count() for byte in rows[20]) == 352


def test_limits(client, device):
    copies = [attr("copies", ipp.INTEGER, 6)]
    assert client.print(raster(page()), job=copies).code == 0x040B
    endless = Image.new("L", (384, sharing.MAX_JOB_MM * 8 + 500), 0)
    answer = client.print(raster(endless))
    assert answer.code == 0x0411
    device.error = "Switched off."
    codes = [client.print(raster(page())).code for _ in range(12)]
    assert codes.count(0) == 10 and codes[-1] == 0x0507


# ------------------------------------------------------- what phones look at


def test_android_finds_a_paper_size(client):
    """Follows ipphelper.c in Android's BuiltInPrintService."""
    known = {"na_letter_8.5x11in": (21590, 27940), "na_index-4x6_4x6in": (10160, 15240),
             "iso_a4_210x297mm": (21000, 29700), "om_card_54x86mm": (5400, 8600)}
    values = client.describe("media-col-ready", "media-supported", "document-format-supported")
    fits = set()
    for col in values["media-col-ready"]:
        col = {a.name: a.values[0] for a in col}
        size = {a.name: a.values[0] for a in col["media-size"]}
        width, length = size["x-dimension"], size["y-dimension"]
        if isinstance(length, tuple) and "roll" in col["media-source"]:
            fits |= {n for n, (w, h) in known.items() if w <= width and length[0] <= h <= length[1]}
    assert fits & set(values["media-supported"]) == {"om_card_54x86mm"}
    assert "image/pwg-raster" in values["document-format-supported"]


def test_what_it_says_about_itself(server):
    client = SharedClient(server, "till.local.")
    values = client.describe()
    assert values["printer-uri-supported"] == [f"ipp://till.local:{client.port}/ipp/print"]
    assert values["printer-info"][0].startswith("Till @ ")
    assert "00-11" not in repr(values), "the Bluetooth address is nobody's business"
    assert "image/urf" in values["document-format-supported"]
    txt = sharing.SharedPrinter(SHARE).announcement()
    assert txt["URF"].split(",") == values["urf-supported"]
    assert "urn:uuid:" + txt["UUID"] == values["printer-uuid"][0]
    assert txt["rp"] == "ipp/print"
    assert all(len(f"{k}={v}") < 256 for k, v in txt.items())


@pytest.mark.skipif(not shutil.which("ipptool"), reason="ipptool not installed")
def test_official_conformance_suite(client, tmp_path):
    picture = tmp_path / "test.jpg"
    Image.new("L", (384, 100), 128).save(picture)
    result = subprocess.run(["ipptool", "-V", "2.0", "-tf", str(picture), client.uri,
                             "ipp-2.0.test"], capture_output=True, text=True, timeout=60)
    assert "[FAIL]" not in result.stdout and "[PASS]" in result.stdout, result.stdout


# ---------------------------------------------------------------- security


@pytest.mark.parametrize("host", ["192.168.1.7", "till", "till.local", "TILL.local."])
def test_names_it_answers_to(client, host):
    body = ipp.encode(ipp.Message(0x0B, 1, []))
    assert client.post(body, Host=f"{host}:{client.port}")[0].status == 200


@pytest.mark.parametrize("host", ["evil.example", "8.8.8.8", "a.b.local", "", "x/y.local", "[::1]"])
def test_names_it_doesnt(client, host):
    body = ipp.encode(ipp.Message(0x0B, 1, []))
    assert client.post(body, Host=f"{host}:{client.port}")[0].status == 403


def test_no_websites(client):
    body = ipp.encode(ipp.Message(0x0B, 1, []))
    assert client.post(body, Origin="http://192.168.1.7")[0].status == 403
    assert client.post(body, Content_Type="text/plain")[0].status == 400


@pytest.mark.parametrize("address, welcome", [
    ("192.168.1.7", True), ("10.0.0.3", True), ("172.20.0.2", True), ("169.254.3.4", True),
    ("8.8.8.8", False), ("100.64.1.2", False),
])
def test_only_the_local_network(server, address, welcome):
    assert server.verify_request(None, (address, 5)) is welcome


def test_other_printers_stay_private(client):
    path = "/ipp/print/58mm/usb/0483/5840"
    assert client(0x0B, uri=f"ipp://{client.host}{path}").code == 0x0406


def test_prints_of_others_are_private(client, server, device):
    device.error = "Switched off."
    client.print(raster(page()))
    someone = server._printer.create("Diary", "sam", "192.168.1.9", 1, None)
    mine = client(0x0A, attr("which-jobs", ipp.KEYWORD, "all"))
    assert [a.values for g in mine.groups if g[0] == ipp.JOB for a in g[1]
            if a.name == "job-id"] == [[1]]
    number = attr("job-id", ipp.INTEGER, someone.id)
    assert client(0x09, number).code == client(0x08, number).code == 0x0406
    assert not someone.over


def test_one_device_cant_take_every_connection(server):
    held = []
    for _ in range(sharing.MAX_CONNECTIONS_PER_CLIENT):
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        connection.connect()
        held.append(connection)
    for _ in range(100):
        if server._connections["127.0.0.1"] == len(held):
            break
        time.sleep(0.02)
    extra = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    with pytest.raises((http.client.HTTPException, ConnectionError)):
        extra.request("GET", "/ipp/print")
        extra.getresponse()
    for connection in held:
        connection.close()
    for _ in range(100):
        if not server._connections:
            break
        time.sleep(0.02)
    assert not server._connections


# ---------------------------------------------------------------- settings


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    return tmp_path / "inkless" / "share.json"


@pytest.fixture
def systemd(monkeypatch, home):
    """A pretend systemd, so tests never touch the real one."""
    fake = SimpleNamespace(calls=[], installed=True)

    def enable(unit):
        if not fake.installed:
            raise PrinterError("not installed")
        fake.calls.append(("enable", unit))

    monkeypatch.setattr(service, "installed", lambda unit: fake.installed)
    monkeypatch.setattr(service, "enable", enable)
    for name in ("restart", "disable"):
        monkeypatch.setattr(service, name, lambda unit, name=name: fake.calls.append((name, unit)))
    return fake


def test_turning_on_and_off(systemd):
    assert sharing.load() is None
    assert sharing.turn_on(INFO, "58mm") == SHARE == sharing.load()
    assert sharing.is_shared(SHARE, INFO, "58mm")
    assert not sharing.is_shared(SHARE, INFO, "80mm")
    sharing.turn_off()
    assert systemd.calls == [(c, service.SHARE) for c in ("enable", "restart", "disable")]


def test_nothing_is_saved_without_the_service(systemd, home):
    systemd.installed = False
    with pytest.raises(PrinterError):
        sharing.turn_on(INFO, "58mm")
    assert not home.exists()


@pytest.mark.parametrize("stored", [
    "", "[]", "{}", '{"device": "file:///etc/passwd", "name": "x", "paper": "58mm"}',
    json.dumps({"device": SHARE.device, "name": "x", "paper": "A4"}),
])
def test_damaged_settings(home, stored):
    os.makedirs(home.parent)
    home.write_text(stored)
    assert sharing.load() is None


def test_an_unplugged_usb_printer_stays_shared(home, monkeypatch):
    monkeypatch.setattr("inkless.driver.uri.find_usb_printers", lambda: [])
    os.makedirs(home.parent)
    home.write_text('{"device": "inkless://usb/0483/5840", "name": "x", "paper": "80mm"}')
    assert sharing.load().paper == "80mm"


def test_long_names_fit_dns():
    title = sharing.Share(SHARE.device, "é" * 60, "58mm").title
    assert len(title.encode()) <= 63


# --------------------------------------------------------------- discovery


class FakeAvahi(discovery.Announcer):
    """Stands in for D-Bus; the names in ``taken`` are used by others."""

    def __init__(self, taken=()):
        super().__init__("Till", 4657, {"rp": "ipp/print"})
        self.taken, self.calls = set(taken), []

    def _listen(self, *_args):
        pass

    def _call(self, path, interface, method, signature="()", *args):
        from gi.repository import Gio, GLib

        self.calls.append((method, args))
        if method == "EntryGroupNew":
            return ("/group/1",)
        if method == "GetAlternativeServiceName":
            return (args[0] + " #2",)
        if method == "AddService" and args[3] in self.taken:
            raise GLib.Error.new_literal(Gio.io_error_quark(),
                                         "org.freedesktop.Avahi.CollisionError: taken", 0)
        return ()


def test_announces_for_phones():
    avahi = FakeAvahi()
    avahi._publish()
    (added,) = [args for method, args in avahi.calls if method == "AddService"]
    assert added[3:5] == ("Till", "_ipp._tcp") and added[7:] == (4657, [b"rp=ipp/print"])
    subtypes = [args[-1] for method, args in avahi.calls if method == "AddServiceSubtype"]
    assert "_universal._sub._ipp._tcp" in subtypes
    assert avahi.calls[-1][0] == "Commit"


def test_picks_another_name_if_its_taken():
    avahi = FakeAvahi(taken=["Till"])
    avahi._publish()
    assert avahi.name == "Till #2" and avahi.calls[-1][0] == "Commit"
    avahi._group_changed(discovery._GROUP_COLLISION)
    assert avahi.name == "Till #2 #2"
