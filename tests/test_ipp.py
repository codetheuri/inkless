import gzip
import http.client
import io
import shutil
import struct
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from inkless.core import service, system
from inkless.core.escpos import PrinterStatus
from inkless.core.transport import PrinterError, PrinterInfo
from inkless.ipp import printer as ipp_printer
from inkless.ipp import protocol as ipp
from inkless.ipp.protocol import attr
from inkless.ipp.server import IppServer

PATH = "/ipp/print/58mm/bluetooth/00-11-22-33-44-55"
RASTER = "image/pwg-raster"


def raster(*pages):
    """PWG raster, 8-bit gray, one repeat per line."""
    out = bytearray(b"RaS2")
    for page in pages:
        header = bytearray(1796)
        struct.pack_into(">2I", header, 372, page.width, page.height)
        struct.pack_into(">4I", header, 388, 8, page.width, 0, 18)
        out += header
        for y in range(page.height):
            row = page.crop((0, y, page.width, y + 1)).tobytes()
            out.append(0)
            for start in range(0, len(row), 128):
                part = row[start:start + 128]
                out += bytes([257 - len(part)]) + part if len(part) > 1 else b"\x00" + part
    return bytes(out)


def page(height=40, width=464):
    image = Image.new("L", (width, height), 255)
    ImageDraw.Draw(image).rectangle([200, 5, 260, height - 6], fill=0)
    return image


class FakeDevice:
    def __init__(self):
        self.received, self.error, self.status, self.opened = [], None, None, 0

    def open_transport(self, info):
        device = self

        class Transport:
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


class Client:
    def __init__(self, server):
        self.port = server.server_port
        self.uri = f"ipp://localhost:{self.port}{PATH}"

    def post(self, body, chunked=False, **headers):
        headers = {"Content-Type": "application/ipp", "Host": f"localhost:{self.port}",
                   **{k.replace("_", "-"): v for k, v in headers.items()}}
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        if chunked:
            body = iter([body[:7], body[7:1000], body[1000:]])
        connection.request("POST", PATH, body, headers, encode_chunked=chunked)
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response, data

    def __call__(self, operation, *attributes, job=(), document=b"", chunked=False, uri=None):
        groups = [(ipp.OPERATION, [
            attr("attributes-charset", ipp.CHARSET, "utf-8"),
            attr("attributes-natural-language", ipp.LANGUAGE, "en"),
            attr("printer-uri", ipp.URI, uri or self.uri),
            attr("requesting-user-name", ipp.NAME, "jane"), *attributes])]
        if job:
            groups.append((ipp.JOB, list(job)))
        body = ipp.encode(ipp.Message(operation, 7, groups)) + document
        response, data = self.post(body, chunked)
        assert response.status == 200
        answer = ipp.decode(io.BytesIO(data))
        assert answer.request_id == 7
        return answer

    def print(self, document, kind=RASTER, **kw):
        return self(0x02, attr("document-format", ipp.MIME, kind), document=document, **kw)

    def job(self, number):
        attributes = self(0x09, attr("job-id", ipp.INTEGER, number)).group(ipp.JOB)
        return {name: a.values[0] for name, a in attributes.items()}

    def wait(self, answer, *states):
        number = answer.group(ipp.JOB)["job-id"].values[0]
        for _ in range(200):
            job = self.job(number)
            if job["job-state"] in states:
                return job
            time.sleep(0.02)
        raise AssertionError(f"job stayed at {job}")

    def describe(self, *names):
        answer = self(0x0B, attr("requested-attributes", ipp.KEYWORD, *names or ("all",)))
        return {n: a.values for n, a in answer.group(ipp.PRINTER).items()}


@pytest.fixture
def client(device):
    server = IppServer(0)
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    yield Client(server)
    server.shutdown()
    server.server_close()


def printed_rows(data):
    """The black dots per row in ESC/POS output."""
    rows, i = [], 0
    while i < len(data):
        if data[i:i + 3] == b"\x1dv0":
            width, height = struct.unpack("<HH", data[i + 4:i + 8])
            for y in range(height):
                start = i + 8 + y * width
                rows.append(data[start:start + width])
            i += 8 + width * height
        else:
            i += {b"\x1b@": 2, b"\x1bJ": 3, b"\x1dV": 3}[data[i:i + 2]]
    return rows


# --------------------------------------------------------------- messages


def test_messages_survive_a_round_trip():
    size = [attr("x-dimension", ipp.INTEGER, 5800), attr("y-dimension", ipp.RANGE, (1, 9))]
    message = ipp.Message(0x0B, 1, [(ipp.OPERATION, [
        attr("a", ipp.KEYWORD, "one", "two"), attr("b", ipp.BOOLEAN, True),
        attr("c", ipp.RESOLUTION, (203, 203)),
        attr("d", ipp.BEGIN_COLLECTION, [attr("size", ipp.BEGIN_COLLECTION, size),
                                        attr("margins", ipp.INTEGER, 1, 2)]),
        attr("e", ipp.NO_VALUE, None)])])
    stream = io.BytesIO(ipp.encode(message) + b"document")
    assert ipp.decode(stream) == message
    assert stream.read() == b"document"


def test_damaged_messages_are_refused():
    whole = ipp.encode(ipp.Message(2, 1, [(1, [attr("a", ipp.INTEGER, 5)])]))
    for end in range(len(whole)):
        with pytest.raises(ipp.ProtocolError):
            ipp.decode(io.BytesIO(whole[:end]))
    nested = whole[:8] + b"\x01" + (b"\x34\x00\x01a\x00\x00" + b"\x4a\x00\x00\x00\x01b")
    nested += (b"\x34\x00\x00\x00\x00\x4a\x00\x00\x00\x01b") * 50
    with pytest.raises(ipp.ProtocolError):
        ipp.decode(io.BytesIO(nested))


# --------------------------------------------------------------- printing


def test_prints_the_middle_of_the_roll(client, device):
    job = client.wait(client.print(raster(page())), 9)
    assert job["job-state-reasons"] == "job-completed-successfully"
    rows = printed_rows(device.received[0])
    # The page is as wide as the roll; its margins aren't printed or scaled.
    assert len(rows) == 30 and all(len(row) == 48 for row in rows)
    assert rows[0].index(b"\xff") == (200 - 40) // 8


def test_documents_may_come_in_chunks_and_compressed(client, device):
    client.wait(client.print(raster(page()), chunked=True), 9)
    answer = client(0x02, attr("document-format", ipp.MIME, RASTER),
                    attr("compression", ipp.KEYWORD, "gzip"), document=gzip.compress(raster(page())))
    client.wait(answer, 9)
    assert device.received[0] == device.received[1]


@pytest.mark.parametrize("kind", ["JPEG", "PNG"])
def test_pictures_fill_the_paper(client, device, kind):
    file = io.BytesIO()
    Image.new("L", (100, 50), 0).save(file, kind)
    client.wait(client.print(file.getvalue(), f"image/{kind.lower()}"), 9)
    rows = printed_rows(device.received[0])
    assert len(rows) == 192 and rows[100] == b"\xff" * 48


def test_first_page_first(client):
    # "face-up" would make CUPS send the last page first.
    assert client.describe("output-bin-default") == {"output-bin-default": ["face-down"]}


def test_copies_and_cutting(client, device):
    job = [attr("copies", ipp.INTEGER, 2), attr("finishings", ipp.ENUM, 63)]
    client.wait(client.print(raster(page(), page()), job=job), 9)
    assert len(device.received) == 2 and device.received[0].count(b"\x1dV") == 1
    client.wait(client.print(raster(page(), page()), job=[attr("finishings", ipp.ENUM, 60)]), 9)
    assert device.received[2].count(b"\x1dV") == 2
    assert client.print(raster(page()), job=[attr("copies", ipp.INTEGER, 5000)]).code == 0x040B


def test_create_job_then_send_document(client, device):
    answer = client(0x05)
    number = attr("job-id", ipp.INTEGER, answer.group(ipp.JOB)["job-id"].values[0])
    assert client(0x06, number).code == 0x0400, "last-document is required"
    last = attr("last-document", ipp.BOOLEAN, True)
    assert client(0x06, number, last, document=raster(page())).code == 0
    client.wait(answer, 9)
    assert client(0x06, number, last, document=raster(page())).code == 0x0404


def test_waits_for_the_printer_and_says_why(client, device):
    device.error = "Couldn't reach it."
    answer = client.print(raster(page()))
    for _ in range(100):
        state = client.describe("printer-state", "printer-state-reasons")
        if state["printer-state"] == [5]:
            break
        time.sleep(0.02)
    assert state == {"printer-state": [5], "printer-state-reasons": ["offline-report"]}
    device.error, device.status = None, PrinterStatus(paper_out=True)
    for _ in range(100):
        if client.describe("printer-state-reasons") == {"printer-state-reasons": ["media-empty-error"]}:
            break
        time.sleep(0.02)
    else:
        raise AssertionError("out of paper wasn't reported")
    assert client.wait(answer, 5)["job-state-reasons"] == "printer-stopped"
    device.status = None
    client.wait(answer, 9)
    assert client.describe("printer-state") == {"printer-state": [3]}
    assert len(device.received) == 1


def test_waiting_jobs_can_be_canceled(client, device):
    device.error = "Switched off."
    first, second = client.print(raster(page())), client.print(raster(page()))
    for answer in (second, first):
        number = attr("job-id", ipp.INTEGER, answer.group(ipp.JOB)["job-id"].values[0])
        assert client(0x08, number).code == 0
        assert client.wait(answer, 7)["job-state-reasons"] == "job-canceled-by-user"
    assert client(0x0A).group(ipp.JOB) == {}
    device.error = None
    client.wait(client.print(raster(page())), 9)
    assert len(device.received) == 1


def test_broken_documents_are_reported(client, device):
    for document in (b"", b"%PDF-1.4", raster(page())[:3000], b"\xff\xd8\xff broken"):
        answer = client.print(document)
        if answer.code == 0:
            assert document == b""  # nothing to print isn't an error
        else:
            assert answer.code == 0x0411
    assert client.print(b"%PDF", "application/pdf").code == 0x040A
    assert all(printed_rows(d) == [] for d in device.received)


# ---------------------------------------------------------------- security


def test_only_local_programs(client):
    body = ipp.encode(ipp.Message(0x0B, 1, []))
    assert client.post(body, Host="evil.example:4656")[0].status == 403
    assert client.post(body, Origin="https://evil.example")[0].status == 403
    assert client.post(body, Content_Type="text/plain")[0].status == 400


@pytest.mark.parametrize("path", [
    "/ipp/print", "/ipp/print/58mm/usb/../../dev/sda", "/ipp/print/A4/usb/0483/5840",
    "/ipp/print/58mm/file/etc/passwd", "/ipp/print/58mm/bluetooth/00-11",
])
def test_unknown_printers(client, path):
    assert client(0x0B, uri=f"ipp://localhost:{client.port}{path}").code == 0x0406


def test_huge_pages_are_refused(client):
    header = bytearray(1796)
    struct.pack_into(">2I", header, 372, 90_000, 90_000)
    struct.pack_into(">4I", header, 388, 8, 90_000, 0, 18)
    assert client.print(b"RaS2" + bytes(header)).code == 0x0411


# --------------------------------------------------------------- standards


@pytest.mark.skipif(not shutil.which("ipptool"), reason="ipptool not installed")
def test_official_conformance_suite(client, tmp_path):
    picture = tmp_path / "test.jpg"
    Image.new("L", (384, 100), 128).save(picture)
    result = subprocess.run(["ipptool", "-V", "2.0", "-tf", str(picture), client.uri,
                             "ipp-2.0.test"], capture_output=True, text=True, timeout=60)
    assert "[FAIL]" not in result.stdout and "[PASS]" in result.stdout, result.stdout
    assert result.returncode == 0


# ----------------------------------------------------------- system queues


@pytest.fixture
def cups(monkeypatch):
    """A pretend CUPS and systemd, so tests never touch the real ones."""
    fake = SimpleNamespace(queues={}, calls=[], running=set())
    monkeypatch.setattr(system, "queues", lambda: fake.queues)
    monkeypatch.setattr(system, "_lpadmin", fake.calls.append)
    monkeypatch.setattr(system, "_wait_for_service", lambda: None)
    monkeypatch.setattr(service, "enable", fake.running.add)
    monkeypatch.setattr(service, "disable", fake.running.discard)
    monkeypatch.setattr(service, "active", lambda unit: unit in fake.running)
    return fake


def test_driverless_queues(cups):
    info = PrinterInfo("bluetooth", "00:11:22:33:44:55", "Till & co")
    uri = f"ipp://localhost:4656{PATH}"
    assert system.add_printer(info, "58mm", driverless=True) == "Till-co"
    assert cups.calls[0][:7] == ["-p", "Till-co", "-E", "-v", uri, "-m", "everywhere"]
    assert cups.running == {service.IPP}

    text = f"device for Till-co: {uri}\ndevice for Other: ipp://localhost:631/ipp/print\n"
    cups.queues = system.parse_queues(text)
    assert cups.queues == {"Till-co": uri}
    assert system.queue_for(info) == "Till-co"
    with pytest.raises(PrinterError):
        system.remove_printer("Other")


def test_service_stops_with_its_last_printer(cups):
    cups.running.add(service.IPP)
    cups.queues = {"A": f"ipp://localhost:4656{PATH}", "B": "inkless://usb/0483/5840"}
    system.remove_printer("B")
    assert cups.running == {service.IPP}, "still needed by A"
    cups.queues = {"B": "inkless://usb/0483/5840"}
    system.remove_printer("B")
    assert cups.running == set()
