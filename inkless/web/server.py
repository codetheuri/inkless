"""The HTTP server. See the package docstring for the security model."""

from __future__ import annotations

import io
import json
import re
import sys
import threading
import time
import traceback
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources

from .. import __version__
from ..core import config as cfg
from ..core.printers import default_printer, list_printers
from ..core.transport import PrinterError, query_status
from . import DEFAULT_PORT, prompt, sites
from .jobs import Job, JobQueue, QueueFull, choose_printer, encode
from .requests import BadRequest, check_length, parse

MAX_BODY = 12 * 1024 * 1024
WAIT_SECONDS = 90
REFUSED_SECONDS = 600  # don't ask again right after "Don't Allow"

STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/playground.js": ("playground.js", "text/javascript; charset=utf-8"),
    "/inkless.js": ("inkless.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}


class HttpError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code = status, code


class InklessServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int = DEFAULT_PORT,
                 ask: Callable[[str], bool] | None = None) -> None:
        super().__init__(("127.0.0.1", port), Handler)
        self.hosts = {f"127.0.0.1:{self.server_port}", f"localhost:{self.server_port}"}
        self.origins = {f"http://{host}" for host in self.hosts}
        self.jobs = JobQueue()
        self._ask = ask
        self._ask_lock = threading.Lock()
        self._refused: dict[str, float] = {}

    def request_permission(self, origin: str) -> None:
        """Ask the user about a new website. Raises HttpError if refused."""
        if origin in sites.allowed():
            return
        denied = HttpError(403, "not_allowed", "The user didn't allow this website to print.")
        if time.monotonic() < self._refused.get(origin, 0):
            raise denied
        if self._ask is None and not prompt.can_ask():
            raise HttpError(403, "not_allowed",
                            f"Allow this website first by running: inkless web allow {origin}")
        # One question at a time, or a page could bury the screen in windows.
        if not self._ask_lock.acquire(blocking=False):
            raise HttpError(429, "busy", "Another website is waiting for the user's answer.")
        try:
            if not (self._ask or prompt.ask)(origin):
                self._refused[origin] = time.monotonic() + REFUSED_SECONDS
                raise denied
            sites.allow(origin)
        finally:
            self._ask_lock.release()

    def handle_error(self, request, client_address) -> None:
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    server: InklessServer
    protocol_version = "HTTP/1.1"
    server_version = f"Inkless/{__version__}"
    sys_version = ""
    timeout = 30

    # ---------------------------------------------------------- plumbing

    def log_message(self, format, *args) -> None:
        print(f"{self.log_date_time_string()} {self.headers.get('Origin', '-')} {format % args}"
              if getattr(self, "headers", None) else format % args, file=sys.stderr, flush=True)

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' blob:; frame-ancestors 'none'")
        self._send_cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, data: dict) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False).encode() + b"\n",
                   "application/json; charset=utf-8")

    def _send_cors(self) -> None:
        self.send_header("Vary", "Origin")
        if self.cors_origin:
            self.send_header("Access-Control-Allow-Origin", self.cors_origin)

    def _handle(self, action: Callable[[], None]) -> None:
        self.cors_origin: str | None = None
        try:
            if self.headers.get("Host", "").lower() not in self.server.hosts:
                raise HttpError(403, "bad_host", "Use http://127.0.0.1 to reach Inkless.")
            action()
        except HttpError as exc:
            self.close_connection = True  # the request body may be unread
            self._json(exc.status, {"error": {"code": exc.code, "message": str(exc)}})
        except BadRequest as exc:
            self._json(400, {"error": {"code": "bad_request", "message": str(exc)}})
        except PrinterError as exc:
            self._json(503, {"error": {"code": "printer", "message": str(exc)}})
        except (ConnectionError, TimeoutError):
            raise
        except Exception:
            traceback.print_exc()
            self.close_connection = True
            self._json(500, {"error": {"code": "internal", "message": "Inkless had a problem."}})

    def _web_origin(self) -> str | None:
        """The website making this request; None for our own page and for
        programs that aren't browsers."""
        origin = self.headers.get("Origin")
        if origin in self.server.origins:
            return None
        if origin is None:
            # Browsers leave out Origin on simple cross-site GETs (an <img>,
            # say) but do tell us about them here.
            if self.headers.get("Sec-Fetch-Site", "none") in ("none", "same-origin"):
                return None
            raise HttpError(403, "not_allowed", "Cross-site requests must send an Origin.")
        try:
            if sites.normalize(origin) == origin:
                return origin
        except ValueError:
            pass
        raise HttpError(403, "not_allowed",
                        "Pages opened from a file can't print. Serve the page over http.")

    def _authorize(self) -> None:
        origin = self._web_origin()
        if origin is None:
            return
        if origin not in sites.allowed():
            raise HttpError(403, "not_allowed", "This website isn't allowed to print yet.")
        self.cors_origin = origin

    def _read_json(self):
        content_type = self.headers.get("Content-Type", "").partition(";")[0].strip().lower()
        if content_type != "application/json":
            raise HttpError(415, "bad_request", "Send Content-Type: application/json.")
        length = self.headers.get("Content-Length", "")
        if not re.fullmatch(r"\d{1,12}", length) or self.headers.get("Transfer-Encoding"):
            raise HttpError(411, "bad_request", "Send a Content-Length header.")
        if int(length) > MAX_BODY:
            raise HttpError(413, "too_large", f"At most {MAX_BODY // 1024 // 1024} MB per print.")
        body = self.rfile.read(int(length))
        if len(body) < int(length):
            raise HttpError(400, "bad_request", "The request was cut short.")
        try:
            return json.loads(body)
        except (ValueError, RecursionError):
            raise BadRequest("The request isn't valid JSON.") from None

    # ----------------------------------------------------------- methods

    def do_GET(self) -> None:
        self._handle(self._get)

    do_HEAD = do_GET

    def do_POST(self) -> None:
        self._handle(self._post)

    def do_OPTIONS(self) -> None:
        self._handle(self._preflight)

    def _preflight(self) -> None:
        # Any website may ask for permission; everything else needs it.
        if self.path == "/v1/connect":
            self.cors_origin = self._web_origin()
        else:
            self._authorize()
        self.send_response(204)
        self._send_cors()
        self.send_header("Access-Control-Allow-Methods", "GET, POST")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Max-Age", "600")
        if self.headers.get("Access-Control-Request-Private-Network") == "true":
            self.send_header("Access-Control-Allow-Private-Network", "true")
        self.end_headers()

    def _get(self) -> None:
        if self.path in STATIC:
            if self._web_origin() is not None:
                raise HttpError(403, "not_allowed", "Copy inkless.js to your own website.")
            name, content_type = STATIC[self.path]
            body = resources.files("inkless.data").joinpath("web", name).read_bytes()
            self._send(200, body, content_type)
            return
        self._authorize()
        if self.path == "/v1/status":
            self._json(200, self._status())
        elif self.path == "/v1/printers":
            config = cfg.load()
            printers = list_printers(config)
            default = default_printer(config, printers)
            self._json(200, {"printers": [
                {"name": p.name, "connection": p.connection.lower(),
                 "default": default is not None and p.key == default.key} for p in printers
            ]})
        elif match := re.fullmatch(r"/v1/jobs/([\w-]{1,64})", self.path):
            job = self.server.jobs.get(match[1])
            if job is None:
                raise HttpError(404, "not_found", "There is no such print job.")
            self._json(200, job.to_dict())
        else:
            raise HttpError(404, "not_found", "Nothing here. See the page at / for help.")

    def _status(self) -> dict:
        printer = choose_printer(None)
        try:
            status = query_status(printer)
            ready, text = (status.ready, status.summary) if status else (True, "Connected")
        except PrinterError as exc:
            ready, text = False, str(exc)
        return {"version": __version__, "printer": printer.name, "ready": ready, "status": text,
                "paper": cfg.load()["paper"]}

    def _post(self) -> None:
        if self.path == "/v1/connect":
            origin = self._web_origin()
            self.cors_origin = origin
            self._read_json()
            if origin is not None:
                self.server.request_permission(origin)
            self._json(200, {"allowed": True, "version": __version__})
            return
        self._authorize()
        if self.path not in ("/v1/print", "/v1/preview"):
            raise HttpError(404, "not_found", "Nothing here. See the page at / for help.")
        request = parse(self._read_json(), cfg.load()["paper"])
        image = request.render()
        check_length(image)

        if self.path == "/v1/preview":
            buffer = io.BytesIO()
            image.convert("1").save(buffer, "PNG")
            self._send(200, buffer.getvalue(), "image/png")
            return

        printer = choose_printer(request.printer)
        job = Job(encode(image, printer, request.document.paper, request.cut, request.feed_mm),
                  printer, request.copies)
        try:
            self.server.jobs.add(job)
        except QueueFull:
            raise HttpError(503, "busy", "Too many prints are waiting.") from None
        if request.wait:
            job.finished.wait(WAIT_SECONDS)
            self._json({"done": 200, "failed": 502}.get(job.state, 202), job.to_dict())
        else:
            self._json(202, job.to_dict())


def serve(port: int = DEFAULT_PORT) -> int:
    try:
        server = InklessServer(port)
    except OSError as exc:
        print(f"inkless: can't use port {port}: {exc.strerror}. "
              "Is Inkless already running?", file=sys.stderr)
        return 1
    print(f"Inkless web API: http://127.0.0.1:{server.server_port}/  (Ctrl+C to stop)",
          file=sys.stderr, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
