"""What the printer says about itself, and the jobs it's given."""

from __future__ import annotations

import io
import re
import threading
import time
import uuid
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, BinaryIO

from PIL import Image, UnidentifiedImageError

from .. import __version__
from ..core import config as cfg
from ..core.escpos import PrinterStatus
from ..core.paper import PAPERS, Paper
from ..core.render import MAX_DATA_PIXELS, _flatten
from ..core.transport import PrinterError, PrinterInfo, open_transport
from ..driver import ppd
from ..driver.filter import PageOptions, convert
from ..driver.raster import MAX_PAGE_BYTES, Page, read_pages
from ..driver.uri import printer_for
from .protocol import (
    BEGIN_COLLECTION, BOOLEAN, CHARSET, DATETIME, ENUM, INTEGER, KEYWORD, LANGUAGE, MIME, NAME,
    NO_VALUE, OCTETS, RANGE, RESOLUTION, TEXT, UNKNOWN, URI, Attribute, attr,
)

OPERATIONS = {
    0x02: "print_job", 0x04: "validate_job", 0x05: "create_job", 0x06: "send_document",
    0x08: "cancel_job", 0x09: "get_job_attributes", 0x0A: "get_jobs",
    0x0B: "get_printer_attributes", 0x39: "cancel_my_jobs", 0x3B: "close_job",
    0x3C: "identify_printer",
}
RASTER, JPEG, PNG, AUTO = "image/pwg-raster", "image/jpeg", "image/png", "application/octet-stream"
FORMATS = (RASTER, JPEG, PNG, AUTO)

PENDING, HELD, PROCESSING, CANCELED, ABORTED, COMPLETED = 3, 4, 5, 7, 8, 9
IDLE, PRINTING, STOPPED = 3, 4, 5
FINISH_NONE, FINISH_CUT_PAGE, FINISH_CUT_JOB = 3, 60, 63
FINISHINGS = {FINISH_NONE: ppd.CUT_NEVER, FINISH_CUT_PAGE: ppd.CUT_PAGE,
              FINISH_CUT_JOB: ppd.CUT_JOB}
# The standard has no word for dithering; what's being printed is close.
DITHERS = {"auto": "atkinson", "photo": "floyd", "graphic": "ordered", "text": "threshold",
           "text-and-graphic": "atkinson"}

MIN_LENGTH_MM, MAX_LENGTH_MM = 25, 1000
RETRY_SECONDS = 5
OPEN_JOB_SECONDS = 60  # a created job whose document never comes
KEEP_FINISHED = 50
MAX_PICTURE_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True)
class Limits:
    waiting: int = 50  # jobs
    copies: int = 20
    job_bytes: int = 64 * 1024 * 1024  # printer data, about 150 m of paper
    page_bytes: int = MAX_PAGE_BYTES  # memory for one page while converting it
    pages: int = 1000


class JobError(Exception):
    """The document can't be printed."""


@dataclass
class Job:
    id: int
    name: str
    user: str
    client: str = ""  # network address; others can't see or cancel the job
    copies: int = 1
    options: PageOptions = field(default_factory=PageOptions)
    data: bytes | None = None  # None until the document has arrived
    pages: int = 0
    state: int = HELD
    reason: str = "job-incoming"
    message: str = ""
    created: float = field(default_factory=time.time)
    started: float | None = None
    finished: float | None = None
    cancel: threading.Event = field(default_factory=threading.Event)

    @property
    def over(self) -> bool:
        return self.state >= CANCELED


def printer_id(path: str) -> tuple[Paper, str] | None:
    """The paper and the inkless:// address in "/ipp/print/58mm/usb/0483/5840"."""
    match = re.fullmatch(r"/ipp/print/(\w+)/(usb/[0-9a-f]{4}/[0-9a-f]{4}"
                         r"|(?:bluetooth|ble)/[0-9A-F]{2}(?:-[0-9A-F]{2}){5})", path)
    if match is None or match[1] not in PAPERS:
        return None
    return PAPERS[match[1]], f"inkless://{match[2]}"


def path_for(paper_id: str, inkless_uri: str) -> str:
    return f"/ipp/print/{paper_id}/" + inkless_uri.removeprefix("inkless://").partition("?")[0]


# --------------------------------------------------------------- documents


def _crop_margins(page: Page, paper: Paper) -> Page:
    """Pages arrive as wide as the roll; the print head is narrower."""
    roll = paper.mm(ppd.ROLL_WIDTH_MM[paper.id])
    image = page.image
    if abs(image.width - roll) > 4:
        return page
    left = (image.width - paper.width_dots) // 2
    return Page(image.crop((left, 0, left + paper.width_dots, image.height)), page.integers)


def _picture_page(stream: BinaryIO, paper: Paper) -> Page:
    try:
        with Image.open(stream, formats=("JPEG", "PNG")) as src:
            if src.width * src.height > MAX_DATA_PIXELS:
                raise JobError("The picture is too large.")
            image = _flatten(src)
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise JobError("The picture can't be read.") from None
    height = max(1, round(image.height * paper.width_dots / image.width))
    if height > paper.mm(MAX_LENGTH_MM) * 3:
        raise JobError("The picture is too tall for its width.")
    return Page(image.resize((paper.width_dots, height), Image.Resampling.LANCZOS), ())


class _Rewound(io.RawIOBase):
    """A stream with its first bytes put back."""

    def __init__(self, start: bytes, rest: BinaryIO) -> None:
        self._start, self._rest = start, rest

    def read(self, size: int = -1) -> bytes:
        if self._start:
            size = len(self._start) if size < 0 else size
            data, self._start = self._start[:size], self._start[size:]
            return data
        return self._rest.read(size)


def _read_all(stream: BinaryIO, limit: int) -> bytes:
    data = bytearray()
    while chunk := stream.read(65536):
        data += chunk
        if len(data) > limit:
            raise JobError("The picture is too large.")
    return bytes(data)


def convert_document(stream: BinaryIO, paper: Paper, options: PageOptions,
                     limits: Limits = Limits(), fit=_crop_margins) -> tuple[bytes, int]:
    """Printer bytes, and how many pages they came from. ``fit`` makes a page
    ready for the paper's width."""
    start = b""
    while len(start) < 4 and (chunk := stream.read(4 - len(start))):
        start += chunk
    source = _Rewound(start, stream)
    count = 0
    if start[:3] == b"\xff\xd8\xff" or start == b"\x89PNG":
        pages = iter([_picture_page(io.BytesIO(_read_all(source, MAX_PICTURE_BYTES)), paper)])
    else:
        pages = (fit(page, paper) for page in read_pages(source, limits.page_bytes))

    def counted():
        nonlocal count
        for page in pages:
            count += 1
            if count > limits.pages:
                raise JobError("The document has too many pages.")
            if page.image.height * paper.width_dots // 8 > limits.job_bytes:
                raise JobError("The document is too long.")  # before the slow part
            yield page

    out = bytearray()
    for chunk in convert(counted(), options_for=lambda _page: options):
        out += chunk
        if len(out) > limits.job_bytes:
            raise JobError("The document is too long.")
    return bytes(out), count


# ----------------------------------------------------------------- printer


class Printer:
    """One receipt printer: its description, its jobs, and a thread that
    prints them in order, waiting while it's off or out of paper."""

    limits = Limits()
    formats = FORMATS

    def __init__(self, paper: Paper, device: str, path: str, retry: float = RETRY_SECONDS) -> None:
        self.paper, self.device, self.path = paper, device, path
        self.reasons: tuple[str, ...] = ()
        self.message = ""
        self.started = self.changed = time.time()
        self._retry = retry
        self._jobs: OrderedDict[int, Job] = OrderedDict()
        self._queue: deque[Job] = deque()
        self._next_id = 1
        self._wake = threading.Condition()
        threading.Thread(target=self._work, name=f"inkless {device}", daemon=True).start()

    # --------------------------------------------------------------- jobs

    def convert(self, stream: BinaryIO, options: PageOptions) -> tuple[bytes, int]:
        return convert_document(stream, self.paper, options, self.limits)

    def create(self, name: str, user: str, client: str, copies: int,
               options: PageOptions) -> Job | None:
        with self._wake:
            self._expire()
            if sum(not job.over for job in self._jobs.values()) >= self.limits.waiting:
                return None
            job = Job(self._next_id, name, user, client, copies, options)
            self._next_id += 1
            self._jobs[job.id] = job
            return job

    def submit(self, job: Job, data: bytes, pages: int) -> None:
        with self._wake:
            if job.over:
                return
            job.data, job.pages = data, pages
            job.state, job.reason = PENDING, "none"
            self._queue.append(job)
            self._wake.notify_all()

    def finish(self, job: Job, state: int, reason: str, message: str = "") -> None:
        with self._wake:
            if not job.over:
                job.state, job.reason, job.message = state, reason, message
                job.finished, job.data = time.time(), b""

    def cancel(self, job: Job) -> None:
        job.cancel.set()
        with self._wake:
            if job.state != PROCESSING:
                self.finish(job, CANCELED, "job-canceled-by-user")
            self._wake.notify_all()

    def job(self, job_id: Any) -> Job | None:
        with self._wake:
            self._expire()
            return self._jobs.get(job_id) if isinstance(job_id, int) else None

    def jobs(self) -> list[Job]:
        with self._wake:
            self._expire()
            return list(self._jobs.values())

    def _expire(self) -> None:
        for job in self._jobs.values():
            if job.state == HELD and time.time() - job.created > OPEN_JOB_SECONDS:
                self.finish(job, ABORTED, "aborted-by-system", "The document never arrived.")
        for job in [j for j in self._jobs.values() if j.over][:-KEEP_FINISHED]:
            del self._jobs[job.id]

    # ----------------------------------------------------------- printing

    def _set_problem(self, reason: str = "", message: str = "") -> None:
        reasons = (reason,) if reason else ()
        if reasons != self.reasons:
            self.changed = time.time()
        self.reasons, self.message = reasons, message

    @property
    def busy(self) -> bool:
        with self._wake:
            return any(job.state == PROCESSING for job in self._jobs.values())

    @property
    def state(self) -> int:
        if self.reasons:
            return STOPPED
        return PRINTING if self.busy else IDLE

    def _work(self) -> None:
        while True:
            with self._wake:
                while not self._queue:
                    self._wake.wait()
                job = self._queue.popleft()
                if job.over:
                    continue
                job.state, job.started, self.changed = PROCESSING, time.time(), time.time()
            try:
                self._print(job)
            except PrinterError as exc:
                self.finish(job, ABORTED, "aborted-by-system", str(exc))
            except Exception as exc:  # keep the queue alive whatever happens
                self.finish(job, ABORTED, "aborted-by-system", f"Unexpected error: {exc}")
            self._set_problem()
            self.changed = time.time()

    def _print(self, job: Job) -> None:
        transport = self._connect(job)
        if transport is None:
            self.finish(job, CANCELED, "job-canceled-by-user")
            return
        data = cfg.tuning_for(cfg.load(), transport.info).wrap(job.data)
        try:
            for _ in range(job.copies):
                if job.cancel.is_set():
                    self.finish(job, CANCELED, "job-canceled-by-user")
                    return
                transport.write(data)
        finally:
            transport.close()
        self.finish(job, COMPLETED, "job-completed-successfully")

    def _connect(self, job: Job):
        """An open connection to a printer that's ready; None if canceled."""
        while not job.cancel.is_set():
            transport = None
            try:
                info: PrinterInfo = printer_for(self.device)
                transport = open_transport(info)
                transport.open()
                status = transport.query_status()
                if status is None or status.ready:
                    self._set_problem()
                    return transport
                self._set_problem(_problem(status), status.summary)
            except PrinterError as exc:
                self._set_problem("offline-report", str(exc))
            if transport is not None:
                transport.close()
            job.cancel.wait(self._retry)
        return None

    # -------------------------------------------------------- description

    def attributes(self, uri: str) -> list[Attribute]:
        paper, now = self.paper, time.time()
        roll = ppd.ROLL_WIDTH_MM[paper.id]
        side = side_margin(paper, roll)
        lengths = ppd.PAGE_LENGTHS_MM
        dpi = (paper.dpi, paper.dpi)
        web = uri.replace("ipp://", "http://")
        kind, _, address = self.device.removeprefix("inkless://").partition("/")
        device = {"usb": "USB", "bluetooth": "Bluetooth", "ble": "Bluetooth LE"}[kind] + " " + address

        default = media_col(media_size(roll, ppd.DEFAULT_LENGTH_MM), side)
        default_name = media_name(roll, ppd.DEFAULT_LENGTH_MM)
        problem = [attr("printer-state-message", TEXT, self.message)] if self.message else []
        return [
            attr("printer-uri-supported", URI, uri),
            attr("uri-security-supported", KEYWORD, "none"),
            attr("uri-authentication-supported", KEYWORD, "requesting-user-name"),
            attr("printer-name", NAME, f"Inkless {paper.id}"),
            attr("printer-info", TEXT, f"Inkless {paper.label} printer ({device})"),
            attr("printer-location", TEXT, ""),
            attr("printer-geo-location", UNKNOWN),
            attr("printer-organization", TEXT, ""),
            attr("printer-organizational-unit", TEXT, ""),
            attr("printer-more-info", URI, web), attr("printer-supply-info-uri", URI, web),
            attr("printer-icons", URI, web + "/icon.png"),
            attr("printer-make-and-model", TEXT, f"Inkless {paper.id} Thermal Printer"),
            attr("printer-device-id", TEXT, "MFG:Inkless;MDL:" + paper.id + " Thermal Printer;"
                                            "CMD:PWGRaster,JPEG,PNG;"),
            attr("printer-uuid", URI, f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, self.device + paper.id)}"),
            attr("printer-firmware-name", NAME, "Inkless"),
            attr("printer-firmware-string-version", TEXT, __version__),
            attr("printer-firmware-version", OCTETS, __version__.encode()),
            attr("printer-state", ENUM, self.state),
            attr("printer-state-reasons", KEYWORD, *(self.reasons or ("none",))), *problem,
            attr("printer-is-accepting-jobs", BOOLEAN, True),
            attr("queued-job-count", INTEGER, sum(not j.over for j in self.jobs())),
            attr("printer-up-time", INTEGER, max(1, int(now - self.started) + 1)),
            attr("printer-current-time", DATETIME, datetime.fromtimestamp(now, timezone.utc)),
            *_moment("printer-config-change", self.started, self.started),
            *_moment("printer-state-change", self.changed, self.started),
            # The paper is the only thing that runs out, and nobody knows when.
            attr("printer-supply", OCTETS, b"type=other;maxcapacity=-2;level=-2;colorantname=none;"),
            attr("printer-supply-description", TEXT, "Paper roll"),
            attr("printer-get-attributes-supported", KEYWORD, "document-format"),
            attr("charset-configured", CHARSET, "utf-8"),
            attr("charset-supported", CHARSET, "us-ascii", "utf-8"),
            attr("natural-language-configured", LANGUAGE, "en"),
            attr("generated-natural-language-supported", LANGUAGE, "en"),
            attr("ipp-versions-supported", KEYWORD, "1.1", "2.0"),
            attr("operations-supported", ENUM, *OPERATIONS),
            attr("pdl-override-supported", KEYWORD, "attempted"),
            attr("preferred-attributes-supported", BOOLEAN, False),
            attr("compression-supported", KEYWORD, "none", "gzip"),
            attr("document-format-supported", MIME, *self.formats),
            attr("document-format-default", MIME, AUTO),
            attr("document-format-preferred", MIME, RASTER),
            attr("identify-actions-supported", KEYWORD, "sound"),
            attr("identify-actions-default", KEYWORD, "sound"),
            attr("job-ids-supported", BOOLEAN, True),
            attr("which-jobs-supported", KEYWORD, "completed", "not-completed", "all"),
            attr("multiple-document-jobs-supported", BOOLEAN, False),
            attr("multiple-operation-time-out", INTEGER, OPEN_JOB_SECONDS),
            attr("multiple-operation-time-out-action", KEYWORD, "abort-job"),
            attr("job-creation-attributes-supported", KEYWORD, "copies", "finishings", "media",
                 "media-col", "print-content-optimize", "job-name"),
            attr("color-supported", BOOLEAN, False),
            attr("pages-per-minute", INTEGER, 20),
            attr("copies-supported", RANGE, (1, self.limits.copies)), attr("copies-default", INTEGER, 1),
            attr("finishings-supported", ENUM, *FINISHINGS),
            attr("finishings-default", ENUM, FINISH_NONE),
            attr("sides-supported", KEYWORD, "one-sided"),
            attr("sides-default", KEYWORD, "one-sided"),
            attr("orientation-requested-supported", ENUM, 3),
            attr("orientation-requested-default", NO_VALUE),
            # The print faces up, but saying so makes CUPS send the last page first.
            attr("output-bin-supported", KEYWORD, "face-down"),
            attr("output-bin-default", KEYWORD, "face-down"),
            attr("print-quality-supported", ENUM, 4), attr("print-quality-default", ENUM, 4),
            attr("print-color-mode-supported", KEYWORD, "auto", "monochrome"),
            attr("print-color-mode-default", KEYWORD, "monochrome"),
            attr("print-content-optimize-supported", KEYWORD, *DITHERS),
            attr("print-content-optimize-default", KEYWORD, "auto"),
            attr("print-rendering-intent-supported", KEYWORD, "auto"),
            attr("print-rendering-intent-default", KEYWORD, "auto"),
            attr("printer-resolution-supported", RESOLUTION, dpi),
            attr("printer-resolution-default", RESOLUTION, dpi),
            attr("pwg-raster-document-resolution-supported", RESOLUTION, dpi),
            attr("pwg-raster-document-type-supported", KEYWORD, "sgray_8", "black_1"),
            attr("pwg-raster-document-sheet-back", KEYWORD, "normal"),
            attr("media-supported", KEYWORD, *(media_name(roll, mm) for mm in lengths),
                 f"custom_min_{roll}x{MIN_LENGTH_MM}mm", f"custom_max_{roll}x{MAX_LENGTH_MM}mm"),
            attr("media-default", KEYWORD, default_name), attr("media-ready", KEYWORD, default_name),
            attr("media-col-supported", KEYWORD, "media-bottom-margin", "media-left-margin",
                 "media-right-margin", "media-size", "media-source", "media-top-margin",
                 "media-type"),
            attr("media-col-default", BEGIN_COLLECTION, default),
            attr("media-col-ready", BEGIN_COLLECTION, default),
            attr("media-size-supported", BEGIN_COLLECTION, *(media_size(roll, mm) for mm in lengths),
                 any_length(roll)),
            attr("media-bottom-margin-supported", INTEGER, 0),
            attr("media-top-margin-supported", INTEGER, 0),
            attr("media-left-margin-supported", INTEGER, side),
            attr("media-right-margin-supported", INTEGER, side),
            attr("media-source-supported", KEYWORD, "main-roll"),
            attr("media-type-supported", KEYWORD, "continuous"),
            attr("media-col-database", BEGIN_COLLECTION, *(media_col(media_size(roll, mm), side)
                                                          for mm in lengths)),
        ]

    def job_attributes(self, job: Job, uri: str) -> list[Attribute]:
        def moment(name: str, when: float | None) -> list[Attribute]:
            if when is None:
                return [attr(f"time-at-{name}", NO_VALUE), attr(f"date-time-at-{name}", NO_VALUE)]
            return [attr(f"time-at-{name}", INTEGER, max(1, int(when - self.started) + 1)),
                    attr(f"date-time-at-{name}", DATETIME, datetime.fromtimestamp(when, timezone.utc))]

        reason = job.reason
        if job.state == PROCESSING:
            reason = "printer-stopped" if self.reasons else "job-printing"
        message = job.message or (self.message if job.state == PROCESSING else "")
        done = job.pages if job.state == COMPLETED else 0
        return [
            attr("job-id", INTEGER, job.id), attr("job-uri", URI, f"{uri}/{job.id}"),
            attr("job-printer-uri", URI, uri), attr("job-name", NAME, job.name),
            attr("job-originating-user-name", NAME, job.user),
            attr("job-state", ENUM, job.state), attr("job-state-reasons", KEYWORD, reason),
            attr("job-state-message", TEXT, message),
            attr("job-uuid", URI, f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, f'{self.device}{self.started}{job.id}')}"),
            attr("job-impressions", INTEGER, job.pages),
            attr("job-impressions-completed", INTEGER, done),
            attr("job-media-sheets-completed", INTEGER, done),
            attr("copies", INTEGER, job.copies),
            attr("job-printer-up-time", INTEGER, max(1, int(time.time() - self.started) + 1)),
            *moment("creation", job.created), *moment("processing", job.started),
            *moment("completed", job.finished),
        ]


def _problem(status: PrinterStatus) -> str:
    if status.paper_out:
        return "media-empty-error"
    return "cover-open-error" if status.cover_open else "other-error"


def media_size(width_mm: int, length_mm: int) -> list[Attribute]:
    return [attr("x-dimension", INTEGER, width_mm * 100),
            attr("y-dimension", INTEGER, length_mm * 100)]


def any_length(width_mm: int) -> list[Attribute]:
    return [attr("x-dimension", INTEGER, width_mm * 100),
            attr("y-dimension", RANGE, (MIN_LENGTH_MM * 100, MAX_LENGTH_MM * 100))]


def side_margin(paper: Paper, width_mm: int) -> int:
    """What the print head can't reach on each side, in hundredths of a millimetre."""
    return max(0, round((width_mm - paper.width_mm) * 100 / 2))


def media_col(size: list[Attribute], side: int) -> list[Attribute]:
    return [
        attr("media-size", BEGIN_COLLECTION, size),
        attr("media-bottom-margin", INTEGER, 0), attr("media-left-margin", INTEGER, side),
        attr("media-right-margin", INTEGER, side), attr("media-top-margin", INTEGER, 0),
        attr("media-source", KEYWORD, "main-roll"), attr("media-type", KEYWORD, "continuous"),
    ]


def media_name(width_mm: int, length_mm: int) -> str:
    return f"om_{width_mm}x{length_mm}mm_{width_mm}x{length_mm}mm"


def _moment(name: str, when: float, started: float) -> list[Attribute]:
    return [attr(f"{name}-time", INTEGER, max(1, int(when - started) + 1)),
            attr(f"{name}-date-time", DATETIME, datetime.fromtimestamp(when, timezone.utc))]
