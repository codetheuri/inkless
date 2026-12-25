"""The printer chip in the header bar: shows the chosen printer and its
status, and opens a list of every printer Inkless can see."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk, Pango  # noqa: E402

from ..core.transport import PrinterInfo  # noqa: E402

LEVELS = ("none", "ready", "busy", "warning", "error")


@dataclass
class Status:
    level: str  # one of LEVELS
    text: str


class PrinterButton(Gtk.MenuButton):
    def __init__(
        self,
        on_select: Callable[[PrinterInfo], None],
        on_scan: Callable[[], None],
        on_forget: Callable[[PrinterInfo], None],
        on_fix: Callable[[], None],
    ) -> None:
        super().__init__(tooltip_text="Choose a printer")
        self.add_css_class("printer-chip")
        self._on_select = on_select
        self._on_forget = on_forget
        self._printers: list[PrinterInfo] = []
        self._row_info: dict[Gtk.ListBoxRow, PrinterInfo] = {}

        self.dot = Gtk.Box(css_classes=["status-dot"], valign=Gtk.Align.CENTER)
        self.name_label = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END,
                                    max_width_chars=20, css_classes=["chip-title"])
        self.status_label = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END,
                                      max_width_chars=24, css_classes=["chip-subtitle"])
        labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER)
        labels.append(self.name_label)
        labels.append(self.status_label)
        chip = Gtk.Box(spacing=10)
        chip.append(self.dot)
        chip.append(labels)
        chip.append(Gtk.Image.new_from_icon_name("pan-down-symbolic"))
        self.set_child(chip)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                          margin_top=12, margin_bottom=12, margin_start=12, margin_end=12)
        content.set_size_request(360, -1)
        content.append(Gtk.Label(label="Printers", xalign=0, css_classes=["heading"]))

        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
        self.list.connect("row-activated", self._row_activated)
        content.append(self.list)

        self.empty = Gtk.Label(
            label="No printers yet. Plug one in with a USB cable, or search for "
                  "Bluetooth printers below.",
            wrap=True, xalign=0, css_classes=["dim-label"],
        )
        content.append(self.empty)

        self.fix_button = Gtk.Button(label="Fix USB Permissions…", css_classes=["suggested-action"])
        self.fix_button.connect("clicked", lambda _b: (self.popdown(), on_fix()))
        content.append(self.fix_button)

        self.scan_spinner = Gtk.Spinner()
        self.scan_label = Gtk.Label(label="Search for Bluetooth Printers")
        scan_box = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        scan_box.append(Gtk.Image.new_from_icon_name("bluetooth-symbolic"))
        scan_box.append(self.scan_label)
        scan_box.append(self.scan_spinner)
        self.scan_button = Gtk.Button(child=scan_box)
        self.scan_button.connect("clicked", lambda _b: on_scan())
        content.append(self.scan_button)

        hint = Gtk.Label(
            label="Bluetooth tip: a printer accepts one device at a time. "
                  "Disconnect your phone from it first.",
            wrap=True, xalign=0, css_classes=["dim-label", "caption"],
        )
        content.append(hint)
        self.set_popover(Gtk.Popover(child=content))

    def update(
        self,
        printers: list[PrinterInfo],
        selected: PrinterInfo | None,
        status: Status,
        scanning: bool,
    ) -> None:
        self._printers = list(printers)

        for level in LEVELS:
            self.dot.remove_css_class(level)
        self.dot.add_css_class(status.level)
        if selected is None:
            self.name_label.set_label("No printer")
            self.status_label.set_label("Click to set one up")
        else:
            self.name_label.set_label(selected.name)
            self.status_label.set_label(f"{selected.connection} · {status.text}")

        self.list.remove_all()
        self._row_info = {}
        for info in printers:
            self.list.append(self._make_row(info, selected, status))
        self.list.set_visible(bool(printers))
        self.empty.set_visible(not printers)
        self.fix_button.set_visible(any(p.kind == "usb" and not p.accessible for p in printers))

        self.scan_button.set_sensitive(not scanning)
        self.scan_label.set_label("Searching…" if scanning else "Search for Bluetooth Printers")
        self.scan_spinner.set_visible(scanning)
        self.scan_spinner.set_spinning(scanning)

    def _make_row(self, info: PrinterInfo, selected: PrinterInfo | None, status: Status):
        row = Adw.ActionRow(activatable=True)
        row.set_use_markup(False)
        row.set_title(info.name)
        is_selected = selected is not None and info.key == selected.key
        if is_selected:
            detail = f"{info.connection} · {status.text}"
        elif info.kind == "usb" and not info.accessible:
            detail = "USB · Needs permission"
        else:
            detail = info.detail if info.wireless else f"USB · {info.address}"
        row.set_subtitle(detail)
        icon = "printer-symbolic" if info.kind == "usb" else "bluetooth-symbolic"
        row.add_prefix(Gtk.Image.new_from_icon_name(icon))
        if info.wireless:
            forget = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Forget this printer",
                                valign=Gtk.Align.CENTER, css_classes=["flat"])
            forget.connect("clicked", lambda _b: self._on_forget(info))
            row.add_suffix(forget)
        if is_selected:
            row.add_suffix(Gtk.Image.new_from_icon_name("object-select-symbolic"))
        self._row_info[row] = info
        return row

    def _row_activated(self, _list, row) -> None:
        info = self._row_info.get(row)
        if info is not None:
            self.popdown()
            self._on_select(info)
