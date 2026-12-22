"""Adding printers to the system (CUPS), so every app can print on them."""

from __future__ import annotations

import grp
import os
import re
import shutil
import subprocess
import sys

from ..driver.ppd import ppd_name
from ..driver.uri import SCHEME, uri_for
from .paper import get_paper
from .transport import PrinterError, PrinterInfo

CUPS_DIRS = ("/usr/lib/cups", "/usr/libexec/cups")
PPD_DIRS = ("/usr/share/ppd/inkless", "/usr/local/share/ppd/inkless")


def _find(paths: list[str]) -> str | None:
    return next((p for p in paths if os.path.exists(p)), None)


def ppd_path(paper_id: str) -> str | None:
    return _find([os.path.join(d, ppd_name(get_paper(paper_id))) for d in PPD_DIRS])


def driver_installed() -> bool:
    return bool(
        _find([f"{d}/filter/rastertoinkless" for d in CUPS_DIRS])
        and _find([f"{d}/backend/{SCHEME}" for d in CUPS_DIRS])
        and ppd_path("58mm")
    )


def queue_name(name: str) -> str:
    """CUPS queue names can't contain spaces, slashes or '#'."""
    return re.sub(r"[^A-Za-z0-9_-]+", "-", name).strip("-")[:120] or "Inkless"


def parse_queues(lpstat_output: str) -> dict[str, str]:
    """Queue name -> URI, for the queues that use our backend."""
    queues = {}
    for line in lpstat_output.splitlines():
        match = re.match(rf"device for (\S+): ({SCHEME}://\S+)$", line)
        if match:
            queues[match[1]] = match[2]
    return queues


def queues() -> dict[str, str]:
    try:
        result = subprocess.run(["lpstat", "-v"], capture_output=True, text=True, timeout=10,
                                env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.TimeoutExpired):
        return {}
    return parse_queues(result.stdout)


def queue_for(info: PrinterInfo) -> str | None:
    try:
        wanted = uri_for(info).split("?")[0]
    except PrinterError:
        return None
    return next((n for n, uri in queues().items() if uri.split("?")[0] == wanted), None)


def _can_administer() -> bool:
    if os.geteuid() == 0:
        return True
    try:
        return grp.getgrnam("lpadmin").gr_gid in os.getgroups()
    except KeyError:
        return False


def _lpadmin(arguments: list[str]) -> None:
    lpadmin = shutil.which("lpadmin", path=os.environ.get("PATH", "") + ":/usr/sbin:/sbin")
    if lpadmin is None:
        raise PrinterError("The Linux printing system (CUPS) isn't installed.")
    command = [lpadmin, *arguments]
    if not _can_administer():
        if shutil.which("pkexec") and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            command.insert(0, "pkexec")
        elif sys.stdin.isatty() and shutil.which("sudo"):
            command.insert(0, "sudo")
        else:
            raise PrinterError("Changing system printers needs administrator rights. "
                               "Run this command with sudo.")
    try:
        # stdin stays connected so sudo can ask for a password.
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, timeout=300)
    except subprocess.TimeoutExpired:
        raise PrinterError("Timed out waiting for permission.") from None
    if result.returncode == 0:
        return
    if command[0] == "pkexec" and result.returncode in (126, 127):
        raise PrinterError("Permission wasn't granted.")
    raise PrinterError(f"The printing system refused: {(result.stderr or result.stdout).strip()}")


def add_arguments(info: PrinterInfo, paper_id: str, name: str, ppd: str) -> list[str]:
    return [
        "-p", name, "-E",
        "-v", uri_for(info),
        "-P", ppd,
        "-D", f"{info.name} ({info.connection})",
        "-o", "printer-is-shared=false",
        # If a print breaks off halfway, don't reprint it over and over.
        "-o", "printer-error-policy=abort-job",
        # Plain text files: about 30 characters per 58 mm line instead of 18.
        "-o", "cpi-default=16",
        "-o", "lpi-default=8",
    ]


def add_printer(info: PrinterInfo, paper_id: str, name: str | None = None) -> str:
    """Create (or update) the system printer; returns its queue name."""
    ppd = ppd_path(paper_id)
    if not driver_installed() or ppd is None:
        raise PrinterError("The Inkless printer driver isn't installed yet. Install the .deb "
                           "package or run ./install.sh, then try again.")
    name = queue_name(name) if name else queue_for(info) or queue_name(info.name)
    _lpadmin(add_arguments(info, paper_id, name, ppd))
    return name


def remove_printer(name: str) -> None:
    if name not in queues():
        raise PrinterError(f"“{name}” isn't a system printer added by Inkless.")
    _lpadmin(["-x", name])
