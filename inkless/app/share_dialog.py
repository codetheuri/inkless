"""The "Share on Your Network" dialog: on or off, and what's in the way."""

from __future__ import annotations

import threading
from dataclasses import dataclass

from gi.repository import Adw, GLib, Gtk

from ..core import service
from ..core.transport import PrinterError, PrinterInfo
from ..ipp import SHARE_PORT, discovery, sharing


@dataclass(frozen=True)
class _State:
    share: sharing.Share | None  # None when sharing is off
    address: str | None
    discovery: str
    firewall: str | None

    @classmethod
    def look(cls) -> _State:
        on = service.active(service.SHARE)
        return cls(sharing.load() if on else None, sharing.local_address(), discovery.state(),
                   sharing.firewall_command())


class ShareDialog(Adw.Dialog):
    def __init__(self, printer: PrinterInfo | None, paper_id: str) -> None:
        super().__init__(title="Share on Your Network", content_width=460,
                         content_height=500)
        self._printer, self._paper_id = printer, paper_id
        self._busy = False

        self.switch = Adw.SwitchRow(title="Let Phones and Computers Print", sensitive=False,
                                    use_markup=False)
        self.switch.connect("notify::active", self._on_switched)
        self.other = self._row("Shared Printer", "Share Chosen Printer", self._share_chosen)
        main = Adw.PreferencesGroup(
            description="Everyone on the same network can print while this is on, also on public "
                        "Wi-Fi. Prints are sent without encryption.")
        main.add(self.switch)
        main.add(self.other)

        self.discovery = self._row("Devices Can't Find It Yet", "Turn On",
                                   lambda _b: self._run(discovery.turn_on))
        self.firewall = self._row("Your Firewall May Block It", "Copy Command",
                                  lambda _b: self._copy(self._state.firewall))
        self.problems = Adw.PreferencesGroup(visible=False)
        self.problems.add(self.discovery)
        self.problems.add(self.firewall)

        self.name = Adw.ActionRow(title="Look For", use_markup=False, css_classes=["property"])
        self.by_hand = self._row("Not in the List? Add This Address", "Copy",
                                 lambda _b: self._copy(self.by_hand.get_subtitle()))
        self.by_hand.add_css_class("property")
        self.usage = Adw.PreferencesGroup(
            title="How to Print",
            description="On your phone, open a page or picture and choose Print, often under "
                        "Share. On a computer, press Ctrl+P.")
        self.usage.add(self.name)
        self.usage.add(self.by_hand)

        page = Adw.PreferencesPage()
        for group in (main, self.problems, self.usage):
            page.add(group)
        self.toasts = Adw.ToastOverlay(child=page)
        view = Adw.ToolbarView(content=self.toasts)
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        self._run(None)

    @staticmethod
    def _row(title: str, button: str, callback) -> Adw.ActionRow:
        row = Adw.ActionRow(title=title, use_markup=False, visible=False, subtitle_selectable=True)
        action = Gtk.Button(label=button, valign=Gtk.Align.CENTER)
        action.connect("clicked", callback)
        row.add_suffix(action)
        row.button = action
        return row

    def _copy(self, text: str) -> None:
        self.get_clipboard().set(text)
        self.toasts.add_toast(Adw.Toast(title="Copied"))

    def _on_switched(self, _row, _param) -> None:
        if not self._busy:
            if self.switch.get_active():
                self._share_chosen()
            else:
                self._run(sharing.turn_off)

    def _share_chosen(self, _button=None) -> None:
        self._run(lambda: sharing.turn_on(self._printer, self._paper_id))

    def _run(self, change) -> None:
        """Change something (or only look around) without freezing the app."""
        self._busy = True
        self.switch.set_sensitive(False)

        def work() -> None:
            error = None
            try:
                if change:
                    change()
            except PrinterError as exc:
                error = str(exc)
            GLib.idle_add(self._show, _State.look(), error)

        threading.Thread(target=work, daemon=True).start()

    def _show(self, state: _State, error: str | None = None) -> bool:
        self._state = state
        share, chosen = state.share, self._printer
        self.switch.set_active(share is not None)
        self.switch.set_sensitive(share is not None or chosen is not None)
        self.switch.set_subtitle(
            "Starts when you log in" if share else
            f"Shares “{chosen.name}”" if chosen else "Choose a printer in Inkless first")

        differs = share is not None and chosen is not None and not sharing.is_shared(
            share, chosen, self._paper_id)
        self.other.set_visible(differs)
        if differs:
            self.other.set_subtitle(f"{share.name}, {share.paper}")
            self.other.button.set_label(f"Share {chosen.name[:20]}, {self._paper_id}")

        unseen = share is not None and state.discovery != discovery.RUNNING
        missing = state.discovery == discovery.MISSING
        self.discovery.set_visible(unseen)
        self.discovery.button.set_visible(not missing)
        self.discovery.set_subtitle("Install the package avahi-daemon." if missing else
                                    "Network discovery (Avahi) is off on this computer.")
        blocked = share is not None and state.firewall is not None
        self.firewall.set_visible(blocked)
        self.firewall.set_subtitle(state.firewall or "")
        self.problems.set_visible(unseen or blocked)

        self.usage.set_sensitive(share is not None)
        self.name.set_visible(share is not None)
        self.name.set_subtitle(share.title if share else "")
        self.by_hand.set_visible(True)
        self.by_hand.button.set_visible(state.address is not None)
        self.by_hand.set_subtitle(f"{state.address}:{SHARE_PORT}" if state.address else
                                  "This computer isn't on a local network right now.")
        self._busy = False
        if error:
            self.toasts.add_toast(Adw.Toast(title=error, timeout=8, use_markup=False))
        return False
