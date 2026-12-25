"""The IPP server: HTTP on 127.0.0.1, for the local printing system."""

from __future__ import annotations

import io
import re
import sys
import threading
import traceback
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import BinaryIO

from .. import __version__
from ..driver.filter import PageOptions
from ..driver.raster import RasterError
from . import DEFAULT_PORT
from .printer import (
    ABORTED, AUTO, DITHERS, FINISHINGS, HELD, OPERATIONS, RASTER, Job, JobError, Printer,
    printer_id,
)
from .protocol import (
    CHARSET, JOB, LANGUAGE, OPERATION, PRINTER, TEXT, UNSUPPORTED, UNSUPPORTED_VALUE, Attribute,
    Group, Message, ProtocolError, attr, decode, encode,
)

OK = 0x0000
BAD_REQUEST, NOT_POSSIBLE, NOT_FOUND = 0x0400, 0x0404, 0x0406
FORMAT_UNSUPPORTED, VALUES_UNSUPPORTED = 0x040A, 0x040B
CHARSET_UNSUPPORTED, COMPRESSION_UNSUPPORTED, DOCUMENT_ERROR = 0x040D, 0x040F, 0x0411
OPERATION_UNSUPPORTED, VERSION_UNSUPPORTED, BUSY = 0x0501, 0x0503, 0x0507
INTERNAL = 0x0500

MAX_PRINTERS = 16


class IppError(Exception):
    def __init__(self, status: int, message: str, *unsupported: Attribute) -> None:
        super().__init__(message)
        self.status, self.unsupported = status, unsupported


class _Body(io.RawIOBase):
    """The request body, whether its length is known or it comes in chunks."""

    def __init__(self, stream: BinaryIO, length: int | None) -> None:
        self._stream, self._chunked = stream, length is None
        self._left = length or 0
        self._ended = not self._chunked and not self._left

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            return b"".join(iter(lambda: self.read(65536), b""))
        if self._ended or size == 0:
            return b""
        if self._chunked and not self._left:
            line = self._stream.readline(64).split(b";")[0].strip()
            if not re.fullmatch(rb"[0-9a-fA-F]{1,8}", line):
                raise ProtocolError("The request is malformed.")
            self._left = int(line, 16)
            if not self._left:
                while self._stream.readline(1024).strip():
                    pass  # trailers
                self._ended = True
                return b""
        data = self._stream.read(min(size, self._left))
        if not data:
            raise ProtocolError("The request was cut short.")
        self._left -= len(data)
        if not self._left:
            if self._chunked:
                self._stream.readline(8)
            else:
                self._ended = True
        return data


class _Gunzip(io.RawIOBase):
    def __init__(self, stream: BinaryIO) -> None:
        self._stream, self._zlib = stream, zlib.decompressobj(zlib.MAX_WBITS | 16)

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            return b"".join(iter(lambda: self.read(65536), b""))
        while not self._zlib.eof:
            source = self._zlib.unconsumed_tail or self._stream.read(65536)
            if not source:
                raise JobError("The compressed document was cut short.")
            try:
                data = self._zlib.decompress(source, size)
            except zlib.error:
                raise JobError("The compressed document is damaged.") from None
            if data:
                return data
        return b""


class IppServer(ThreadingHTTPServer):
    daemon_threads = True
    address = "127.0.0.1"
    audience = "for programs on this computer"
    handler: type[BaseHTTPRequestHandler] | None = None

    def __init__(self, port: int = DEFAULT_PORT) -> None:
        super().__init__((self.address, port), self.handler or Handler)
        self._printers: dict[str, Printer] = {}
        self._lock = threading.Lock()

    def answers_to(self, host: str) -> bool:
        """Whether ``host`` is a name for this server. A website that points
        its own name at us must not get through."""
        return host in ("127.0.0.1", "localhost")

    def host_for(self, host: str) -> str:
        """The name to use in addresses we hand out."""
        return "localhost"

    def printer(self, path: str) -> Printer | None:
        found = printer_id(path)
        if found is None:
            return None
        with self._lock:
            if path not in self._printers:
                if len(self._printers) >= MAX_PRINTERS:
                    return None
                self._printers[path] = Printer(*found, path)
            return self._printers[path]

    def handle_error(self, request, client_address) -> None:
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    server: IppServer
    protocol_version = "HTTP/1.1"
    server_version = f"Inkless/{__version__} IPP/2.0"
    sys_version = ""
    timeout = 120

    def log_request(self, code="-", size="-") -> None:
        pass  # the printing system asks for the status every few seconds

    def _send(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _allowed(self) -> bool:
        """No websites: they send an Origin, or another Host."""
        host, _, port = self.headers.get("Host", "").lower().rpartition(":")
        if port == str(self.server.server_port) and self.server.answers_to(host) \
                and "Origin" not in self.headers:
            self.host = self.server.host_for(host)
            return True
        self.close_connection = True
        self._send(403, "text/plain", f"This printer is {self.server.audience}.\n".encode())
        return False

    def do_GET(self) -> None:
        if not self._allowed():
            return
        path, _, last = self.path.rpartition("/")
        if last == "icon.png" and self.server.printer(path):
            icon = resources.files("inkless.data").joinpath("icon-128.png").read_bytes()
            self._send(200, "image/png", icon)
        elif self.server.printer(self.path):
            self._send(200, "text/plain", b"This is a receipt printer, connected by Inkless.\n")
        else:
            self._send(404, "text/plain", b"Not found\n")

    do_HEAD = do_GET

    def do_POST(self) -> None:
        if not self._allowed():
            return
        length = self.headers.get("Content-Length", "")
        chunked = self.headers.get("Transfer-Encoding", "").strip().lower() == "chunked"
        content_type = self.headers.get("Content-Type", "").partition(";")[0].strip().lower()
        if content_type != "application/ipp" or not (chunked or re.fullmatch(r"\d{1,12}", length)):
            self.close_connection = True
            self._send(400, "text/plain", b"Send an IPP request.\n")
            return
        body = _Body(self.rfile, None if chunked else int(length))
        try:
            request = decode(body)
        except ProtocolError as exc:
            self.close_connection = True
            self._send(400, "text/plain; charset=utf-8", f"{exc}\n".encode())
            return
        response = self._answer(request, body)
        try:
            while body.read(65536):  # what's left of a refused document
                pass
        except ProtocolError:
            self.close_connection = True
        self._send(200, "application/ipp", encode(response))

    # ---------------------------------------------------------------- IPP

    def _answer(self, request: Message, body: BinaryIO) -> Message:
        status, text, groups, unsupported = OK, "", [], ()
        try:
            groups = self._operate(request, body)
        except IppError as exc:
            status, text, unsupported = exc.status, str(exc), exc.unsupported
        except (JobError, RasterError, ProtocolError) as exc:
            status, text = DOCUMENT_ERROR, str(exc)
        except (ConnectionError, TimeoutError):
            raise
        except Exception:
            traceback.print_exc()
            status, text = INTERNAL, "Inkless had a problem."
        if status:
            print(f"IPP {OPERATIONS.get(request.code, request.code)}: {text}", file=sys.stderr,
                  flush=True)
        head = [attr("attributes-charset", CHARSET, "utf-8"),
                attr("attributes-natural-language", LANGUAGE, "en")]
        if text:
            head.append(attr("status-message", TEXT, text))
        if unsupported:
            groups = [(UNSUPPORTED, list(unsupported)), *groups]
        version = request.version if request.version in ((1, 1), (2, 0)) else \
            (1, 1) if request.version[0] == 1 else (2, 0)
        return Message(status, request.request_id, [(OPERATION, head), *groups], version)

    def _operate(self, request: Message, body: BinaryIO) -> list[Group]:
        if request.version[0] not in (1, 2):
            raise IppError(VERSION_UNSUPPORTED, "Use IPP 1.1 or 2.0.")
        if request.request_id < 1:
            raise IppError(BAD_REQUEST, "The request number must be above zero.")
        first = request.groups[0] if request.groups else (0, [])
        if first[0] != OPERATION or [a.name for a in first[1][:2]] != [
                "attributes-charset", "attributes-natural-language"]:
            raise IppError(BAD_REQUEST, "The request must start with its charset and language.")
        if str(first[1][0].values[0]).lower() not in ("utf-8", "us-ascii"):
            raise IppError(CHARSET_UNSUPPORTED, "Use UTF-8.", first[1][0])
        if request.code not in OPERATIONS:
            raise IppError(OPERATION_UNSUPPORTED, "This printer can't do that.")

        self.operation = request.group(OPERATION)
        self.wanted_job = request.group(JOB)
        target = self._get("printer-uri") or self._get("job-uri")
        if not isinstance(target, str):
            raise IppError(BAD_REQUEST, "The request doesn't name a printer.")
        path = re.sub(r"^ipps?://[^/]+", "", target)
        job_id = self._get("job-id")
        if "printer-uri" not in self.operation:
            path, _, number = path.rpartition("/")
            job_id = int(number) if re.fullmatch(r"\d{1,9}", number) else None
        printer = self.server.printer(path)
        if printer is None:
            raise IppError(NOT_FOUND, "There is no such printer.")
        self.printer, self.job_id = printer, job_id
        self.uri = f"ipp://{self.host}:{self.server.server_port}{path}"
        return getattr(self, "_" + OPERATIONS[request.code])(body)

    def _get(self, name: str, default=None):
        attribute = self.operation.get(name)
        return attribute.values[0] if attribute and attribute.values else default

    def _select(self, attributes: list[Attribute], groups: dict[str, set[str]],
                default: tuple[str, ...] = ("all",)) -> list[Attribute]:
        """The attributes the client asked for."""
        requested = self.operation.get("requested-attributes")
        names = set(requested.values) if requested else set(default)
        for group, members in groups.items():
            if group in names:
                names |= members
        # As the standard says, "all" leaves out this large one.
        return [a for a in attributes
                if a.name in names or ("all" in names and a.name != "media-col-database")]

    # ---- printer

    def _get_printer_attributes(self, _body) -> list[Group]:
        everything = self.printer.attributes(self.uri)
        template = {a.name for a in everything if re.match(
            r"(copies|finishings|media|orientation-requested|output-bin|print-|printer-resolution"
            r"|sides|overrides)", a.name) and a.name != "media-col-database"}
        description = {a.name for a in everything} - template - {"media-col-database"}
        return [(PRINTER, self._select(everything, {
            "job-template": template, "printer-description": description,
            "printer-defaults": {n for n in template if n.endswith("-default")},
        }))]

    def _identify_printer(self, _body) -> list[Group]:
        return []  # nothing on these printers can blink or beep reliably

    # ---- new jobs

    def _check_job(self) -> tuple[int, PageOptions]:
        copies = self._wanted("copies", 1)
        most = self.printer.limits.copies
        if not isinstance(copies, int) or not 1 <= copies <= most:
            raise IppError(VALUES_UNSUPPORTED, f"Print 1 to {most} copies.",
                           self.wanted_job["copies"])
        finishings = self.wanted_job.get("finishings")
        cuts = [FINISHINGS[f] for f in (finishings.values if finishings else ()) if f in FINISHINGS]
        dither = DITHERS.get(self._wanted("print-content-optimize", "auto"), DITHERS["auto"])
        options = PageOptions(dots=self.printer.paper.width_dots, dither=dither,
                              cut=max(cuts, default=0))
        self._check_document()
        return copies, options

    def _check_document(self) -> None:
        if self._get("document-format", RASTER) not in self.printer.formats:
            known = ", ".join(f for f in self.printer.formats if f != AUTO)
            raise IppError(FORMAT_UNSUPPORTED, f"Send one of: {known}.",
                           self.operation["document-format"])
        if self._get("compression", "none") not in ("none", "gzip"):
            raise IppError(COMPRESSION_UNSUPPORTED, "Only gzip compression works.",
                           Attribute("compression", UNSUPPORTED_VALUE, [None]))

    def _wanted(self, name: str, default):
        attribute = self.wanted_job.get(name)
        return attribute.values[0] if attribute and attribute.values else default

    def _new_job(self) -> Job:
        copies, options = self._check_job()
        job = self.printer.create(str(self._get("job-name") or "Untitled")[:255],
                                  str(self._get("requesting-user-name") or "anonymous")[:255],
                                  self.client_address[0], copies, options)
        if job is None:
            raise IppError(BUSY, "Too many prints are waiting.")
        return job

    def _receive(self, job: Job, body: BinaryIO) -> None:
        stream = _Gunzip(body) if self._get("compression", "none") == "gzip" else body
        try:
            data, pages = self.printer.convert(stream, job.options)
        except Exception as exc:
            self.printer.finish(job, ABORTED, "document-format-error", str(exc))
            raise
        self.printer.submit(job, data, pages)

    def _summary(self, job: Job) -> list[Group]:
        names = ("job-id", "job-uri", "job-state", "job-state-reasons", "job-state-message")
        return [(JOB, [a for a in self.printer.job_attributes(job, self.uri) if a.name in names])]

    def _validate_job(self, _body) -> list[Group]:
        self._check_job()
        return []

    def _print_job(self, body: BinaryIO) -> list[Group]:
        job = self._new_job()
        self._receive(job, body)
        return self._summary(job)

    def _create_job(self, _body) -> list[Group]:
        return self._summary(self._new_job())

    def _send_document(self, body: BinaryIO) -> list[Group]:
        job = self._job()
        if "last-document" not in self.operation:
            raise IppError(BAD_REQUEST, "The request doesn't say if this is the last document.")
        self._check_document()
        if job.state != HELD:
            raise IppError(NOT_POSSIBLE, "This job already has its document.")
        self._receive(job, body)
        return self._summary(job)

    # ---- existing jobs

    def _jobs(self) -> list[Job]:
        """The jobs this client may know about: the ones it sent."""
        return [j for j in self.printer.jobs() if j.client == self.client_address[0]]

    def _job(self) -> Job:
        job = self.printer.job(self.job_id)
        if job is None or job.client != self.client_address[0]:
            raise IppError(NOT_FOUND, "There is no such print job.")
        return job

    def _close_job(self, _body) -> list[Group]:
        job = self._job()
        if job.state == HELD:
            self.printer.finish(job, ABORTED, "aborted-by-system", "The document never arrived.")
        return []

    def _cancel_job(self, _body) -> list[Group]:
        job = self._job()
        if job.over:
            raise IppError(NOT_POSSIBLE, "This job is already finished.")
        self.printer.cancel(job)
        return []

    def _cancel_my_jobs(self, _body) -> list[Group]:
        user = self._get("requesting-user-name")
        wanted = self.operation.get("job-ids")
        for job in self._jobs():
            if not job.over and job.user == user and (not wanted or job.id in wanted.values):
                self.printer.cancel(job)
        return []

    def _get_job_attributes(self, _body) -> list[Group]:
        attributes = self.printer.job_attributes(self._job(), self.uri)
        return [(JOB, self._select(attributes, _job_groups(attributes)))]

    def _get_jobs(self, _body) -> list[Group]:
        which = self._get("which-jobs", "not-completed")
        if which not in ("completed", "not-completed", "all"):
            raise IppError(VALUES_UNSUPPORTED, "Unknown kind of jobs.", self.operation["which-jobs"])
        jobs = [j for j in self._jobs() if which == "all" or j.over == (which == "completed")]
        if which == "completed":
            jobs.reverse()  # newest first
        if self._get("my-jobs"):
            jobs = [j for j in jobs if j.user == self._get("requesting-user-name")]
        limit = self._get("limit")
        if isinstance(limit, int) and limit > 0:
            jobs = jobs[:limit]
        groups = []
        for job in jobs:
            attributes = self.printer.job_attributes(job, self.uri)
            groups.append((JOB, self._select(attributes, _job_groups(attributes),
                                             default=("job-id", "job-uri"))))
        return groups


def _job_groups(attributes: list[Attribute]) -> dict[str, set[str]]:
    return {"job-template": {"copies"}, "job-description": {a.name for a in attributes} - {"copies"}}


def serve(port: int = DEFAULT_PORT) -> int:
    try:
        server = IppServer(port)
    except OSError as exc:
        print(f"inkless: can't use port {port}: {exc.strerror}. Is Inkless already running?",
              file=sys.stderr)
        return 1
    print(f"Inkless driverless printing on port {server.server_port}  (Ctrl+C to stop)",
          file=sys.stderr, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
