#!/usr/bin/env bash
# Inkless installer.
#
# Installs the app for every user of this computer under /usr/local (change
# with PREFIX=...), adds it to the app menu, and installs one udev rule so the
# person logged in can print over USB without sudo.
#
#   ./install.sh            install (asks before installing missing packages)
#   ./install.sh --yes      don't ask
#   ./install.sh --no-udev  skip the USB permission rule
set -euo pipefail

PREFIX="${PREFIX:-/usr/local}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIB="$PREFIX/lib/inkless"
ASSUME_YES=0
WITH_UDEV=1

for arg in "$@"; do
  case "$arg" in
    -y|--yes) ASSUME_YES=1 ;;
    --no-udev) WITH_UDEV=0 ;;
    -h|--help) sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $arg" >&2; exit 2 ;;
  esac
done

bold() { printf '\033[1m%s\033[0m\n' "$*"; }
ok() { printf '  \033[32m✓\033[0m %s\n' "$*"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$*"; }

if [ "$(id -u)" -ne 0 ]; then
  bold "Inkless needs administrator rights to install for all users."
  exec sudo PREFIX="$PREFIX" bash "$0" "$@"
fi

if command -v dpkg-query >/dev/null &&
   dpkg-query -W -f='${Status}' inkless 2>/dev/null | grep -q "ok installed"; then
  echo "The Inkless .deb package is already installed. Remove it first: sudo apt remove inkless" >&2
  exit 1
fi

PYTHON="$(command -v python3 || true)"
if [ -z "$PYTHON" ]; then
  echo "Python 3 is required but wasn't found." >&2
  exit 1
fi

# ------------------------------------------------------------ dependencies
bold "Checking what Inkless needs…"
missing_check() {
  "$PYTHON" - <<'EOF'
import sys
missing = []
if sys.version_info < (3, 10):
    missing.append("python>=3.10")
try:
    import gi
    for name, version in (("Gtk", "4.0"), ("Adw", "1"), ("Pango", "1.0"), ("PangoCairo", "1.0")):
        try:
            gi.require_version(name, version)
            __import__("gi.repository." + name)
        except (ValueError, ImportError):
            missing.append(name)
    from gi.repository import Adw
    if (Adw.get_major_version(), Adw.get_minor_version()) < (1, 5):
        missing.append("libadwaita>=1.5")
except ImportError:
    missing.append("gi")
for module in ("cairo", "PIL", "qrcode"):
    try:
        __import__(module)
    except ImportError:
        missing.append(module)
print(" ".join(missing))
EOF
}

MISSING="$(missing_check)"
if [ -n "$MISSING" ]; then
  warn "Missing: $MISSING"
  if command -v apt-get >/dev/null; then
    CMD="apt-get install -y python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1 python3-pil python3-qrcode"
  elif command -v dnf >/dev/null; then
    CMD="dnf install -y python3-gobject python3-cairo gtk4 libadwaita python3-pillow python3-qrcode"
  elif command -v pacman >/dev/null; then
    CMD="pacman -S --needed --noconfirm python-gobject python-cairo gtk4 libadwaita python-pillow python-qrcode"
  elif command -v zypper >/dev/null; then
    CMD="zypper install -y python3-gobject python3-gobject-cairo typelib-1_0-Gtk-4_0 typelib-1_0-Adw-1 python3-Pillow python3-qrcode"
  else
    echo "Please install PyGObject, GTK 4, libadwaita (1.5 or newer), Pillow and qrcode for Python 3, then run this again." >&2
    exit 1
  fi
  if [ "$ASSUME_YES" -eq 0 ]; then
    printf '  Install them now with:\n    %s\n  Continue? [Y/n] ' "$CMD"
    read -r answer
    case "${answer:-y}" in [Yy]*) ;; *) echo "Cancelled."; exit 1 ;; esac
  fi
  $CMD
  MISSING="$(missing_check)"
  if [ -n "$MISSING" ]; then
    echo "Still missing: $MISSING. Your distribution may be too old (Inkless needs GTK 4.12+ and libadwaita 1.5+)." >&2
    exit 1
  fi
fi
ok "All dependencies present"

# ------------------------------------------------------------ the app
bold "Installing Inkless to $PREFIX…"
MANIFEST="$LIB/installed-files.txt"
CUPS_DIR=""
for dir in /usr/lib/cups /usr/libexec/cups; do
  if [ -d "$dir/filter" ]; then CUPS_DIR="$dir"; break; fi
done
UDEV_DIR=""
if [ "$WITH_UDEV" -eq 1 ]; then UDEV_DIR=/etc/udev/rules.d; fi

umask 022
mkdir -p "$LIB"
PREFIX="$PREFIX" PYTHON="$PYTHON" CUPS_DIR="$CUPS_DIR" UDEV_DIR="$UDEV_DIR" \
  bash "$HERE/packaging/stage.sh" > "$MANIFEST"
"$PYTHON" -m compileall -q "$LIB/inkless" >/dev/null || true
if command -v update-desktop-database >/dev/null; then
  update-desktop-database -q "$PREFIX/share/applications" || true
fi
if command -v gtk-update-icon-cache >/dev/null; then
  gtk-update-icon-cache -q -t -f "$PREFIX/share/icons/hicolor" || true
fi
ok "App, app menu entry, and the “inkless” command"
if [ -n "$CUPS_DIR" ]; then
  ok "Printer driver for other apps"
else
  warn "CUPS isn't installed, so only Inkless itself can print (no Ctrl+P in other apps)"
fi

# ------------------------------------------------------------ USB access
if [ "$WITH_UDEV" -eq 1 ]; then
  if command -v udevadm >/dev/null; then
    udevadm control --reload-rules || true
    udevadm trigger --subsystem-match=usbmisc --action=change || true
    udevadm settle --timeout=5 || true
  fi
  if [ -d /run/systemd/seats ]; then
    ok "USB printers now work without sudo"
  else
    warn "This system doesn't use systemd seats. To print over USB, run:"
    warn "    sudo usermod -aG lp \$USER   (then log out and back in)"
  fi
fi

echo
bold "Done! Open “Inkless” from your app menu, or run: inkless"
echo "To print from other apps: open the menu in Inkless and choose “Use in All Apps…”"
echo "To remove it later: sudo $HERE/uninstall.sh"
