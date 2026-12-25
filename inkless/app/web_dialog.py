"""The "Web Printing" dialog: on or off, and which websites may print."""

from __future__ import annotations

import threading

from gi.repository import Adw, GLib, Gtk

from ..core import service
from ..core.transport import PrinterError
from ..web import DEFAULT_PORT, sites


class WebDialog(Adw.Dialog):
    def __init__(self) -> None:
        super().__init__(title="Web Printing", content_width=460)
        self._site_rows: list[Gtk.Widget] = []
        self._busy = False

        self.switch = Adw.SwitchRow(
            title="Let Websites Print", sensitive=False,
            subtitle="Starts with your computer. You're asked before a new website can print.",
        )
        self.switch.connect("notify::active", self._on_switched)
        self.playground = Adw.ActionRow(
            title="Open Playground", subtitle="Try it in your browser, with code to copy",
            activatable=True, sensitive=False,
        )
        self.playground.add_suffix(Gtk.Image(icon_name="adw-external-link-symbolic"))
        self.playground.connect("activated", self._open_playground)
        main = Adw.PreferencesGroup()
        main.add(self.switch)
        main.add(self.playground)

        self.sites = Adw.PreferencesGroup(title="Allowed Websites")

        page = Adw.PreferencesPage()
        page.add(main)
        page.add(self.sites)
        self.toasts = Adw.ToastOverlay(child=page)
        view = Adw.ToolbarView(content=self.toasts)
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)

        self._show_sites()
        # The question window is a separate process, so look for new sites.
        timer = GLib.timeout_add_seconds(2, self._show_sites)
        self.connect("closed", lambda _d: GLib.source_remove(timer))
        self._run(None)

    def _show_sites(self) -> bool:
        allowed = sites.allowed()
        if self._site_rows and allowed == getattr(self, "_shown", None):
            return True
        self._shown = allowed
        for row in self._site_rows:
            self.sites.remove(row)
        self._site_rows = []
        for site in allowed:
            row = Adw.ActionRow(title=site, use_markup=False)
            button = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER,
                                tooltip_text=f"Stop {site} from printing", css_classes=["flat"])
            button.connect("clicked", self._on_remove, site)
            row.add_suffix(button)
            self._site_rows.append(row)
        if not allowed:
            self._site_rows.append(Adw.ActionRow(title="None yet", sensitive=False))
        for row in self._site_rows:
            self.sites.add(row)
        return True

    def _on_remove(self, _button, site: str) -> None:
        sites.remove(site)
        self._show_sites()

    def _open_playground(self, _row) -> None:
        launcher = Gtk.UriLauncher(uri=f"http://127.0.0.1:{DEFAULT_PORT}/")
        launcher.launch(self.get_root(), None, None)

    def _on_switched(self, _row, _param) -> None:
        if not self._busy:
            change = service.enable if self.switch.get_active() else service.disable
            self._run(lambda: change(service.WEB))

    def _run(self, change) -> None:
        """Change the service (or only look at it) without freezing the app."""
        self._busy = True
        self.switch.set_sensitive(False)

        def work() -> None:
            error = None
            try:
                if change:
                    change()
            except PrinterError as exc:
                error = str(exc)
            GLib.idle_add(self._done, service.active(service.WEB), error)

        threading.Thread(target=work, daemon=True).start()

    def _done(self, active: bool, error: str | None) -> bool:
        self.switch.set_active(active)
        self.switch.set_sensitive(True)
        self.playground.set_sensitive(active)
        self._busy = False
        if error:
            self.toasts.add_toast(Adw.Toast(title=error, timeout=8, use_markup=False))
        return False
