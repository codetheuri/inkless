#!/usr/bin/env bash
# Removes everything install.sh installed. Your settings and saved documents
# (~/.config/inkless, ~/.local/state/inkless) are left alone.
set -euo pipefail

PREFIX="${PREFIX:-/usr/local}"
LIB="$PREFIX/lib/inkless"
MANIFEST="$LIB/installed-files.txt"

if [ "$(id -u)" -ne 0 ]; then
  exec sudo PREFIX="$PREFIX" bash "$0" "$@"
fi

if [ ! -f "$MANIFEST" ]; then
  echo "Inkless doesn't seem to be installed under $PREFIX." >&2
  exit 1
fi

while IFS= read -r file; do
  [ -n "$file" ] || continue
  # Leave files that a later .deb install has taken over.
  if command -v dpkg >/dev/null && dpkg -S "$file" >/dev/null 2>&1; then continue; fi
  rm -f -- "$file"
done < "$MANIFEST"
rm -rf -- "$LIB"

command -v udevadm >/dev/null && udevadm control --reload-rules || true
command -v update-desktop-database >/dev/null && update-desktop-database -q "$PREFIX/share/applications" || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t -f "$PREFIX/share/icons/hicolor" || true

if command -v lpstat >/dev/null && LC_ALL=C lpstat -v 2>/dev/null | grep -q ': inkless://'; then
  echo "These system printers used Inkless and won't work anymore. Remove them with: sudo lpadmin -x NAME"
  LC_ALL=C lpstat -v | sed -n 's/^device for \(.*\): inkless:.*/    \1/p'
fi
rmdir "$PREFIX/share/ppd/inkless" 2>/dev/null || true
echo "Inkless has been removed. Your settings in ~/.config/inkless were kept."
