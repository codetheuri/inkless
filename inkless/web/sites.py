"""The websites allowed to print, in ~/.config/inkless/sites.json.

Kept apart from config.json because the app and the web server both run for
a long time, and must not overwrite each other's changes.
"""

from __future__ import annotations

import json
import os
import re
from urllib.parse import urlsplit

from ..core.config import config_dir


def _path() -> str:
    return os.path.join(config_dir(), "sites.json")


def normalize(text: str) -> str:
    """"shop.example/page" -> "https://shop.example", as browsers send it.

    Raises ValueError if it isn't a website address.
    """
    text = text.strip()
    if "://" not in text:
        local = re.match(r"(localhost|127\.0\.0\.1)(:|/|$)", text)
        text = ("http://" if local else "https://") + text
    parts = urlsplit(text)
    host, port = parts.hostname, parts.port  # .port raises ValueError if invalid
    if parts.scheme not in ("http", "https") or not host or parts.username is not None:
        raise ValueError(f"Not a website address: {text}")
    if not re.fullmatch(r"[a-z0-9._-]+|[0-9a-f:.]+", host):
        raise ValueError(f"Not a website address: {text}")
    if ":" in host:
        host = f"[{host}]"
    default = {"http": 80, "https": 443}[parts.scheme]
    return f"{parts.scheme}://{host}" + (f":{port}" if port and port != default else "")


def allowed() -> list[str]:
    try:
        with open(_path(), encoding="utf-8") as fh:
            sites = json.load(fh)["allowed"]
        return [s for s in sites if isinstance(s, str)]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def _save(sites: list[str]) -> None:
    os.makedirs(config_dir(), exist_ok=True)
    tmp = _path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"allowed": sorted(set(sites))}, fh, indent=2)
    os.replace(tmp, _path())


def allow(site: str) -> str:
    site = normalize(site)
    _save([*allowed(), site])
    return site


def remove(site: str) -> bool:
    sites = allowed()
    if site not in sites:
        site = normalize(site)
    _save([s for s in sites if s != site])
    return site in sites
