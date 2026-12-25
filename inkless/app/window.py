"""The main window: blocks on the left, live paper preview on the right."""

from __future__ import annotations

import os
import sys
import threading
import traceback

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk  # noqa: E402

from .. import APP_NAME  # noqa: E402
from ..core import config as cfg  # noqa: E402
from ..core import permissions, system, templates  # noqa: E402
from ..core.document import (  # noqa: E402
    FILE_EXTENSION,
    BarcodeBlock,
    Block,
    DividerBlock,
    Document,
    ImageBlock,
    ItemsBlock,
    QRBlock,
    SpacerBlock,
    TextBlock,
)
from ..core.paper import PAPERS, get_paper  # noqa: E402
from ..core.printers import default_printer, print_darkness_test, print_image  # noqa: E402
from ..core.render import Renderer, RenderError, stack  # noqa: E402
from ..core.transport import (  # noqa: E402
    Cancelled,
    PrinterError,
    PrinterInfo,
    find_bluetooth_printers,
    find_usb_printers,
    query_status,
)
from .editors import BlockRow, image_file_filter  # noqa: E402
from .paper_view import PaperView  # noqa: E402
from .printer_button import PrinterButton, Status  # noqa: E402

ZOOM_LEVELS = (1.0, 1.5, 2.0, 3.0, 4.0)
USB_POLL_SECONDS = 2
STATUS_POLL_SECONDS = 10

NEW_BLOCKS = (
    ("text", "Text", TextBlock.ICON, lambda: TextBlock(text="New text")),
    ("items", "Items", ItemsBlock.ICON, lambda: ItemsBlock(rows=[["Item", "1.00"]])),
    ("image", "Image", ImageBlock.ICON, ImageBlock),
    ("qr", "QR Code", QRBlock.ICON, lambda: QRBlock(data="https://")),
    ("barcode", "Barcode", BarcodeBlock.ICON, BarcodeBlock),
    ("divider", "Divider", DividerBlock.ICON, DividerBlock),
    ("space", "Space", SpacerBlock.ICON, SpacerBlock),
)


def _session_path() -> str:
    return os.path.join(cfg.state_dir(), "session" + FILE_EXTENSION)


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application) -> None:
        super().__init__(application=app, title=APP_NAME)
        self.set_default_size(1120, 780)
        self.set_size_request(760, 520)

        self.config = cfg.load()
        self.renderer = Renderer()
        self.file_path: str | None = None
        self.dirty = False
        self.rows: list[BlockRow] = []

        self.printers: list[PrinterInfo] = []
        self.discovered_bt: dict[str, PrinterInfo] = {}
        self.selected: PrinterInfo | None = None
        self.status = Status("none", "Not checked")
        self.scanning = False
        self.checking = False
        self.printing = False
        self.cancel_print: threading.Event | None = None
        self.scan_cancel = threading.Event()

        self._render_busy = False
        self._render_again = False
        self._autosave_source = 0
        self._first_render = True

        self.document = self._restore_session()
        first_run = self.document is None
        if first_run:
            self.document = templates.welcome(self.config.get("paper", "58mm"))

        self._build_ui()
        self._setup_actions()
        self._setup_drop()

        self.rebuild_blocks(expand={self.document.blocks[0].uid} if first_run and self.document.blocks else None)
        self.queue_render()
        self.refresh_printers(check=True)
        self._timers = [
            GLib.timeout_add_seconds(USB_POLL_SECONDS, self._poll_usb),
            GLib.timeout_add_seconds(STATUS_POLL_SECONDS, self._poll_status),
        ]
        threading.Thread(target=self._load_bluez_printers, daemon=True).start()
        self.connect("close-request", self._on_close)

    # ================================================================ UI

    def _build_ui(self) -> None:
        self.toasts = Adw.ToastOverlay()
        toolbar = Adw.ToolbarView()
        self.toasts.set_child(toolbar)
        self.set_content(self.toasts)

        # Header bar
        header = Adw.HeaderBar()
        self.printer_button = PrinterButton(
            on_select=self.select_printer,
            on_scan=self.scan_bluetooth,
            on_forget=self.forget_printer,
            on_fix=self.fix_permissions,
        )
        header.pack_start(self.printer_button)

        self.window_title = Adw.WindowTitle(title=APP_NAME)
        header.set_title_widget(self.window_title)

        self.print_button = Gtk.Button(css_classes=["suggested-action"], tooltip_text="Print (Ctrl+P)")
        self.print_label = Gtk.Label(label="Print")
        self.print_icon = Gtk.Image.new_from_icon_name("document-print-symbolic")
        content = Gtk.Box(spacing=8)
        content.append(self.print_icon)
        content.append(self.print_label)
        self.print_button.set_child(content)
        self.print_button.set_action_name("win.print")
        header.pack_end(self.print_button)

        menu_button = Gtk.MenuButton(icon_name="open-menu-symbolic", tooltip_text="Main Menu",
                                     menu_model=self._main_menu(), primary=True)
        header.pack_end(menu_button)
        toolbar.add_top_bar(header)

        self.banner = Adw.Banner(
            title="Your USB printer needs a one-time permission so Inkless can use it without sudo.",
            button_label="Fix…",
        )
        self.banner.connect("button-clicked", lambda _b: self.fix_permissions())
        toolbar.add_top_bar(self.banner)

        # The driver is installed but other apps can't see the printer yet.
        self.system_banner = Adw.Banner(
            title="Want Ctrl+P in Firefox, LibreOffice and other apps to use this printer?",
            button_label="Set Up…",
        )
        self.system_banner.connect("button-clicked", lambda _b: self.confirm_system_add())
        toolbar.add_top_bar(self.system_banner)

        split = Adw.OverlaySplitView(
            sidebar_width_fraction=0.42, min_sidebar_width=360, max_sidebar_width=480,
        )
        split.set_sidebar(self._build_sidebar())
        split.set_content(self._build_preview())
        toolbar.set_content(split)

    def _main_menu(self) -> Gio.Menu:
        menu = Gio.Menu()
        files = Gio.Menu()
        files.append("New", "win.new")
        files.append("Open…", "win.open")
        files.append("Save", "win.save")
        files.append("Save As…", "win.save-as")
        menu.append_section(None, files)

        start = Gio.Menu()
        template_menu = Gio.Menu()
        for key, (label, _factory) in templates.TEMPLATES.items():
            template_menu.append(label, f"win.template::{key}")
        start.append_submenu("New from Template", template_menu)
        menu.append_section(None, start)

        printer = Gio.Menu()
        paper_menu = Gio.Menu()
        for key, paper in PAPERS.items():
            paper_menu.append(paper.label, f"win.paper::{key}")
        printer.append_submenu("Paper Width", paper_menu)
        printer.append("Print Settings…", "win.print-settings")
        printer.append("Print Test Page", "win.test-page")
        printer.append("Use in All Apps…", "win.system-add")
        printer.append("Share on Your Network…", "win.share")
        printer.append("Web Printing…", "win.web")
        menu.append_section(None, printer)

        about = Gio.Menu()
        about.append("Keyboard Shortcuts", "win.shortcuts")
        about.append(f"About {APP_NAME}", "app.about")
        menu.append_section(None, about)
        return menu

    def _build_sidebar(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)

        self.blocks_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE,
                                       css_classes=["boxed-list"])
        self.empty_blocks = Adw.StatusPage(
            icon_name="document-new-symbolic",
            title="Nothing Here Yet",
            description="Add a block below, pick a template from the menu, "
                        "or drop a picture onto the window.",
            css_classes=["compact"],
        )
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                        margin_top=12, margin_bottom=12, margin_start=12, margin_end=12)
        inner.append(self.blocks_list)
        inner.append(self.empty_blocks)
        self.blocks_scroller = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True, child=inner,
        )
        box.append(self.blocks_scroller)

        add_bar = Gtk.Box(spacing=6, homogeneous=True, css_classes=["add-bar"],
                          margin_top=8, margin_bottom=8, margin_start=10, margin_end=10)
        for key, label, icon, _factory in NEW_BLOCKS:
            button = Gtk.Button(tooltip_text=f"Add {label.lower()}", css_classes=["flat", "add-button"])
            inside = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            inside.append(Gtk.Image.new_from_icon_name(icon))
            inside.append(Gtk.Label(label=label, css_classes=["caption"]))
            button.set_child(inside)
            button.set_action_name("win.add-block")
            button.set_action_target_value(GLib.Variant("s", key))
            add_bar.append(button)
        box.append(Gtk.Separator())
        box.append(add_bar)
        return box

    def _build_preview(self) -> Gtk.Widget:
        overlay = Gtk.Overlay()
        self.paper_view = PaperView()
        zoom = self.config.get("zoom")
        self.paper_view.set_zoom(float(zoom) if isinstance(zoom, (int, float)) else None)
        scroller = Gtk.ScrolledWindow(child=self.paper_view, css_classes=["desk"])
        overlay.set_child(scroller)
        self.preview_scroller = scroller

        self.size_label = Gtk.Label(css_classes=["osd-pill", "caption", "numeric"],
                                    halign=Gtk.Align.START, valign=Gtk.Align.END,
                                    margin_start=16, margin_bottom=16)
        overlay.add_overlay(self.size_label)

        zoom_box = Gtk.Box(css_classes=["osd-pill", "zoom-box"], spacing=2,
                           halign=Gtk.Align.END, valign=Gtk.Align.END,
                           margin_end=16, margin_bottom=16)
        zoom_out = Gtk.Button(icon_name="zoom-out-symbolic", tooltip_text="Zoom Out (Ctrl+−)",
                              action_name="win.zoom-out", css_classes=["flat", "circular"])
        zoom_in = Gtk.Button(icon_name="zoom-in-symbolic", tooltip_text="Zoom In (Ctrl+=)",
                             action_name="win.zoom-in", css_classes=["flat", "circular"])
        self.zoom_label = Gtk.Button(tooltip_text="Fit to Window (Ctrl+0)", action_name="win.zoom-reset",
                                     css_classes=["flat", "numeric"])
        zoom_box.append(zoom_out)
        zoom_box.append(self.zoom_label)
        zoom_box.append(zoom_in)
        overlay.add_overlay(zoom_box)
        self._update_zoom_label()

        self.drop_zone = Gtk.Box(css_classes=["drop-zone"], visible=False, can_target=False)
        drop_label = Gtk.Label(label="Drop to add", css_classes=["title-1"],
                               hexpand=True, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        self.drop_zone.append(drop_label)
        overlay.add_overlay(self.drop_zone)
        return overlay

    # =========================================================== actions

    def _setup_actions(self) -> None:
        app = self.get_application()

        def add(name: str, callback, accels=(), param: str | None = None) -> Gio.SimpleAction:
            vtype = GLib.VariantType.new(param) if param else None
            action = Gio.SimpleAction.new(name, vtype)
            action.connect("activate", callback)
            self.add_action(action)
            if accels:
                app.set_accels_for_action(f"win.{name}", list(accels))
            return action

        self.print_action = add("print", lambda *_: self.print_or_cancel(), ["<Control>p"])
        add("print-settings", lambda *_: self.show_print_settings())
        add("test-page", lambda *_: self.print_test_page())
        add("system-add", lambda *_: self.confirm_system_add())
        add("share", lambda *_: self.show_sharing())
        add("web", lambda *_: self.show_web_printing())
        add("new", lambda *_: self.replace_document(Document(paper=self.document.paper), "New document"),
            ["<Control>n"])
        add("open", lambda *_: self.open_dialog(), ["<Control>o"])
        add("save", lambda *_: self.save(), ["<Control>s"])
        add("save-as", lambda *_: self.save(force_dialog=True), ["<Control><Shift>s"])
        add("template", self._on_template, param="s")
        add("add-block", self._on_add_block, param="s")
        add("zoom-in", lambda *_: self.step_zoom(1), ["<Control>plus", "<Control>equal"])
        add("zoom-out", lambda *_: self.step_zoom(-1), ["<Control>minus"])
        add("zoom-reset", lambda *_: self.set_zoom(None), ["<Control>0"])

        paper = Gio.SimpleAction.new_stateful(
            "paper", GLib.VariantType.new("s"), GLib.Variant("s", self.document.paper)
        )
        paper.connect("change-state", self._on_paper)
        self.add_action(paper)
        self.paper_action = paper

        add("shortcuts", lambda *_: self.show_shortcuts(), ["<Control>question"])

    SHORTCUTS = (
        ("Printing", (("Print", "<Control>p"),)),
        ("Documents", (("New", "<Control>n"), ("Open", "<Control>o"),
                       ("Save", "<Control>s"), ("Save As", "<Control><Shift>s"))),
        ("Preview", (("Zoom In", "<Control>plus"), ("Zoom Out", "<Control>minus"),
                     ("Reset Zoom", "<Control>0"))),
        ("General", (("Keyboard Shortcuts", "<Control>question"), ("Quit", "<Control>q"))),
    )

    def show_shortcuts(self) -> None:
        if hasattr(Adw, "ShortcutsDialog"):  # libadwaita 1.8+
            dialog = Adw.ShortcutsDialog()
            for title, items in self.SHORTCUTS:
                section = Adw.ShortcutsSection(title=title)
                for label, accel in items:
                    section.add(Adw.ShortcutsItem(title=label, accelerator=accel))
                dialog.add(section)
            dialog.present(self)
            return
        lines = []
        for title, items in self.SHORTCUTS:
            lines.append(title.upper())
            for label, accel in items:
                keys = Gtk.accelerator_get_label(*Gtk.accelerator_parse(accel)[1:])
                lines.append(f"{label}: {keys}")
            lines.append("")
        self.alert("Keyboard Shortcuts", "\n".join(lines).strip())

    def _on_template(self, _action, param) -> None:
        key = param.get_string()
        label, factory = templates.TEMPLATES[key]
        self.replace_document(factory(self.document.paper), f"Started from “{label}”")

    def _on_add_block(self, _action, param) -> None:
        key = param.get_string()
        factory = next(f for k, _l, _i, f in NEW_BLOCKS if k == key)
        block = factory()
        self.add_block(block)
        if isinstance(block, ImageBlock):
            GLib.idle_add(self._choose_image_for, block)

    def _on_paper(self, action, value) -> None:
        action.set_state(value)
        paper = value.get_string()
        if paper != self.document.paper:
            self.document.paper = paper
            self.config["paper"] = paper
            cfg.save(self.config)
            self.mark_changed()

    # ============================================================ blocks

    def _row_for(self, block: Block) -> BlockRow | None:
        return next((r for r in self.rows if r.block.uid == block.uid), None)

    def rebuild_blocks(self, expand: set[str] | None = None) -> None:
        if expand is None:
            expand = {r.block.uid for r in self.rows if r.get_expanded()}
        self.blocks_list.remove_all()
        self.rows = []
        for block in self.document.blocks:
            row = BlockRow(block, self.on_block_changed, self.on_block_action)
            row.set_expanded(block.uid in expand)
            self.blocks_list.append(row)
            self.rows.append(row)
        has_blocks = bool(self.document.blocks)
        self.blocks_list.set_visible(has_blocks)
        self.empty_blocks.set_visible(not has_blocks)

    def add_block(self, block: Block, focus: bool = True) -> None:
        self.document.blocks.append(block)
        expanded = {r.block.uid for r in self.rows if r.get_expanded()}
        self.rebuild_blocks(expand=expanded | {block.uid})
        self.mark_changed()
        row = self._row_for(block)
        if row is not None and focus:
            GLib.idle_add(self._reveal_row, row)

    def _reveal_row(self, row: BlockRow) -> bool:
        adj = self.blocks_scroller.get_vadjustment()
        ok, bounds = row.compute_bounds(self.blocks_scroller.get_child())
        if ok:
            adj.set_value(max(0, bounds.get_y() - 12))
        else:
            adj.set_value(adj.get_upper())
        row.focus_editor()
        return False

    def on_block_changed(self, _block: Block) -> None:
        self.mark_changed()

    def on_block_action(self, block: Block, action: str) -> None:
        blocks = self.document.blocks
        index = next((i for i, b in enumerate(blocks) if b.uid == block.uid), None)
        if index is None:
            return
        if action == "up" and index > 0:
            blocks[index - 1], blocks[index] = blocks[index], blocks[index - 1]
        elif action == "down" and index < len(blocks) - 1:
            blocks[index + 1], blocks[index] = blocks[index], blocks[index + 1]
        elif action == "duplicate":
            blocks.insert(index + 1, block.copy())
        elif action == "delete":
            removed = blocks.pop(index)

            def undo(_toast) -> None:
                self.document.blocks.insert(min(index, len(self.document.blocks)), removed)
                self.rebuild_blocks()
                self.mark_changed()

            self.toast(f"{removed.LABEL} deleted", "Undo", undo)
        else:
            return
        self.rebuild_blocks()
        self.mark_changed()

    def replace_document(self, document: Document, message: str) -> None:
        previous, previous_path = self.document, self.file_path

        def undo(_toast) -> None:
            self.document, self.file_path = previous, previous_path
            self.paper_action.set_state(GLib.Variant("s", self.document.paper))
            self.rebuild_blocks(expand=set())
            self.mark_changed()

        self.document = document
        self.file_path = None
        self.paper_action.set_state(GLib.Variant("s", document.paper))
        self.rebuild_blocks(expand={document.blocks[0].uid} if document.blocks else set())
        self.mark_changed(dirty=False)
        self.toast(message, "Undo", undo)

    # ========================================================= rendering

    def mark_changed(self, dirty: bool = True) -> None:
        self.dirty = dirty
        self._update_title()
        self.queue_render()
        if self._autosave_source:
            GLib.source_remove(self._autosave_source)
        self._autosave_source = GLib.timeout_add(1500, self._autosave)

    def queue_render(self) -> None:
        if self._render_busy:
            self._render_again = True
            return
        self._render_busy = True
        doc = self.document.copy()
        threading.Thread(target=self._render_worker, args=(doc,), daemon=True).start()

    def _render_worker(self, doc: Document) -> None:
        try:
            image, error = self.renderer.render(doc, preview=True), None
        except Exception as exc:  # never let a bad block kill the preview
            traceback.print_exc()
            image, error = None, exc
        GLib.idle_add(self._on_rendered, image, error)

    def _on_rendered(self, image, error) -> bool:
        self._render_busy = False
        if image is not None and not self.printing:
            self.paper_view.set_image(image)
            paper = get_paper(self.document.paper)
            self.size_label.set_label(
                f"{paper.to_mm(image.width):.0f} × {paper.to_mm(image.height):.0f} mm  ·  "
                f"{image.width} × {image.height} dots"
            )
        elif error is not None:
            self.toast(f"Preview failed: {error}")
        if self._render_again:
            self._render_again = False
            self.queue_render()
        elif self._first_render:
            self._first_render = False
            shot = os.environ.get("INKLESS_SCREENSHOT")
            if shot:
                GLib.timeout_add(900, self._screenshot, shot)
        return False

    # ============================================================ zoom

    def set_zoom(self, zoom: float | None) -> None:
        self.paper_view.set_zoom(zoom)
        self.config["zoom"] = zoom if zoom is not None else "fit"
        self._update_zoom_label()

    def step_zoom(self, direction: int) -> None:
        current = self.paper_view.current_zoom
        levels = ZOOM_LEVELS if direction > 0 else tuple(reversed(ZOOM_LEVELS))
        for level in levels:
            if (level > current + 0.01) if direction > 0 else (level < current - 0.01):
                self.set_zoom(level)
                return

    def _update_zoom_label(self) -> None:
        zoom = self.paper_view.zoom
        self.zoom_label.set_label("Fit" if zoom is None else f"{round(zoom * 100)}%")

    # ========================================================== printers

    def refresh_printers(self, check: bool = False) -> None:
        usb = find_usb_printers()
        bluetooth = {p.address: p for p in cfg.remembered_bluetooth(self.config)}
        for address, info in self.discovered_bt.items():
            bluetooth.setdefault(address, info)
        printers = usb + list(bluetooth.values())
        previous = self.selected
        self.printers = printers
        self.selected = default_printer(self.config, printers)

        if self.selected is None:
            self.status = Status("none", "No printer")
        elif previous is None or previous.key != self.selected.key or previous.accessible != self.selected.accessible:
            check = True
        if self.selected and self.selected.kind == "usb" and not self.selected.accessible:
            self.status = Status("warning", "Needs permission")
            check = False
        self.banner.set_revealed(any(p.kind == "usb" and not p.accessible for p in usb))
        if previous is None or self.selected is None or previous.key != self.selected.key:
            self.offer_system_printer()
        self._update_printer_ui()
        if check and self.selected is not None:
            self.check_status()

    def _update_printer_ui(self) -> None:
        self.printer_button.update(self.printers, self.selected, self.status, self.scanning)

    def _poll_usb(self) -> bool:
        current = [(p.key, p.accessible) for p in find_usb_printers()]
        known = [(p.key, p.accessible) for p in self.printers if p.kind == "usb"]
        if current != known and not self.printing:
            self.refresh_printers()
        return True

    def _poll_status(self) -> bool:
        sel = self.selected
        if sel and sel.kind == "usb" and sel.accessible and not self.printing:
            self.check_status()
        return True

    def check_status(self) -> None:
        printer = self.selected
        if printer is None or self.checking or self.printing:
            return
        if printer.kind == "usb" and not printer.accessible:
            return
        self.checking = True
        if self.status.level in ("none",):
            self.status = Status("busy", "Checking…")
            self._update_printer_ui()

        def work() -> None:
            try:
                result = query_status(printer)
                if result is None:
                    status = Status("ready", "Connected")
                else:
                    status = Status("ready" if result.ready and not result.paper_low else
                                    "warning" if result.ready else "error", result.summary)
            except PrinterError:
                status = Status("error", "Not reachable" if printer.kind == "bluetooth"
                                else "Not connected")
            GLib.idle_add(self._status_checked, printer, status)

        threading.Thread(target=work, daemon=True).start()

    def _status_checked(self, printer: PrinterInfo, status: Status) -> bool:
        self.checking = False
        if self.selected and printer.key == self.selected.key:
            self.status = status
            self._update_printer_ui()
        return False

    def select_printer(self, info: PrinterInfo) -> None:
        cfg.remember_printer(self.config, info)
        cfg.save(self.config)
        self.status = Status("none", "Not checked")
        self.refresh_printers(check=True)

    def forget_printer(self, info: PrinterInfo) -> None:
        self.config["bluetooth_printers"] = [
            p.to_dict() for p in cfg.remembered_bluetooth(self.config) if p.address != info.address
        ]
        saved = cfg.saved_printer(self.config)
        if saved and saved.key == info.key:
            self.config["printer"] = None
        self.discovered_bt.pop(info.address, None)
        cfg.save(self.config)
        self.refresh_printers(check=True)
        self.toast(f"Forgot {info.name}")

    def _load_bluez_printers(self) -> None:
        try:
            found = find_bluetooth_printers()
        except PrinterError:
            return
        if found:
            GLib.idle_add(self._merge_bluetooth, found, False)

    def _merge_bluetooth(self, found: list[PrinterInfo], remember: bool) -> bool:
        for info in found:
            self.discovered_bt[info.address] = info
        if remember:
            known = {p.address: p for p in cfg.remembered_bluetooth(self.config)}
            known.update((p.address, p) for p in found)
            self.config["bluetooth_printers"] = [p.to_dict() for p in known.values()][:10]
            if cfg.saved_printer(self.config) is None and not any(p.kind == "usb" for p in self.printers):
                cfg.remember_printer(self.config, found[0])
            cfg.save(self.config)
        self.refresh_printers()
        return False

    def scan_bluetooth(self) -> None:
        if self.scanning:
            return
        self.scanning = True
        self._update_printer_ui()

        def on_found(printers: list[PrinterInfo]) -> None:
            GLib.idle_add(self._merge_bluetooth, printers, True)

        def work() -> None:
            error = None
            found: list[PrinterInfo] = []
            try:
                found = find_bluetooth_printers(scan_seconds=10, on_found=on_found,
                                                cancel=self.scan_cancel)
            except PrinterError as exc:
                error = str(exc)
            GLib.idle_add(self._scan_done, found, error)

        threading.Thread(target=work, daemon=True).start()

    def _scan_done(self, found: list[PrinterInfo], error: str | None) -> bool:
        self.scanning = False
        self._update_printer_ui()
        if error:
            self.toast(error)
        elif found:
            names = ", ".join(p.name for p in found)
            self.toast(f"Found {names}")
        else:
            self.toast("No Bluetooth printers found. Is the printer on and close by?")
        return False

    def fix_permissions(self) -> None:
        def work() -> None:
            ok, message = permissions.install_rule()
            GLib.idle_add(self._permissions_done, ok, message)

        threading.Thread(target=work, daemon=True).start()

    def _permissions_done(self, ok: bool, message: str) -> bool:
        if ok:
            self.toast(message)
            GLib.timeout_add(800, lambda: (self.refresh_printers(check=True), False)[1])
        else:
            self.alert("Couldn't Fix Permissions", message)
        return False

    def offer_system_printer(self) -> None:
        """Show the "Ctrl+P in other apps" banner if this printer isn't set up."""
        printer = self.selected
        self.system_banner.set_revealed(False)
        if printer is None or not self.config.get("offer_system_printer", True):
            return

        def work() -> None:
            offer = system.driver_installed() and system.queue_for(printer) is None
            GLib.idle_add(show, offer)

        def show(offer: bool) -> bool:
            if self.selected is not None and self.selected.key == printer.key:
                self.system_banner.set_revealed(offer and not self.banner.get_revealed())
            return False

        threading.Thread(target=work, daemon=True).start()

    def confirm_system_add(self) -> None:
        printer = self.selected
        if printer is None:
            self.toast("Choose a printer first")
            self.printer_button.popup()
            return
        dialog = Adw.AlertDialog(
            heading="Print from Any App?",
            body=f"This adds “{printer.name}” to your system printers, so it shows up when you "
                 "press Ctrl+P in Firefox, LibreOffice and other apps. "
                 "You may be asked for your password.",
        )
        dialog.add_response("cancel", "Not Now")
        dialog.add_response("add", "Add Printer")
        dialog.set_response_appearance("add", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("add")
        dialog.set_close_response("cancel")
        paper = self.document.paper

        def work() -> None:
            try:
                name, error = system.add_printer(printer, paper), None
            except PrinterError as exc:
                name, error = None, str(exc)
            GLib.idle_add(self._system_added, name, error)

        def on_response(_dialog, response: str) -> None:
            if response == "add":
                threading.Thread(target=work, daemon=True).start()
            else:  # don't nag; it stays available in the menu
                self.system_banner.set_revealed(False)
                self.config["offer_system_printer"] = False
                cfg.save(self.config)

        dialog.connect("response", on_response)
        dialog.present(self)

    def _system_added(self, name: str | None, error: str | None) -> bool:
        if error:
            self.alert("Couldn't Add the Printer", error)
        else:
            self.system_banner.set_revealed(False)
            self.toast(f"Added. Look for “{name}” in any app's print dialog.")
        return False

    # ========================================================== printing

    def show_print_settings(self) -> None:
        from .print_dialog import PrintDialog

        PrintDialog(self.config, self.selected, self.print_darkness_test).present(self)

    def show_sharing(self) -> None:
        from .share_dialog import ShareDialog

        ShareDialog(self.selected, self.document.paper).present(self)

    def show_web_printing(self) -> None:
        from .web_dialog import WebDialog

        WebDialog().present(self)

    def print_or_cancel(self) -> None:
        if self.printing:
            if self.cancel_print:
                self.cancel_print.set()
            return
        self.start_print(self.document.copy())

    def print_test_page(self) -> None:
        if self.printing:
            return
        self.start_print(None)

    def print_darkness_test(self, commands: str) -> None:
        if self.printing:
            self.toast("Wait until the current print is finished")
            return
        self.start_print(None, darkness_commands=commands)

    def start_print(self, doc: Document | None, darkness_commands: str | None = None) -> None:
        """Print ``doc``, or without one the darkness test or the test page."""
        printer = self.selected
        if printer is None:
            self.toast("Choose a printer first")
            self.printer_button.popup()
            return
        if printer.kind == "usb" and not printer.accessible:
            self.fix_permissions()
            return
        self.printing = True
        self.cancel_print = threading.Event()
        self._set_print_button(printing=True)
        self.status = Status("busy", "Printing…")
        self._update_printer_ui()
        paper = self.document.paper
        config = dict(self.config, paper=paper)

        def progress(sent: int, total: int) -> None:
            GLib.idle_add(self.paper_view.set_progress, sent / total if total else 1.0)

        def work() -> None:
            error = None
            try:
                if darkness_commands:
                    strips = [strip for _level, strip in
                              templates.darkness_strips(paper, darkness_commands)]
                    GLib.idle_add(self.paper_view.set_image, stack(strips, strips[0].width))
                    print_darkness_test(printer, config, darkness_commands, progress=progress,
                                        cancel=self.cancel_print)
                    GLib.idle_add(self._print_done, printer, None)
                    return
                if doc is None:
                    image = templates.test_page(paper, printer)
                else:
                    image = self.renderer.render(doc, preview=False)
                GLib.idle_add(self.paper_view.set_image, image)
                print_image(image, printer, config, progress=progress, cancel=self.cancel_print)
            except Cancelled:
                error = "cancelled"
            except (RenderError, PrinterError) as exc:
                error = str(exc)
            except Exception as exc:
                traceback.print_exc()
                error = f"Unexpected error: {exc}"
            GLib.idle_add(self._print_done, printer, error)

        threading.Thread(target=work, daemon=True).start()

    def _print_done(self, printer: PrinterInfo, error: str | None) -> bool:
        self.printing = False
        self.cancel_print = None
        self.paper_view.set_progress(None)
        self._set_print_button(printing=False)
        self.queue_render()  # back to the document preview
        if error is None:
            self.status = Status("ready", "Ready")
            self.toast(f"Printed on {printer.name}")
        elif error == "cancelled":
            self.status = Status("warning", "Cancelled")
            self.toast("Printing cancelled. The printer may finish the current line.")
        else:
            self.status = Status("error", "Problem")
            self.alert("Couldn't Print", error)
        self._update_printer_ui()
        GLib.timeout_add_seconds(2, lambda: (self.check_status(), False)[1])
        return False

    def _set_print_button(self, printing: bool) -> None:
        if printing:
            self.print_button.remove_css_class("suggested-action")
            self.print_button.add_css_class("destructive-action")
            self.print_label.set_label("Cancel")
            self.print_icon.set_from_icon_name("process-stop-symbolic")
        else:
            self.print_button.remove_css_class("destructive-action")
            self.print_button.add_css_class("suggested-action")
            self.print_label.set_label("Print")
            self.print_icon.set_from_icon_name("document-print-symbolic")

    # ============================================================= files

    def _update_title(self) -> None:
        name = os.path.basename(self.file_path) if self.file_path else "Unsaved document"
        self.window_title.set_subtitle(("• " if self.dirty and self.file_path else "") + name)

    def open_dialog(self) -> None:
        filters = Gio.ListStore.new(Gtk.FileFilter)
        supported = Gtk.FileFilter(name="Documents and pictures")
        supported.add_suffix(FILE_EXTENSION.lstrip("."))
        supported.add_mime_type("image/*")
        docs = Gtk.FileFilter(name="Inkless documents")
        docs.add_suffix(FILE_EXTENSION.lstrip("."))
        for f in (supported, docs, image_file_filter()):
            filters.append(f)
        dialog = Gtk.FileDialog(title="Open", filters=filters, default_filter=supported)

        def done(dlg, result) -> None:
            try:
                files = dlg.open_multiple_finish(result)
            except GLib.Error:
                return
            self.open_files([files.get_item(i) for i in range(files.get_n_items())])

        dialog.open_multiple(self, None, done)

    def open_files(self, files: list[Gio.File]) -> None:
        for file in files:
            path = file.get_path()
            if not path:
                continue
            if path.endswith(FILE_EXTENSION):
                try:
                    doc = Document.load(path)
                except (OSError, ValueError) as exc:
                    self.alert("Couldn't Open Document", f"{os.path.basename(path)}: {exc}")
                    continue
                self.replace_document(doc, f"Opened {os.path.basename(path)}")
                self.file_path = path
                self.dirty = False
                self._update_title()
            else:
                self.add_block(ImageBlock(path=path), focus=False)

    def save(self, force_dialog: bool = False) -> None:
        if self.file_path and not force_dialog:
            self._write(self.file_path)
            return
        filters = Gio.ListStore.new(Gtk.FileFilter)
        docs = Gtk.FileFilter(name="Inkless documents")
        docs.add_suffix(FILE_EXTENSION.lstrip("."))
        filters.append(docs)
        name = os.path.basename(self.file_path) if self.file_path else "Untitled" + FILE_EXTENSION
        dialog = Gtk.FileDialog(title="Save Document", filters=filters, initial_name=name)

        def done(dlg, result) -> None:
            try:
                file = dlg.save_finish(result)
            except GLib.Error:
                return
            path = file.get_path()
            if not path.endswith(FILE_EXTENSION):
                path += FILE_EXTENSION
            self._write(path)

        dialog.save(self, None, done)

    def _write(self, path: str) -> None:
        try:
            self.document.save(path)
        except OSError as exc:
            self.alert("Couldn't Save", str(exc))
            return
        self.file_path = path
        self.dirty = False
        self._update_title()
        self.toast(f"Saved {os.path.basename(path)}")

    def _choose_image_for(self, block: ImageBlock) -> bool:
        filters = Gio.ListStore.new(Gtk.FileFilter)
        pictures = image_file_filter()
        filters.append(pictures)
        dialog = Gtk.FileDialog(title="Choose a Picture", filters=filters, default_filter=pictures)

        def done(dlg, result) -> None:
            try:
                file = dlg.open_finish(result)
            except GLib.Error:
                return
            if file.get_path():
                block.path = file.get_path()
                self.rebuild_blocks()
                self.mark_changed()

        dialog.open(self, None, done)
        return False

    # ====================================================== drag and drop

    def _setup_drop(self) -> None:
        target = Gtk.DropTarget.new(GObject.TYPE_NONE, Gdk.DragAction.COPY)
        target.set_gtypes([Gdk.FileList, GObject.TYPE_STRING])
        target.connect("enter", lambda *_: (self.drop_zone.set_visible(True), Gdk.DragAction.COPY)[1])
        target.connect("leave", lambda *_: self.drop_zone.set_visible(False))
        target.connect("drop", self._on_drop)
        self.toasts.add_controller(target)

    def _on_drop(self, _target, value, _x, _y) -> bool:
        self.drop_zone.set_visible(False)
        if isinstance(value, Gdk.FileList):
            self.open_files(value.get_files())
            return True
        if isinstance(value, str) and value.strip():
            self.add_block(TextBlock(text=value.strip()), focus=False)
            return True
        return False

    # ============================================================ session

    def _restore_session(self) -> Document | None:
        try:
            return Document.load(_session_path())
        except (OSError, ValueError):
            return None

    def _autosave(self) -> bool:
        self._autosave_source = 0
        try:
            os.makedirs(cfg.state_dir(), exist_ok=True)
            self.document.save(_session_path())
        except OSError as exc:
            print(f"inkless: couldn't save session: {exc}", file=sys.stderr)
        return False

    def _on_close(self, _window) -> bool:
        self.scan_cancel.set()
        if self.cancel_print:
            self.cancel_print.set()
        for source in self._timers:
            GLib.source_remove(source)
        if self._autosave_source:
            GLib.source_remove(self._autosave_source)
        self._autosave()
        cfg_now = cfg.load()
        cfg_now.update({k: self.config[k] for k in ("zoom", "paper")})
        try:
            cfg.save(cfg_now)
        except OSError:
            pass
        return False

    # ============================================================ helpers

    def toast(self, title: str, button: str | None = None, callback=None) -> None:
        toast = Adw.Toast(title=title, timeout=4, use_markup=False)
        if button and callback:
            toast.set_button_label(button)
            toast.connect("button-clicked", callback)
        self.toasts.add_toast(toast)

    def alert(self, heading: str, body: str) -> None:
        dialog = Adw.AlertDialog(heading=heading, body=body)
        dialog.add_response("ok", "OK")
        dialog.present(self)

    def _screenshot(self, path: str) -> bool:
        """Developer aid: INKLESS_SCREENSHOT=out.png saves the window and quits."""
        paintable = Gtk.WidgetPaintable.new(self)
        width, height = self.get_width(), self.get_height()
        snapshot = Gtk.Snapshot()
        paintable.snapshot(snapshot, width, height)
        node = snapshot.to_node()
        if node is not None:
            texture = self.get_renderer().render_texture(node, None)
            texture.save_to_png(path)
            print(f"screenshot saved to {path}", file=sys.stderr)
        self.get_application().quit()
        return False
