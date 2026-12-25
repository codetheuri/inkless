import base64
import http.client
import io
import json
import threading
import time

import pytest
from PIL import Image

from inkless.core.document import BLOCK_TYPES
from inkless.core.transport import PrinterError, PrinterInfo
from inkless.web import jobs, prompt, server, sites
from inkless.web.requests import MAX_BLOCKS, BadRequest, parse

SITE = "https://shop.example"
HELLO = {"blocks": [{"type": "text", "text": "Hello"}]}


class Web:
    """A running server with a pretend printer and a pretend user."""

    def __init__(self, monkeypatch):
        self.asked, self.answer = [], True
        self.printed, self.error, self.hold = [], None, None
        printer = PrinterInfo("bluetooth", "00:11:22:33:44:55", "Till")
        self.printer = printer
        monkeypatch.setattr(jobs, "list_printers", lambda config: [printer])
        monkeypatch.setattr(jobs, "default_printer", lambda config, printers: printer)
        monkeypatch.setattr(jobs, "deliver", self.deliver)
        monkeypatch.setattr(server, "list_printers", lambda config: [printer])
        monkeypatch.setattr(server, "default_printer", lambda config, printers: printer)
        monkeypatch.setattr(server, "query_status", lambda printer: None)
        self.server = server.InklessServer(0, ask=self.ask)
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def ask(self, origin):
        self.asked.append(origin)
        return self.answer

    def deliver(self, job):
        if self.hold:
            self.hold.wait(10)
        if self.error:
            raise PrinterError(self.error)
        self.printed.append(job)

    def request(self, method, path, body=None, origin=None, **headers):
        headers = {k.replace("_", "-"): v for k, v in headers.items()}
        if origin is not None:
            headers["Origin"] = origin
        if body is not None and not isinstance(body, bytes):
            body = json.dumps(body).encode()
            headers.setdefault("Content-Type", "application/json")
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        data = response.read()
        connection.close()
        if response.getheader("Content-Type", "").startswith("application/json"):
            data = json.loads(data)
        return response, data

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, body, **kw):
        return self.request("POST", path, body, **kw)


@pytest.fixture
def web(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    web = Web(monkeypatch)
    yield web
    web.server.shutdown()
    web.server.server_close()


# ------------------------------------------------------------ who may print

def test_local_programs_print_without_asking(web):
    response, job = web.post("/v1/print", {**HELLO, "wait": True})
    assert (response.status, job["state"], job["printer"]) == (200, "done", "Till")
    assert web.printed[0].copies == 1
    assert web.asked == []


def test_unknown_websites_can_do_nothing(web):
    for method, path, body in (("GET", "/v1/status", None), ("GET", "/v1/printers", None),
                               ("POST", "/v1/print", HELLO), ("POST", "/v1/preview", HELLO)):
        response, data = web.request(method, path, body, origin=SITE)
        assert (response.status, data["error"]["code"]) == (403, "not_allowed"), path
        assert response.getheader("Access-Control-Allow-Origin") is None
    assert web.printed == [] and web.asked == []


def test_website_can_print_after_the_user_allows_it(web):
    response, data = web.post("/v1/connect", {}, origin=SITE)
    assert response.status == 200 and data["allowed"]
    assert response.getheader("Access-Control-Allow-Origin") == SITE
    assert web.asked == [SITE] and sites.allowed() == [SITE]

    response, _ = web.post("/v1/print", {**HELLO, "wait": True}, origin=SITE)
    assert response.status == 200 and len(web.printed) == 1
    web.post("/v1/connect", {}, origin=SITE)
    assert web.asked == [SITE], "asked only once"
    assert web.get("/v1/status", origin="https://other.example")[0].status == 403


def test_a_refusal_is_remembered_for_a_while(web):
    web.answer = False
    for _ in range(3):
        response, data = web.post("/v1/connect", {}, origin=SITE)
        assert (response.status, data["error"]["code"]) == (403, "not_allowed")
        assert response.getheader("Access-Control-Allow-Origin") == SITE, "the site may read why"
    assert web.asked == [SITE] and sites.allowed() == []


def test_removed_websites_stop_at_once(web):
    sites.allow(SITE)
    assert web.get("/v1/status", origin=SITE)[0].status == 200
    sites.remove(SITE)
    assert web.get("/v1/status", origin=SITE)[0].status == 403


@pytest.mark.parametrize("origin", ["null", "", "file://", "https://shop.example/", "HTTPS://A.B"])
def test_odd_origins_are_refused(web, origin):
    assert web.post("/v1/connect", {}, origin=origin)[0].status == 403
    assert web.post("/v1/print", HELLO, origin=origin)[0].status == 403
    assert web.asked == []


def test_dns_rebinding_is_refused(web):
    response, data = web.post("/v1/print", HELLO, Host=f"evil.example:{web.port}")
    assert (response.status, data["error"]["code"]) == (403, "bad_host")


def test_cross_site_requests_without_an_origin_are_refused(web):
    for path in ("/v1/status", "/inkless.js", "/"):
        assert web.get(path, Sec_Fetch_Site="cross-site")[0].status == 403


def test_forms_cannot_print(web):
    body = json.dumps(HELLO).encode()
    for content_type in ("text/plain", "application/x-www-form-urlencoded"):
        assert web.post("/v1/print", body, Content_Type=content_type)[0].status == 415
    assert web.printed == []


def test_preflight(web):
    def ask_first(path):
        return web.request("OPTIONS", path, origin=SITE, Access_Control_Request_Method="POST",
                           Access_Control_Request_Private_Network="true")[0]

    assert ask_first("/v1/print").status == 403
    response = ask_first("/v1/connect")
    assert response.status == 204
    assert response.getheader("Access-Control-Allow-Origin") == SITE
    assert response.getheader("Access-Control-Allow-Private-Network") == "true"
    sites.allow(SITE)
    assert ask_first("/v1/print").status == 204


def test_only_listens_on_this_computer(web):
    assert web.server.server_address[0] == "127.0.0.1"


# ----------------------------------------------------------------- printing

def test_print_answers_at_once_and_the_job_can_be_followed(web):
    web.hold = threading.Event()
    response, job = web.post("/v1/print", {**HELLO, "copies": 2})
    assert response.status == 202 and job["state"] in ("queued", "printing")
    web.hold.set()
    for _ in range(100):
        job = web.get(f"/v1/jobs/{job['id']}")[1]
        if job["state"] == "done":
            break
        time.sleep(0.02)
    assert job["state"] == "done" and web.printed[0].copies == 2
    assert web.get("/v1/jobs/nope")[0].status == 404


def test_printer_problems_are_reported(web):
    web.error = "Till: Out of paper."
    response, job = web.post("/v1/print", {**HELLO, "wait": True})
    assert (response.status, job["state"], job["error"]) == (502, "failed", web.error)


def test_too_many_waiting_prints(web, monkeypatch):
    web.hold = threading.Event()
    codes = [web.post("/v1/print", HELLO)[0].status for _ in range(jobs.MAX_WAITING + 2)]
    assert codes[0] == 202 and codes[-1] == 503
    web.hold.set()


def test_unknown_printer_is_refused(web):
    response, data = web.post("/v1/print", {**HELLO, "printer": "/dev/sda"})
    assert response.status == 503 and "/dev/sda" in data["error"]["message"]


def test_preview_is_a_picture_of_the_print(web):
    response, data = web.post("/v1/preview", {**HELLO, "paper": "80mm"})
    assert response.getheader("Content-Type") == "image/png"
    assert Image.open(io.BytesIO(data)).width == 576
    assert web.printed == []


def test_barcodes(web):
    def preview(data):
        return web.post("/v1/preview", {"blocks": [
            {"type": "barcode", "format": "ean13", "data": data}]})

    assert preview("4006381333931")[0].status == 200
    response, data = preview("4006381333932")
    assert response.status == 400 and "should end in 1" in data["error"]["message"]


def test_many_previews_at_once(web):
    results = []
    threads = [threading.Thread(target=lambda: results.append(web.post("/v1/preview", HELLO)[1]))
               for _ in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(results) == 12 and len(set(results)) == 1


def test_printers_and_status(web):
    assert web.get("/v1/printers")[1] == {
        "printers": [{"name": "Till", "connection": "bluetooth", "default": True}]}
    status = web.get("/v1/status")[1]
    assert status["printer"] == "Till" and status["ready"] is True


def test_bad_requests(web):
    json_type = {"Content_Type": "application/json"}
    assert web.post("/v1/print", b"{", **json_type)[0].status == 400
    assert web.post("/v1/print", b"[" * 100_000, **json_type)[0].status == 400
    assert web.post("/v1/nope", {})[0].status == 404
    response, data = web.post("/v1/print", b"", Content_Length=str(server.MAX_BODY + 1),
                              **json_type)
    assert (response.status, data["error"]["code"]) == (413, "too_large")


def test_our_own_page(web):
    for path, kind in (("/", "text/html"), ("/inkless.js", "text/javascript"),
                       ("/playground.js", "text/javascript"), ("/style.css", "text/css")):
        response, _ = web.get(path)
        assert response.status == 200 and response.getheader("Content-Type").startswith(kind)
        assert "default-src 'self'" in response.getheader("Content-Security-Policy")
    own = f"http://127.0.0.1:{web.port}"
    assert web.post("/v1/preview", HELLO, origin=own)[0].status == 200
    assert web.get("/../config.json")[0].status == 404


# --------------------------------------------------------------- validation

def block(**fields):
    return {"blocks": [fields]}


@pytest.mark.parametrize("body, message", [
    ([], "JSON object"),
    ({}, "blocks"),
    ({"blocks": []}, "at least one"),
    ({"blocks": ["hi"]}, "blocks[0]"),
    ({"blocks": [HELLO["blocks"][0]] * (MAX_BLOCKS + 1)}, "At most"),
    ({**HELLO, "color": True}, "Unknown field"),
    ({**HELLO, "paper": "A4"}, "paper"),
    ({**HELLO, "copies": 0}, "copies"),
    ({**HELLO, "copies": 1.5}, "copies"),
    ({**HELLO, "copies": True}, "copies"),
    ({**HELLO, "cut": "yes"}, "cut"),
    ({**HELLO, "feed_mm": -1}, "feed_mm"),
    ({**HELLO, "printer": 5}, "printer"),
    (block(type="nope"), "type"),
    (block(type=["text"]), "type"),
    (block(type="text", text=5), "text"),
    (block(type="text", text="a", colour="red"), "colour"),
    (block(type="text", text="a", size=float("nan")), "size"),
    (block(type="text", text="a", size=10**6), "size"),
    (block(type="text", text="a", bold="yes"), "bold"),
    (block(type="text", text="a", align="up"), "align"),
    (block(type="text", text="a", align=[]), "align"),
    (block(type="text", text="a", uid="x"), "uid"),
    (block(type="text", text="a" * 20_001), "longer"),
    (block(type="text", text="\n" * 5000, size=200), "metres"),
    (block(type="barcode", data="1", format="qr"), "format"),
    (block(type="barcode", data="1" * 20_001), "longer"),
    (block(type="image", path="/etc/passwd"), "path"),
    (block(type="image"), "data"),
    (block(type="items", rows="abc"), "blocks[0]"),
])
def test_mistakes_are_explained(body, message):
    with pytest.raises(BadRequest) as info:
        parse(body, "58mm")
    assert message in str(info.value)


def test_every_number_has_a_limit():
    from dataclasses import fields

    from inkless.web.requests import RANGES
    for kind, cls in BLOCK_TYPES.items():
        for f in fields(cls):
            if isinstance(f.default, (int, float)) and not isinstance(f.default, bool):
                assert (kind, f.name) in RANGES


def test_broken_picture_is_a_bad_request():
    for data in ("not base64!", base64.b64encode(b"not a picture").decode()):
        with pytest.raises(BadRequest):
            parse(block(type="image", data=data), "58mm").render()


def test_very_tall_text_is_a_bad_request():
    with pytest.raises(BadRequest):
        parse(block(type="text", text="a " * 9000, size=240), "58mm").render()


# ------------------------------------------------------------ list of sites

@pytest.mark.parametrize("text, site", [
    ("shop.example", "https://shop.example"),
    ("https://Shop.Example:443/cart?x=1", "https://shop.example"),
    ("http://shop.example:8080", "http://shop.example:8080"),
    ("localhost:3000", "http://localhost:3000"),
])
def test_site_addresses(text, site):
    assert sites.normalize(text) == site


@pytest.mark.parametrize("text", ["", "ftp://a.b", "https://user@a.b", "https://a b", "a.b:99999"])
def test_not_site_addresses(text):
    with pytest.raises(ValueError):
        sites.normalize(text)


def test_question_finds_a_desktop_that_started_later(monkeypatch):
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)

    class Result:
        stdout = "HOME=/x\nDISPLAY=:7\nSECRET=1\n"

    monkeypatch.setattr(prompt.subprocess, "run", lambda *a, **k: Result)
    assert prompt.can_ask() and prompt._environment()["DISPLAY"] == ":7"
    assert "SECRET" not in prompt._environment()
