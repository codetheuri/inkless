"""The print queue behind the web API: one job at a time, in order."""

from __future__ import annotations

import queue
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field

from ..core import config as cfg
from ..core.escpos import encode_job
from ..core.paper import get_paper
from ..core.printers import default_printer, list_printers
from ..core.transport import PrinterError, PrinterInfo, open_transport

MAX_WAITING = 50
KEEP_FINISHED = 200
CONNECT_SECONDS = 15  # the app or CUPS may be using the printer for a moment


@dataclass
class Job:
    data: bytes
    printer: PrinterInfo
    copies: int = 1
    id: str = field(default_factory=lambda: secrets.token_urlsafe(9))
    state: str = "queued"  # queued, printing, done or failed
    error: str | None = None
    finished: threading.Event = field(default_factory=threading.Event)

    def to_dict(self) -> dict:
        return {"id": self.id, "state": self.state, "printer": self.printer.name,
                "error": self.error}


class QueueFull(Exception):
    pass


def choose_printer(name: str | None) -> PrinterInfo:
    """A printer Inkless already knows. A web request may only pick from the
    list; it can't point us at a device file or a Bluetooth address."""
    config = cfg.load()
    printers = list_printers(config)
    if name:
        for info in printers:
            if name.casefold() == info.name.casefold():
                return info
        raise PrinterError(f"There is no printer called “{name}”.")
    printer = default_printer(config, printers)
    if printer is None:
        raise PrinterError("No printer is set up. Open Inkless and choose one.")
    return printer


def encode(image, printer: PrinterInfo, paper_id: str, cut: bool | None,
           feed_mm: float | None) -> bytes:
    config = cfg.load()
    feed = config["feed_mm"] if feed_mm is None else feed_mm
    data = encode_job(image, feed_dots=get_paper(paper_id).mm(float(feed)),
                      cut_paper=bool(config["cut"] if cut is None else cut))
    return cfg.tuning_for(config, printer).wrap(data)


def deliver(job: Job) -> None:
    deadline = time.monotonic() + CONNECT_SECONDS
    while True:
        transport = open_transport(job.printer)
        try:
            transport.open()
            break
        except PrinterError:
            transport.close()
            if time.monotonic() > deadline:
                raise
            time.sleep(1)
    try:
        status = transport.query_status()
        if status is not None and not status.ready:
            raise PrinterError(f"{job.printer.name}: {status.summary}.")
        for _ in range(job.copies):
            transport.write(job.data)
    finally:
        transport.close()


class JobQueue:
    def __init__(self) -> None:
        self._waiting: queue.Queue[Job] = queue.Queue(MAX_WAITING)
        self._jobs: OrderedDict[str, Job] = OrderedDict()
        self._lock = threading.Lock()
        threading.Thread(target=self._work, name="inkless-print", daemon=True).start()

    def add(self, job: Job) -> Job:
        try:
            self._waiting.put_nowait(job)
        except queue.Full:
            raise QueueFull from None
        with self._lock:
            self._jobs[job.id] = job
            for old in [j for j in self._jobs.values() if j.finished.is_set()][:-KEEP_FINISHED]:
                del self._jobs[old.id]
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def _work(self) -> None:
        while True:
            job = self._waiting.get()
            job.state = "printing"
            try:
                deliver(job)
                job.state = "done"
            except PrinterError as exc:
                job.state, job.error = "failed", str(exc)
            except Exception as exc:  # keep the queue alive whatever happens
                job.state, job.error = "failed", f"Unexpected error: {exc}"
            job.data = b""
            job.finished.set()
