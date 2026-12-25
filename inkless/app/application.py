"""The Adw.Application: one window, app-wide actions, styling and icons."""

from __future__ import annotations

import sys
from importlib import resources

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, Gtk  # noqa: E402

from .. import APP_ID, APP_NAME, __version__  # noqa: E402


class InklessApplication(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_OPEN)
        self.set_resource_base_path(None)

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        Gtk.Window.set_default_icon_name(APP_ID)
        display = Gdk.Display.get_default()

        data = resources.files("inkless.data")
        icons = Gtk.IconTheme.get_for_display(display)
        # Lets the app find its own icons when run from the source tree.
        for folder in ("scalable/apps", "symbolic/apps"):
            icons.add_search_path(str(data.joinpath("icons", "hicolor", *folder.split("/"))))

        css = Gtk.CssProvider()
        css.load_from_string(data.joinpath("style.css").read_text(encoding="utf-8"))
        Gtk.StyleContext.add_provider_for_display(
            display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        for name, callback, accels in (
            ("quit", lambda *_: self.quit(), ["<Control>q"]),
            ("about", lambda *_: self.show_about(), []),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.add_action(action)
            if accels:
                self.set_accels_for_action(f"app.{name}", accels)

    def do_activate(self) -> None:
        window = self.get_active_window()
        if window is None:
            from .window import MainWindow

            window = MainWindow(self)
        window.present()

    def do_open(self, files, _n_files, _hint) -> None:
        self.do_activate()
        self.get_active_window().open_files(list(files))

    def show_about(self) -> None:
        about = Adw.AboutDialog(
            application_name=APP_NAME,
            application_icon=APP_ID,
            version=__version__,
            developer_name="The Inkless contributors",
            comments="Print receipts, labels, photos, QR codes and barcodes on thermal printers. "
                     "No ink, no drivers, no fuss.",
            license_type=Gtk.License.MIT_X11,
        )
        about.present(self.get_active_window())


def run(argv: list[str] | None = None) -> int:
    return InklessApplication().run(argv if argv is not None else sys.argv)
