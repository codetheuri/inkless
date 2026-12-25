"""Encoding barcodes: Code 128, EAN-13, EAN-8 and UPC-A.

The result is a string of modules, "1" for a black bar and "0" for a gap,
all equally wide. Drawing them is up to ``render.py``.
"""

from __future__ import annotations

from dataclasses import dataclass

FORMATS = {
    "code128": "Code 128",
    "ean13": "EAN-13 / ISBN",
    "ean8": "EAN-8",
    "upca": "UPC-A",
}
FORMAT_HELP = {
    "code128": "Any letters and digits, for your own labels and tickets",
    "ean13": "12 or 13 digits, on products and books",
    "ean8": "7 or 8 digits, on small products",
    "upca": "11 or 12 digits, on products in the US and Canada",
}


class BarcodeError(ValueError):
    """This can't be a barcode; the message tells the user why."""


@dataclass(frozen=True)
class Barcode:
    modules: str
    text: str  # what's in the code, including the check digit
    quiet: int  # blank modules a scanner needs on each side
    # Product codes print digits in groups: (text, first module, end module).
    # A group before 0 or after the end sits beside the bars.
    groups: tuple[tuple[str, int, int], ...] = ()
    # Ranges of modules whose bars reach down between the digits.
    guards: tuple[tuple[int, int], ...] = ()


def encode(kind: str, data: str) -> Barcode:
    """Encode ``data``. Raises BarcodeError if this kind can't hold it."""
    if kind == "code128":
        return _code128(data.strip(" \t\r\n"))
    if kind == "ean13":
        return _ean13(_digits(data, 13, "EAN-13"))
    if kind == "ean8":
        return _ean8(_digits(data, 8, "EAN-8"))
    if kind == "upca":
        return _upca(_digits(data, 12, "UPC-A"))
    raise BarcodeError(f"Unknown barcode type: {kind}")


# ------------------------------------------------------------- EAN and UPC

_LEFT = ("0001101", "0011001", "0010011", "0111101", "0100011",
         "0110001", "0101111", "0111011", "0110111", "0001011")
_RIGHT = tuple(code.translate({48: "1", 49: "0"}) for code in _LEFT)
_LEFT_EVEN = tuple(code[::-1] for code in _RIGHT)
# The first digit of an EAN-13 isn't drawn: it's in the choice of left codes.
_FIRST = ("LLLLLL", "LLGLGG", "LLGGLG", "LLGGGL", "LGLLGG",
          "LGGLLG", "LGGGLL", "LGLGLG", "LGLGGL", "LGGLGL")


def check_digit(digits: str) -> str:
    """The last digit of an EAN or UPC code, from the digits before it."""
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(digits)))
    return str(-total % 10)


def _digits(data: str, length: int, name: str) -> str:
    """Clean up a typed number, and add or verify its check digit."""
    code = "".join(c for c in data if not c.isspace() and c != "-")
    if not (code.isascii() and code.isdigit()):
        raise BarcodeError(f"{name} codes can only have digits.")
    if len(code) == length - 1:
        return code + check_digit(code)
    if len(code) != length:
        raise BarcodeError(
            f"{name} codes have {length} digits, or {length - 1} to have the last one added. "
            f"This has {len(code)}.")
    expected = check_digit(code[:-1])
    if code[-1] != expected:
        raise BarcodeError(f"There's a typo in this number: it should end in {expected}, "
                           f"not {code[-1]}.")
    return code


def _ean13_bars(code: str) -> str:
    left = "".join((_LEFT if side == "L" else _LEFT_EVEN)[int(d)]
                   for d, side in zip(code[1:7], _FIRST[int(code[0])]))
    right = "".join(_RIGHT[int(d)] for d in code[7:])
    return f"101{left}01010{right}101"


def _ean13(code: str) -> Barcode:
    return Barcode(_ean13_bars(code), code, quiet=11,
                   groups=((code[0], -9, -1), (code[1:7], 3, 45), (code[7:], 50, 92)),
                   guards=((0, 3), (45, 50), (92, 95)))


def _upca(code: str) -> Barcode:
    # The same bars as an EAN-13 that starts with 0, with the digits laid out
    # the American way: the outer two beside the bars.
    return Barcode(_ean13_bars("0" + code), code, quiet=9,
                   groups=((code[0], -9, -1), (code[1:6], 10, 45), (code[6:11], 50, 85),
                           (code[11], 96, 104)),
                   guards=((0, 10), (45, 50), (85, 95)))


def _ean8(code: str) -> Barcode:
    left = "".join(_LEFT[int(d)] for d in code[:4])
    right = "".join(_RIGHT[int(d)] for d in code[4:])
    return Barcode(f"101{left}01010{right}101", code, quiet=7,
                   groups=((code[:4], 3, 31), (code[4:], 36, 64)),
                   guards=((0, 3), (31, 36), (64, 67)))


# ---------------------------------------------------------------- Code 128

# Widths of the bars and gaps of each symbol, starting with a bar.
_CODE128 = (
    "212222 222122 222221 121223 121322 131222 122213 122312 132212 221213 221312 231212 "
    "112232 122132 122231 113222 123122 123221 223211 221132 221231 213212 223112 312131 "
    "311222 321122 321221 312212 322112 322211 212123 212321 232121 111323 131123 131321 "
    "112313 132113 132311 211313 231113 231311 112133 112331 132131 113123 113321 133121 "
    "313121 211331 231131 213113 213311 213131 311123 311321 331121 312113 312311 332111 "
    "314111 221411 431111 111224 111422 121124 121421 141122 141221 112214 112412 122114 "
    "122411 142112 142211 241211 221114 413111 241112 134111 111242 121142 121241 114212 "
    "124112 124211 411212 421112 421211 212141 214121 412121 111143 111341 131141 114113 "
    "114311 411113 411311 113141 114131 311141 411131 211412 211214 211232 2331112"
).split()
_START = {"A": 103, "B": 104, "C": 105}
_SWITCH = {"A": 101, "B": 100, "C": 99}
_STOP = 106
_MAX_CODE128 = 200  # characters; far more than fits on any receipt


def _symbol(text: str, i: int, table: str) -> tuple[int, int] | None:
    """The symbol for text[i:] in one of Code 128's three tables, and how many
    characters it covers. A has capitals and control codes, B has capitals and
    small letters, C has pairs of digits."""
    if table == "C":
        pair = text[i:i + 2]
        return (int(pair), 2) if len(pair) == 2 and pair.isdigit() else None
    code = ord(text[i])
    if 32 <= code < 96:
        return code - 32, 1
    if table == "A":
        return (code + 64, 1) if code < 32 else None
    return (code - 32, 1) if code >= 96 else None


def _code128_symbols(text: str) -> list[int]:
    """The shortest sequence of symbols, worked out from the end backwards."""
    # after[i][table] = (count, (symbol, (symbol, ...))) for the text from i on,
    # once the scanner is in that table.
    after: list[dict[str, tuple[int, tuple]]] = [{} for _ in range(len(text) + 1)]
    after[len(text)] = {table: (0, ()) for table in "BAC"}
    direct = after[len(text)]
    for i in range(len(text) - 1, -1, -1):
        direct = {}  # without switching tables first
        for table in "BAC":
            if found := _symbol(text, i, table):
                symbol, length = found
                count, rest = after[i + length][table]
                direct[table] = (count + 1, (symbol, rest))
        best = min(direct, key=lambda t: direct[t][0])
        count, symbols = direct[best]
        switched = (count + 1, (_SWITCH[best], symbols))
        for table in "BAC":
            stay = direct.get(table)
            after[i][table] = stay if stay and stay[0] <= switched[0] else switched
    first = min(direct, key=lambda t: direct[t][0])
    result, rest = [_START[first]], direct[first][1]
    while rest:
        symbol, rest = rest
        result.append(symbol)
    return result


def _code128(text: str) -> Barcode:
    if not text:
        raise BarcodeError("There's nothing to encode.")
    if not text.isascii():
        bad = next(c for c in text if not c.isascii())
        raise BarcodeError(f"Code 128 can't hold “{bad}”. Use plain letters, digits and symbols, "
                           "or a QR code.")
    if len(text) > _MAX_CODE128:
        raise BarcodeError("This is too long for a barcode. Use a QR code instead.")
    symbols = _code128_symbols(text)
    check = (symbols[0] + sum(i * s for i, s in enumerate(symbols))) % 103
    modules = "".join(
        ("1" if i % 2 == 0 else "0") * int(width)
        for symbol in (*symbols, check, _STOP)
        for i, width in enumerate(_CODE128[symbol])
    )
    return Barcode(modules, text, quiet=10)
