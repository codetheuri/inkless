"""The "Print Settings" dialog: darkness and speed, feeding and cutting."""

from __future__ import annotations

from collections.abc import Callable

from gi.repository import Adw, Gtk

from ..core import config as cfg
from ..core.transport import PrinterInfo
from ..core.tuning import COMMANDS, DARKNESS, SPEED, Tuning


class PrintDialog(Adw.Dialog):
    def __init__(self, config: dict, printer: PrinterInfo | None,
                 on_test: Callable[[str], None]) -> None:
        super().__init__(title="Print Settings", content_width=460, content_height=600)
        self._config, self._printer, self._on_test = config, printer, on_test
        page = Adw.PreferencesPage()
        page.add(self._tuning_group())
        page.add(self._after_group())
        view = Adw.ToolbarView(content=page)
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)

    # ------------------------------------------------- darkness and speed

    def _tuning_group(self) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title="Darkness and Speed")
        if self._printer is None:
            group.set_description("Choose a printer in Inkless first.")
            group.set_sensitive(False)
            tuning = Tuning()
        else:
            group.set_description("For this printer. To use a change in other apps too, choose "
                                  "☰ → Use in All Apps again.")
            tuning = cfg.tuning_for(self._config, self._printer)
        self.darkness = self._combo("Darkness", "Darker prints take longer and use more power",
                                    DARKNESS, tuning.darkness)
        self.speed = self._combo("Speed", "Slow can make small text and barcodes sharper",
                                 SPEED, tuning.speed)
        self.commands = self._combo("Printer Commands", "Try the other one if the test shows no "
                                    "difference or prints stray characters",
                                    COMMANDS, tuning.commands)
        test = Adw.ActionRow(title="Darkness Test",
                             subtitle="Prints a strip at every level, so you can pick the best")
        button = Gtk.Button(label="Print", valign=Gtk.Align.CENTER)
        button.connect("clicked", self._on_test_clicked)
        test.add_suffix(button)
        # Cat printers have only one way to do it, and no cutter.
        self.commands.set_visible(self._printer is None or not self._printer.cat)
        for row in (self.darkness, self.speed, self.commands, test):
            group.add(row)
        return group

    def _combo(self, title: str, subtitle: str, choices: dict[str, str], chosen: str) -> Adw.ComboRow:
        row = Adw.ComboRow(title=title, subtitle=subtitle,
                           model=Gtk.StringList.new(list(choices.values())))
        row.keys = list(choices)
        row.set_selected(row.keys.index(chosen))
        row.connect("notify::selected", self._tuning_changed)
        return row

    def _tuning_changed(self, _row, _param) -> None:
        tuning = Tuning(*(row.keys[row.get_selected()]
                          for row in (self.darkness, self.speed, self.commands)))
        config = cfg.load()
        cfg.set_tuning(config, self._printer, tuning)
        self._store("tuning", config["tuning"])

    def _on_test_clicked(self, _button) -> None:
        self.close()
        self._on_test(self.commands.keys[self.commands.get_selected()])

    # ------------------------------------------------------ after printing

    def _after_group(self) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title="After Each Print",
                                     description="For Inkless and websites. Other apps have these "
                                                 "options in their print dialog.")
        feed = Adw.SpinRow.new_with_range(0, 50, 1)
        feed.set_title("Feed Paper")
        feed.set_subtitle("Millimetres, so the print clears the tear bar")
        feed.set_value(float(self._config["feed_mm"]))
        feed.connect("notify::value", lambda row, _p: self._store("feed_mm", row.get_value()))
        cut = Adw.SwitchRow(title="Cut Paper", subtitle="Only for printers with a cutter",
                            active=bool(self._config["cut"]))
        cut.connect("notify::active", lambda row, _p: self._store("cut", row.get_active()))
        cut.set_visible(self._printer is None or not self._printer.cat)
        group.add(feed)
        group.add(cut)
        return group

    def _store(self, key: str, value) -> None:
        """Change one setting, and keep what the command line changed since."""
        self._config[key] = value
        cfg.save({**cfg.load(), key: value})
