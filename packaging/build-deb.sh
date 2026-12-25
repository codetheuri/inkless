#!/usr/bin/env bash
# Builds dist/inkless_VERSION_all.deb. Needs only dpkg-deb and Python with
# Pillow; no root.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="$(dirname "$HERE")"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$SRC/inkless/__init__.py")"
MAINTAINER="${DEB_MAINTAINER:-codetheuri <codetheuri@users.noreply.github.com>}"
ROOT="$(mktemp -d)"
trap 'rm -rf "$ROOT"' EXIT
umask 022
chmod 755 "$ROOT"

DESTDIR="$ROOT" PREFIX=/usr PYTHON=/usr/bin/python3 UDEV_DIR=/usr/lib/udev/rules.d \
  bash "$HERE/stage.sh" > /dev/null

DOC="$ROOT/usr/share/doc/inkless"
mkdir -p "$DOC" "$ROOT/DEBIAN"
{
  echo "Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/"
  echo "Upstream-Name: Inkless"
  echo "Source: https://github.com/codetheuri/inkless"
  echo
  echo "Files: *"
  echo "Copyright: 2026 The Inkless contributors"
  echo "License: Expat"
  sed -n '5,$p' "$SRC/LICENSE" | sed 's/^$/./; s/^/ /'
} > "$DOC/copyright"
chmod 644 "$DOC/copyright"

cat > "$ROOT/DEBIAN/control" <<CONTROL
Package: inkless
Version: $VERSION
Architecture: all
Maintainer: $MAINTAINER
Installed-Size: $(du -sk --exclude=DEBIAN "$ROOT" | cut -f1)
Section: utils
Priority: optional
Homepage: https://github.com/codetheuri/inkless
Depends: python3 (>= 3.10), python3-gi, python3-gi-cairo, python3-pil, python3-qrcode, gir1.2-gtk-4.0 (>= 4.12), gir1.2-adw-1 (>= 1.5)
Recommends: cups, cups-filters, bluez, avahi-daemon, pkexec | policykit-1
Description: friendly printing for thermal receipt printers
 Prints receipts, labels, photos, QR codes and barcodes on 58 mm and 80 mm
 ESC/POS thermal printers, over USB or Bluetooth.
 .
 Includes a desktop app with an exact live preview, a command line tool, a
 CUPS driver that lets every other app print on the same printer, optional
 sharing with phones and computers on the local network, and an optional local
 web API for printing from websites.
CONTROL

cat > "$ROOT/DEBIAN/postinst" <<'SCRIPT'
#!/bin/sh
set -e
if [ "$1" = configure ]; then
  if command -v py3compile >/dev/null; then
    py3compile -p inkless || true
  fi
  if [ -d /run/udev ] && command -v udevadm >/dev/null; then
    udevadm control --reload-rules || true
    udevadm trigger --subsystem-match=usbmisc --action=change || true
  fi
fi
SCRIPT
cat > "$ROOT/DEBIAN/prerm" <<'SCRIPT'
#!/bin/sh
set -e
if command -v py3clean >/dev/null; then
  py3clean -p inkless || true
else
  find /usr/lib/inkless -name __pycache__ -type d -prune -exec rm -rf {} + || true
fi
SCRIPT
chmod 755 "$ROOT/DEBIAN/postinst" "$ROOT/DEBIAN/prerm"
(cd "$ROOT" && find usr -type f -print0 | sort -z | xargs -0 md5sum) > "$ROOT/DEBIAN/md5sums"

mkdir -p "$SRC/dist"
DEB="$SRC/dist/inkless_${VERSION}_all.deb"
dpkg-deb --root-owner-group -Zxz --build "$ROOT" "$DEB" >/dev/null
echo "$DEB"
