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

APP_ID="io.github.codetheuri.Inkless"
PREFIX="${PREFIX:-/usr/local}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIB="$PREFIX/lib/inkless"
RULE="/etc/udev/rules.d/60-inkless.rules"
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
rm -rf "$LIB/inkless"
mkdir -p "$LIB" "$PREFIX/bin" "$PREFIX/share/applications" \
         "$PREFIX/share/icons/hicolor/scalable/apps" "$PREFIX/share/icons/hicolor/symbolic/apps"
cp -r "$HERE/inkless" "$LIB/inkless"
find "$LIB/inkless" -name '__pycache__' -type d -prune -exec rm -rf {} +
"$PYTHON" -m compileall -q "$LIB/inkless" >/dev/null || true
: > "$MANIFEST"

cat > "$PREFIX/bin/inkless" <<EOF
#!/bin/sh
# Inkless launcher (installed by install.sh)
exec "$PYTHON" -c 'import sys; sys.path.insert(0, "$LIB"); from inkless.cli import main; sys.exit(main())' "\$@"
EOF
chmod 755 "$PREFIX/bin/inkless"
echo "$PREFIX/bin/inkless" >> "$MANIFEST"
ok "Command: inkless"

install -m 644 "$HERE/inkless/data/$APP_ID.desktop" "$PREFIX/share/applications/$APP_ID.desktop"
echo "$PREFIX/share/applications/$APP_ID.desktop" >> "$MANIFEST"
install -m 644 "$HERE/inkless/data/icons/hicolor/scalable/apps/$APP_ID.svg" \
               "$PREFIX/share/icons/hicolor/scalable/apps/$APP_ID.svg"
echo "$PREFIX/share/icons/hicolor/scalable/apps/$APP_ID.svg" >> "$MANIFEST"
for icon in "$HERE"/inkless/data/icons/hicolor/symbolic/apps/*.svg; do
  install -m 644 "$icon" "$PREFIX/share/icons/hicolor/symbolic/apps/"
  echo "$PREFIX/share/icons/hicolor/symbolic/apps/$(basename "$icon")" >> "$MANIFEST"
done
command -v update-desktop-database >/dev/null && update-desktop-database -q "$PREFIX/share/applications" || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t -f "$PREFIX/share/icons/hicolor" || true
ok "App menu entry and icon"

# ------------------------------------------------------------ USB access
if [ "$WITH_UDEV" -eq 1 ]; then
  install -m 644 "$HERE/inkless/data/60-inkless.rules" "$RULE"
  echo "$RULE" >> "$MANIFEST"
  if command -v udevadm >/dev/null; then
    udevadm control --reload-rules
    udevadm trigger --subsystem-match=usbmisc --action=change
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
echo "To remove it later: sudo $HERE/uninstall.sh"
