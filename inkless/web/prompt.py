"""The "Allow this website to print?" question.

The server has no windows of its own, so it runs this as a separate process.
Exit code 0 means the user clicked Allow; anything else means no.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ANSWER_SECONDS = 120


DESKTOP_VARIABLES = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XAUTHLOCALHOSTNAME",
                     "XDG_CURRENT_DESKTOP", "XDG_SESSION_TYPE", "GTK_THEME")


def _environment() -> dict[str, str]:
    """Our environment, plus where the desktop is.

    The background service can start before the desktop does. The desktop then
    tells systemd its address, but only programs started later inherit it.
    """
    env = dict(os.environ)
    if env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"):
        return env
    try:
        output = subprocess.run(["systemctl", "--user", "show-environment"],
                                capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return env
    for line in output.splitlines():
        name, _, value = line.partition("=")
        if name in DESKTOP_VARIABLES:
            env[name] = value
    return env


def ask(origin: str) -> bool:
    root = str(Path(__file__).resolve().parents[2])
    code = ("import sys; sys.path.insert(0, sys.argv[1]); "
            "from inkless.web.prompt import show; sys.exit(show(sys.argv[2]))")
    try:
        result = subprocess.run([sys.executable, "-I", "-c", code, root, origin],
                                timeout=ANSWER_SECONDS, stdin=subprocess.DEVNULL,
                                env=_environment())
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def can_ask() -> bool:
    env = _environment()
    return bool(env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"))


def show(origin: str) -> int:
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gio, GLib, Gtk

    answer = 1
    app = Adw.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)

    def on_activate(app) -> None:
        window = Adw.ApplicationWindow(application=app, title="Inkless", default_width=440,
                                       resizable=False)
        page = Adw.StatusPage(icon_name="printer-symbolic", title="Allow This Website to Print?",
                              description=GLib.markup_escape_text(
                                  f"{origin}\n\nIt will be able to print on your receipt printer "
                                  "at any time. You can remove it later in Inkless."))
        buttons = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER, homogeneous=True)
        deny = Gtk.Button(label="Don't Allow", css_classes=["pill"])
        allow = Gtk.Button(label="Allow", css_classes=["pill", "suggested-action"],
                           sensitive=False)

        def finish(code: int) -> None:
            nonlocal answer
            answer = code
            window.close()

        deny.connect("clicked", lambda _b: finish(1))
        allow.connect("clicked", lambda _b: finish(0))
        # The window can pop up while someone is typing or clicking elsewhere,
        # so Allow only starts working after a moment.
        GLib.timeout_add(800, lambda: (allow.set_sensitive(True), False)[1])
        buttons.append(deny)
        buttons.append(allow)
        page.set_child(buttons)
        view = Adw.ToolbarView(content=page)
        view.add_top_bar(Adw.HeaderBar())
        window.set_content(view)
        window.set_focus(deny)
        window.present()

    app.connect("activate", on_activate)
    app.run([])
    return answer
