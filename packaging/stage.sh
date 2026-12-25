#!/usr/bin/env bash
# Copies every file Inkless installs into place and prints their paths.
# Shared by install.sh and build-deb.sh, so both install the same thing.
#
#   DESTDIR   staging root (empty = the live system)
#   PREFIX    /usr/local or /usr
#   PYTHON    interpreter for the installed programs
#   UDEV_DIR  where the USB permission rule goes (empty = skip it)
#   CUPS_DIR  CUPS program directory (empty = skip the printer driver)
set -euo pipefail

DESTDIR="${DESTDIR:-}"
PREFIX="${PREFIX:-/usr/local}"
PYTHON="${PYTHON:-/usr/bin/python3}"
UDEV_DIR="${UDEV_DIR-/etc/udev/rules.d}"
CUPS_DIR="${CUPS_DIR-/usr/lib/cups}"

APP_ID="io.github.codetheuri.Inkless"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA="$SRC/inkless/data"
LIB="$PREFIX/lib/inkless"

put() { # mode, source, destination
  install -D -m "$1" "$2" "$DESTDIR$3"
  echo "$3"
}

program() { # destination, module
  mkdir -p "$DESTDIR$(dirname "$1")"
  # -I keeps the current folder and user settings off Python's search path.
  cat > "$DESTDIR$1" <<PY
#!$PYTHON -I
import sys

sys.path.insert(0, "$LIB")
from $2 import main

sys.exit(main())
PY
  chmod 755 "$DESTDIR$1"
  echo "$1"
}

# The Python package.
rm -rf "$DESTDIR$LIB/inkless"
while IFS= read -r file; do
  install -D -m 644 "$SRC/$file" "$DESTDIR$LIB/$file"
done < <(cd "$SRC" && find inkless -type f -not -path '*/__pycache__/*' | sort)

program "$PREFIX/bin/inkless" inkless.cli
put 644 "$DATA/$APP_ID.desktop" "$PREFIX/share/applications/$APP_ID.desktop"
for kind in scalable symbolic; do
  for icon in "$DATA/icons/hicolor/$kind/apps/"*.svg; do
    put 644 "$icon" "$PREFIX/share/icons/hicolor/$kind/apps/$(basename "$icon")"
  done
done

# Off until the user turns on web printing or sharing, or adds a driverless printer.
mkdir -p "$DESTDIR$LIB"
for unit in inkless-web.service inkless-ipp.service inkless-share.service; do
  sed "s#@BINDIR@#$PREFIX/bin#" "$DATA/$unit" > "$DESTDIR$LIB/$unit"
  put 644 "$DESTDIR$LIB/$unit" "$PREFIX/lib/systemd/user/$unit"
  rm "$DESTDIR$LIB/$unit"
done

if [ -n "$CUPS_DIR" ]; then
  # CUPS only runs programs that nobody but root can modify. Mode 755 also
  # tells it to run the backend as the unprivileged "lp" user.
  program "$CUPS_DIR/filter/rastertoinkless" inkless.driver.filter
  program "$CUPS_DIR/backend/inkless" inkless.driver.backend
  (cd "$SRC" && PYTHONDONTWRITEBYTECODE=1 "$PYTHON" -m inkless.driver.ppd "$DESTDIR$PREFIX/share/ppd/inkless") |
    while IFS= read -r file; do echo "${file#"$DESTDIR"}"; done
fi

if [ -n "$UDEV_DIR" ]; then
  put 644 "$DATA/60-inkless.rules" "$UDEV_DIR/60-inkless.rules"
fi
