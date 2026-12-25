"""Printer descriptions (PPD files) for CUPS, generated from code.

Each option stores its choice in a ``cupsInteger`` field of the page header.
CUPS copies those into the raster stream, so the filter receives the final
choices without having to parse options or PPD files itself.

    python3 -m inkless.driver.ppd OUTPUT_DIRECTORY
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass

from .. import __version__
from ..core.paper import DPI, PAPERS, Paper
from ..core.tuning import COMMANDS, DARKNESS, SPEED, Tuning

# Slots in cupsInteger0..15. Zero always means "the default".
(SLOT_DITHER, SLOT_TRIM, SLOT_FEED, SLOT_CUT, SLOT_DOTS, SLOT_DARKNESS, SLOT_SPEED,
 SLOT_COMMANDS) = range(8)

DITHER_CHOICES = ("atkinson", "floyd", "ordered", "threshold")
TRIM_ALL, TRIM_END, TRIM_NONE = range(3)
FEED_MM = (12, 0, 5, 25)
CUT_NEVER, CUT_JOB, CUT_PAGE = range(3)

ROLL_WIDTH_MM = {"58mm": 58, "80mm": 80}
PAGE_LENGTHS_MM = (100, 150, 200, 297, 600, 1000)
DEFAULT_LENGTH_MM = 200


@dataclass(frozen=True)
class Option:
    keyword: str
    label: str
    slot: int
    choices: tuple[tuple[str, str], ...]  # in slot-value order; the first is the default


def _choices(choices: dict[str, str]) -> tuple[tuple[str, str], ...]:
    return tuple((key.capitalize(), label) for key, label in choices.items())


def tuning_options(tuning: Tuning) -> list[str]:
    """What to tell lpadmin so that ``tuning`` becomes the queue's default."""
    if tuning.normal:
        return []
    return [f"InkDarkness={tuning.darkness.capitalize()}", f"InkSpeed={tuning.speed.capitalize()}",
            f"InkCommands={tuning.commands.capitalize()}"]


OPTIONS = (
    Option("InkDither", "Picture Style", SLOT_DITHER, (
        ("Atkinson", "Crisp (Atkinson)"),
        ("Floyd", "Smooth (Floyd-Steinberg)"),
        ("Ordered", "Retro (Ordered)"),
        ("Threshold", "Pure Black and White"),
    )),
    Option("InkTrim", "Save Paper", SLOT_TRIM, (
        ("All", "Skip Blank Space Above and Below"),
        ("End", "Skip Blank Space Below"),
        ("None", "Print Full Page Length"),
    )),
    Option("InkFeed", "Feed After Printing", SLOT_FEED, (
        ("Normal", "Normal (12 mm)"),
        ("None", "None"),
        ("Short", "Short (5 mm)"),
        ("Long", "Long (25 mm)"),
    )),
    Option("InkCut", "Cut Paper", SLOT_CUT, (
        ("Never", "Never (Tear by Hand)"),
        ("Job", "After Each Job"),
        ("Page", "After Each Page"),
    )),
    Option("InkDarkness", "Darkness", SLOT_DARKNESS, _choices(DARKNESS)),
    Option("InkSpeed", "Speed", SLOT_SPEED, _choices(SPEED)),
    Option("InkCommands", "Darkness and Speed Commands", SLOT_COMMANDS, _choices(COMMANDS)),
)


def ppd_name(paper: Paper) -> str:
    return f"inkless-{paper.id}.ppd"


def device_id(paper: Paper) -> str:
    """What our backend reports, so setup tools pick the right PPD."""
    return f"MFG:Inkless;MDL:{paper.id} Thermal Printer;CMD:ESCPOS;"


def _pt(mm: float) -> str:
    return f"{mm * 72 / 25.4:.2f}"


def generate(paper: Paper) -> str:
    roll = ROLL_WIDTH_MM[paper.id]
    margin = (roll - paper.width_mm) / 2
    left, right, width = _pt(margin), _pt(roll - margin), _pt(roll)
    model = f"Inkless {paper.id} Thermal Printer"
    pages = [(f"{roll}x{n}mm", f"{roll} x {n} mm", _pt(n)) for n in PAGE_LENGTHS_MM]
    default = f"{roll}x{DEFAULT_LENGTH_MM}mm"

    out = [
        '*PPD-Adobe: "4.3"',
        '*FormatVersion: "4.3"',
        f'*FileVersion: "{__version__}"',
        "*LanguageVersion: English",
        "*LanguageEncoding: ISOLatin1",
        f'*PCFileName: "INKLES{roll}.PPD"',
        '*Manufacturer: "Inkless"',
        f'*Product: "({model})"',
        f'*ModelName: "{model}"',
        f'*ShortNickName: "{model}"',
        f'*NickName: "{model}, {__version__}"',
        f'*1284DeviceID: "{device_id(paper)}"',
        '*PSVersion: "(3010.000) 0"',
        '*LanguageLevel: "3"',
        "*ColorDevice: False",
        "*DefaultColorSpace: Gray",
        "*FileSystem: False",
        "*Throughput: \"1\"",
        "*LandscapeOrientation: Plus90",
        "*TTRasterizer: Type42",
        "*cupsVersion: 2.2",
        "*cupsModelNumber: 0",
        "*cupsManualCopies: True",
        '*cupsFilter: "application/vnd.cups-raster 0 rastertoinkless"',
        "*cupsLanguages: \"en\"",
        "",
    ]
    for keyword, value in (("PageSize", "PageSize"), ("PageRegion", "PageRegion")):
        out += [f"*OpenUI *{keyword}/Paper Size: PickOne",
                f"*OrderDependency: 10 AnySetup *{keyword}",
                f"*Default{value}: {default}"]
        out += [f'*{keyword} {name}/{label}: "<</PageSize[{width} {h}]/ImagingBBox null>>'
                'setpagedevice"' for name, label, h in pages]
        out += [f"*CloseUI: *{keyword}", ""]
    out.append(f"*DefaultImageableArea: {default}")
    out += [f'*ImageableArea {name}/{label}: "{left} 0 {right} {h}"' for name, label, h in pages]
    out.append(f"*DefaultPaperDimension: {default}")
    out += [f'*PaperDimension {name}/{label}: "{width} {h}"' for name, label, h in pages]
    out += [
        "",
        f'*MaxMediaWidth: "{width}"',
        f'*MaxMediaHeight: "{_pt(3000)}"',
        f"*HWMargins: {left} 0 {left} 0",
        '*CustomPageSize True: "pop pop pop <</PageSize[5 -2 roll]/ImagingBBox null>>'
        'setpagedevice"',
        f"*ParamCustomPageSize Width: 1 points {_pt(20)} {width}",
        f"*ParamCustomPageSize Height: 2 points {_pt(10)} {_pt(3000)}",
        "*ParamCustomPageSize WidthOffset: 3 points 0 0",
        "*ParamCustomPageSize HeightOffset: 4 points 0 0",
        "*ParamCustomPageSize Orientation: 5 int 0 0",
        "*VariablePaperSize: True",
        "",
        "*OpenUI *Resolution/Resolution: PickOne",
        "*OrderDependency: 20 AnySetup *Resolution",
        f"*DefaultResolution: {DPI}dpi",
        f'*Resolution {DPI}dpi/{DPI} DPI: "<</HWResolution[{DPI} {DPI}]/cupsBitsPerColor 8'
        f'/cupsColorOrder 0/cupsColorSpace 18/cupsInteger{SLOT_DOTS} {paper.width_dots}>>'
        'setpagedevice"',
        "*CloseUI: *Resolution",
        "",
    ]
    for option in OPTIONS:
        out += [f"*OpenUI *{option.keyword}/{option.label}: PickOne",
                f"*OrderDependency: 30 AnySetup *{option.keyword}",
                f"*Default{option.keyword}: {option.choices[0][0]}"]
        out += [f'*{option.keyword} {key}/{label}: "<</cupsInteger{option.slot} {value}>>'
                'setpagedevice"' for value, (key, label) in enumerate(option.choices)]
        out += [f"*CloseUI: *{option.keyword}", ""]
    out += [
        "*DefaultFont: Courier",
        '*Font Courier: Standard "(1.05)" Standard ROM',
        '*Font Helvetica: Standard "(1.05)" Standard ROM',
        '*Font Times-Roman: Standard "(1.05)" Standard ROM',
        "",
    ]
    return "\n".join(out)


def write_all(directory: str) -> list[str]:
    os.makedirs(directory, exist_ok=True)
    paths = []
    for paper in PAPERS.values():
        path = os.path.join(directory, ppd_name(paper))
        with open(path, "w", encoding="ascii") as fh:
            fh.write(generate(paper))
        os.chmod(path, 0o644)
        paths.append(path)
    return paths


if __name__ == "__main__":
    print("\n".join(write_all(sys.argv[1])))
