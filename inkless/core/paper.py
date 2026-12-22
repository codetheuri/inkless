"""Paper sizes and unit conversion.

Thermal printers print a fixed number of dots per line. Almost all of them
print at 203 dots per inch (8 dots per millimetre), so a 58 mm roll has a
384-dot (48 mm) printable line and an 80 mm roll has a 576-dot one.
"""

from __future__ import annotations

from dataclasses import dataclass

DPI = 203
MM_PER_INCH = 25.4


@dataclass(frozen=True)
class Paper:
    id: str
    label: str
    width_dots: int
    dpi: int = DPI

    @property
    def width_mm(self) -> float:
        return self.to_mm(self.width_dots)

    def mm(self, millimetres: float) -> int:
        """Millimetres to dots."""
        return max(0, round(millimetres * self.dpi / MM_PER_INCH))

    def to_mm(self, dots: int) -> float:
        """Dots to millimetres."""
        return dots * MM_PER_INCH / self.dpi


PAPERS: dict[str, Paper] = {
    p.id: p
    for p in (
        Paper("58mm", "58 mm roll", 384),
        Paper("80mm", "80 mm roll", 576),
    )
}
DEFAULT_PAPER = "58mm"


def get_paper(paper_id: str | None) -> Paper:
    return PAPERS.get(paper_id or DEFAULT_PAPER, PAPERS[DEFAULT_PAPER])
