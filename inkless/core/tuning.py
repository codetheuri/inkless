"""How dark and how fast the printer prints.

There's no standard for this, and printers don't say which commands they know:

* ``ESC 7`` sets how long the dots are heated. Most no-name printers with a
  58 mm head understand it.
* ``GS ( K`` is Epson's, with density and speed as levels.

A printer that knows neither may print a few stray characters instead. So
nothing at all is sent while everything is "normal", and the darkness test
prints a strip at every level, to see what a printer does with them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .escpos import ESC, GS, INITIALIZE

DARKNESS = {"normal": "Normal", "light": "Light", "dark": "Dark", "darker": "Darker",
            "darkest": "Darkest"}
SPEED = {"normal": "Normal", "slow": "Slow"}
COMMANDS = {"common": "Common", "epson": "Epson"}

# ESC 7: how many dots heat at once (in eights, minus one), for how long, and
# the pause in between, both in 10 µs. The first stays as it is: more dots
# need more current than a battery or a USB port may give.
_HEAT_DOTS, _HEAT_TIME, _HEAT_PAUSE = 7, 80, 2  # what printers start with
_HEAT_TIMES = {"normal": _HEAT_TIME, "light": 60, "dark": 110, "darker": 140, "darkest": 170}
_HEAT_PAUSES = {"normal": _HEAT_PAUSE, "slow": 40}

# GS ( K: 0 is the default, 1 to 127 is darker, 255 down to 128 is lighter.
_EPSON = GS + b"(K\x02\x00"
_EPSON_DENSITY, _EPSON_SPEED = 49, 50
_EPSON_DENSITIES = {"normal": 0, "light": 253, "dark": 2, "darker": 4, "darkest": 6}
_EPSON_SPEEDS = {"normal": 0, "slow": 4}


def _heat(time: int, pause: int) -> bytes:
    return ESC + b"7" + bytes((_HEAT_DOTS, time, pause))


def _epson(density: int, speed: int) -> bytes:
    return (_EPSON + bytes((_EPSON_DENSITY, density)) + _EPSON + bytes((_EPSON_SPEED, speed)))


@dataclass(frozen=True)
class Tuning:
    darkness: str = "normal"
    speed: str = "normal"
    commands: str = "common"

    @classmethod
    def from_dict(cls, data: Any) -> Tuning:
        """From the settings file; anything unknown becomes the default."""
        data = data if isinstance(data, dict) else {}
        known = {"darkness": DARKNESS, "speed": SPEED, "commands": COMMANDS}
        return cls(**{name: data[name] for name, choices in known.items()
                      if isinstance(data.get(name), str) and data[name] in choices})

    @property
    def normal(self) -> bool:
        return self.darkness == self.speed == "normal"

    def begin(self) -> bytes:
        if self.normal:
            return b""
        if self.commands == "epson":
            return _epson(_EPSON_DENSITIES[self.darkness], _EPSON_SPEEDS[self.speed])
        return _heat(_HEAT_TIMES[self.darkness], _HEAT_PAUSES[self.speed])

    def end(self) -> bytes:
        """Back to normal. Some printers remember until they're switched off."""
        if self.normal:
            return b""
        return _epson(0, 0) if self.commands == "epson" else _heat(_HEAT_TIME, _HEAT_PAUSE)

    def wrap(self, job: bytes) -> bytes:
        """Print a whole job this way. ESC @ resets some printers, so our
        commands come after it."""
        if self.normal:
            return job
        return INITIALIZE + self.begin() + job.removeprefix(INITIALIZE) + self.end()


def slowdown(data: bytes) -> float:
    """How many times longer the paper takes than normal, judging by the
    commands that ``data`` starts with. Over Bluetooth, data that arrives
    faster than it's printed gets lost."""
    data = data[:32].removeprefix(INITIALIZE)
    if data.startswith(ESC + b"7") and len(data) >= 5:
        return max(1.0, (data[3] + data[4]) / (_HEAT_TIME + _HEAT_PAUSE))
    if data.startswith(_EPSON):
        level = data[:14].partition(_EPSON + bytes((_EPSON_SPEED,)))[2][:1]
        return 1.0 if level in (b"", b"\0") else 2.0
    return 1.0
