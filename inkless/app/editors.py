"""One expandable row per block, holding that block's settings."""

from __future__ import annotations

import os
from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk, Pango  # noqa: E402

from ..core.barcode import FORMAT_HELP, FORMATS  # noqa: E402
from ..core.dither import MODES  # noqa: E402
from ..core.document import (  # noqa: E402
    DIVIDER_STYLES,
    QR_ERROR_LEVELS,
    WIFI_SECURITY,
    BarcodeBlock,
    Block,
    DividerBlock,
    ImageBlock,
    ItemsBlock,
    QRBlock,
    SpacerBlock,
    TextBlock,
)

ALIGN_ICONS = {
    "left": ("format-justify-left-symbolic", "Align left"),
    "center": ("format-justify-center-symbolic", "Center"),
    "right": ("format-justify-right-symbolic", "Align right"),
}


def image_file_filter() -> Gtk.FileFilter:
    pictures = Gtk.FileFilter(name="Pictures")
    pictures.add_mime_type("image/*")
    for ext in ("png", "jpg", "jpeg", "gif", "bmp", "webp", "tif", "tiff"):
        pictures.add_suffix(ext)
    return pictures


class BlockRow(Adw.ExpanderRow):
    """Shows a block's summary; expands to its settings."""

    def __init__(
        self,
        block: Block,
        on_changed: Callable[[Block], None],
        on_action: Callable[[Block, str], None],
    ) -> None:
        super().__init__()
        self.block = block
        self._on_changed = on_changed
        self.set_use_markup(False)
        self.set_title(block.LABEL)
        self.set_subtitle_lines(1)
        self.add_prefix(Gtk.Image.new_from_icon_name(block.ICON))
        self._update_subtitle()

        actions = Gio.SimpleActionGroup()
        for name in ("up", "down", "duplicate", "delete"):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _a, _p, n=name: on_action(self.block, n))
            actions.add_action(action)
        self.insert_action_group("block", actions)

        menu = Gio.Menu()
        order = Gio.Menu()
        order.append("Move Up", "block.up")
        order.append("Move Down", "block.down")
        menu.append_section(None, order)
        edit = Gio.Menu()
        edit.append("Duplicate", "block.duplicate")
        edit.append("Delete", "block.delete")
        menu.append_section(None, edit)
        button = Gtk.MenuButton(
            icon_name="view-more-symbolic",
            menu_model=menu,
            valign=Gtk.Align.CENTER,
            tooltip_text="Block options",
            css_classes=["flat"],
        )
        self.add_suffix(button)

        builder = {
            TextBlock: self._build_text,
            ItemsBlock: self._build_items,
            ImageBlock: self._build_image,
            QRBlock: self._build_qr,
            BarcodeBlock: self._build_barcode,
            DividerBlock: self._build_divider,
            SpacerBlock: self._build_space,
        }[type(block)]
        builder(block)

    # ------------------------------------------------------------ helpers

    def _update_subtitle(self) -> None:
        self.set_subtitle(self.block.summary())

    def changed(self) -> None:
        self._update_subtitle()
        self._on_changed(self.block)

    def _set(self, attr: str) -> Callable:
        def setter(value) -> None:
            if getattr(self.block, attr) != value:
                setattr(self.block, attr, value)
                self.changed()

        return setter

    def _spin(self, title: str, attr: str, lower: float, upper: float, step: float,
              digits: int = 0, subtitle: str | None = None) -> Adw.SpinRow:
        row = Adw.SpinRow.new_with_range(lower, upper, step)
        row.set_title(title)
        if subtitle:
            row.set_subtitle(subtitle)
        row.set_digits(digits)
        row.set_value(getattr(self.block, attr))
        convert = int if digits == 0 and isinstance(getattr(self.block, attr), int) else float
        setter = self._set(attr)
        row.connect("notify::value", lambda r, _p: setter(convert(round(r.get_value(), digits))))
        self.add_row(row)
        return row

    def _switch(self, title: str, attr: str, subtitle: str | None = None) -> Adw.SwitchRow:
        row = Adw.SwitchRow(title=title, active=getattr(self.block, attr))
        if subtitle:
            row.set_subtitle(subtitle)
        setter = self._set(attr)
        row.connect("notify::active", lambda r, _p: setter(r.get_active()))
        self.add_row(row)
        return row

    def _combo(self, title: str, attr: str, options: dict[str, str],
               descriptions: dict[str, str] | None = None) -> Adw.ComboRow:
        keys = list(options)
        row = Adw.ComboRow(title=title, model=Gtk.StringList.new(list(options.values())))
        current = getattr(self.block, attr)
        row.set_selected(keys.index(current) if current in keys else 0)
        setter = self._set(attr)

        def on_selected(r, _p) -> None:
            key = keys[r.get_selected()]
            if descriptions:
                r.set_subtitle(descriptions.get(key, ""))
            setter(key)

        if descriptions:
            row.set_subtitle(descriptions.get(keys[row.get_selected()], ""))
        row.connect("notify::selected", on_selected)
        self.add_row(row)
        return row

    def _entry(self, title: str, attr: str, password: bool = False) -> Adw.EntryRow:
        row = Adw.PasswordEntryRow(title=title) if password else Adw.EntryRow(title=title)
        row.set_text(getattr(self.block, attr))
        setter = self._set(attr)
        row.connect("changed", lambda r: setter(r.get_text()))
        self.add_row(row)
        return row

    def _align(self) -> Adw.ActionRow:
        row = Adw.ActionRow(title="Alignment")
        box = Gtk.Box(css_classes=["linked"], valign=Gtk.Align.CENTER)
        group = None
        setter = self._set("align")
        for key, (icon, tip) in ALIGN_ICONS.items():
            button = Gtk.ToggleButton(icon_name=icon, tooltip_text=tip)
            if group is None:
                group = button
            else:
                button.set_group(group)
            button.set_active(self.block.align == key)
            button.connect("toggled", lambda b, k=key: b.get_active() and setter(k))
            box.append(button)
        row.add_suffix(box)
        self.add_row(row)
        return row

    def _slider(self, title: str, attr: str, lower: int, upper: int) -> Adw.ActionRow:
        row = Adw.ActionRow(title=title)
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lower, upper, 1)
        scale.set_hexpand(True)
        scale.set_size_request(150, -1)
        scale.set_draw_value(False)
        scale.add_mark(0, Gtk.PositionType.BOTTOM, None)
        scale.set_value(getattr(self.block, attr))
        setter = self._set(attr)
        scale.connect("value-changed", lambda s: setter(int(round(s.get_value()))))
        reset = Gtk.Button(icon_name="edit-undo-symbolic", tooltip_text="Reset",
                           valign=Gtk.Align.CENTER, css_classes=["flat", "circular"])
        reset.connect("clicked", lambda _b: scale.set_value(0))
        row.add_suffix(scale)
        row.add_suffix(reset)
        self.add_row(row)
        return row

    # ------------------------------------------------------------- blocks

    def _build_text(self, block: TextBlock) -> None:
        view = Gtk.TextView(
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
            top_margin=10, bottom_margin=10, left_margin=12, right_margin=12,
            accepts_tab=False,
            css_classes=["block-text"],
        )
        view.set_size_request(-1, 84)
        view.set_monospace("mono" in block.font.lower())
        view.get_buffer().set_text(block.text)

        def on_text(buffer: Gtk.TextBuffer) -> None:
            block.text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)
            self.changed()

        view.get_buffer().connect("changed", on_text)
        holder = Gtk.ListBoxRow(activatable=False, selectable=False, child=view)
        self.add_row(holder)
        self._text_view = view

        font_row = Adw.ActionRow(title="Font")
        font_button = Gtk.FontDialogButton(
            dialog=Gtk.FontDialog(title="Choose a font"),
            level=Gtk.FontLevel.FAMILY,
            use_font=True,
            valign=Gtk.Align.CENTER,
        )
        font_button.set_font_desc(Pango.FontDescription.from_string(block.font))

        def on_font(button, _p) -> None:
            desc = button.get_font_desc()
            if desc and desc.get_family():
                self._set("font")(desc.get_family())
                # Columns typed in a monospace font should line up while editing too.
                view.set_monospace("mono" in desc.get_family().lower())

        font_button.connect("notify::font-desc", on_font)
        font_row.add_suffix(font_button)
        self.add_row(font_row)

        self._spin("Size", "size", 8, 240, 1, subtitle="In dots: 8 dots = 1 mm")

        style_row = Adw.ActionRow(title="Style")
        box = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        linked = Gtk.Box(css_classes=["linked"])
        for attr, icon, tip in (
            ("bold", "format-text-bold-symbolic", "Bold"),
            ("italic", "format-text-italic-symbolic", "Italic"),
            ("underline", "format-text-underline-symbolic", "Underline"),
        ):
            toggle = Gtk.ToggleButton(icon_name=icon, tooltip_text=tip, active=getattr(block, attr))
            toggle.connect("toggled", lambda t, a=attr: self._set(a)(t.get_active()))
            linked.append(toggle)
        box.append(linked)
        invert = Gtk.ToggleButton(label="Invert", active=block.invert,
                                  tooltip_text="White text on a black band")
        invert.connect("toggled", lambda t: self._set("invert")(t.get_active()))
        box.append(invert)
        style_row.add_suffix(box)
        self.add_row(style_row)

        self._align()
        self._spin("Line spacing", "line_spacing", 0.8, 3.0, 0.1, digits=1)

    def _build_items(self, block: ItemsBlock) -> None:
        hint = Adw.ActionRow(title="One item per line",
                             subtitle="Put | between the columns, like: Coffee | 2.50")
        self.add_row(hint)
        view = Gtk.TextView(top_margin=10, bottom_margin=10, left_margin=12, right_margin=12,
                            accepts_tab=False, css_classes=["block-text"])
        view.set_size_request(-1, 84)
        view.get_buffer().set_text(block.to_text())

        def on_text(buffer: Gtk.TextBuffer) -> None:
            text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)
            block.rows = ItemsBlock.rows_from_text(text)
            self.changed()

        view.get_buffer().connect("changed", on_text)
        self.add_row(Gtk.ListBoxRow(activatable=False, selectable=False, child=view))
        self._text_view = view
        self._spin("Size", "size", 8, 240, 1, subtitle="In dots: 8 dots = 1 mm")
        self._switch("Bold", "bold")

    def _build_image(self, block: ImageBlock) -> None:
        file_row = Adw.ActionRow(title="Picture", subtitle_lines=1)
        file_row.set_use_markup(False)
        file_row.set_subtitle(os.path.basename(block.path) if block.path else "None chosen")
        choose = Gtk.Button(label="Choose…", valign=Gtk.Align.CENTER)

        def on_chosen(dialog: Gtk.FileDialog, result) -> None:
            try:
                file = dialog.open_finish(result)
            except GLib.Error:
                return
            if file and file.get_path():
                block.path, block.data = file.get_path(), ""
                file_row.set_subtitle(os.path.basename(block.path))
                self.changed()

        def on_choose(_button) -> None:
            filters = Gio.ListStore.new(Gtk.FileFilter)
            pictures = image_file_filter()
            filters.append(pictures)
            dialog = Gtk.FileDialog(title="Choose a Picture", filters=filters,
                                    default_filter=pictures)
            dialog.open(self.get_root(), None, on_chosen)

        choose.connect("clicked", on_choose)
        file_row.add_suffix(choose)
        file_row.set_activatable_widget(choose)
        self.add_row(file_row)

        self._spin("Width", "width", 10, 100, 5, subtitle="Percent of the paper width")
        self._align()
        self._combo("Dithering", "dither", {k: v[0] for k, v in MODES.items()},
                    {k: v[1] for k, v in MODES.items()})
        self._slider("Brightness", "brightness", -100, 100)
        self._slider("Contrast", "contrast", -100, 100)
        self._switch("Auto contrast", "auto_contrast", "Stretch tones to use the full range")
        self._switch("Invert", "invert")

    def _build_qr(self, block: QRBlock) -> None:
        kinds = {"text": "Text or link", "wifi": "Wi-Fi network"}
        kind_row = self._combo("Content", "kind", kinds)
        text_rows = [self._entry("Text or link", "data")]
        wifi_rows = [
            self._entry("Network name", "wifi_ssid"),
            self._entry("Password", "wifi_password", password=True),
            self._combo("Security", "wifi_security", WIFI_SECURITY),
            self._switch("Hidden network", "wifi_hidden"),
        ]

        def sync(*_args) -> None:
            wifi = block.kind == "wifi"
            for row in text_rows:
                row.set_visible(not wifi)
            for row in wifi_rows:
                row.set_visible(wifi)

        kind_row.connect("notify::selected", sync)
        sync()
        self._spin("Size", "size", 20, 100, 5, subtitle="Percent of the paper width")
        self._combo("Error correction", "error_correction", QR_ERROR_LEVELS,
                    {k: "Higher levels survive smudges but make a denser code"
                     for k in QR_ERROR_LEVELS})
        self._align()

    def _build_barcode(self, block: BarcodeBlock) -> None:
        self._text_view = self._entry("Text or number", "data")
        self._combo("Type", "format", FORMATS, FORMAT_HELP)
        self._switch("Show text", "show_text", "Print the text or number under the bars")
        self._spin("Size", "size", 20, 100, 5, subtitle="Up to this percent of the paper width")
        self._spin("Height", "height_mm", 3, 50, 1, subtitle="In millimetres")
        self._align()

    def _build_divider(self, block: DividerBlock) -> None:
        self._combo("Style", "style", DIVIDER_STYLES)
        self._spin("Thickness", "thickness", 1, 12, 1, subtitle="In dots")
        self._spin("Spacing", "spacing", 0, 80, 2, subtitle="Blank dots above and below")

    def _build_space(self, block: SpacerBlock) -> None:
        self._spin("Height", "height_mm", 1, 100, 1, subtitle="In millimetres")

    def focus_editor(self) -> None:
        """Put the cursor where typing makes sense, if anywhere."""
        view = getattr(self, "_text_view", None)
        if view is not None:
            view.grab_focus()
