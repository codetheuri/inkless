"""The live preview: a strip of receipt paper coming out of a printer slot.

Dots are drawn with nearest-neighbour scaling so every printed dot stays a
crisp square at any zoom level or screen scale. While printing, the part
that hasn't printed yet is faded and a "print head" line moves down it.
"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Graphene, Gsk, Gtk  # noqa: E402

MARGIN_TOP = 40
MARGIN_BOTTOM = 56
MARGIN_SIDE = 32
TEAR = 8  # height of the torn zigzag edge, in screen pixels


def _rgba(spec: str) -> Gdk.RGBA:
    color = Gdk.RGBA()
    color.parse(spec)
    return color


# Note: don't chain `Graphene.Rect().init(...)`. The value it returns points
# into the temporary object, which Python frees immediately.
def _rect(x: float, y: float, w: float, h: float) -> Graphene.Rect:
    rect = Graphene.Rect()
    rect.init(x, y, w, h)
    return rect


def _rounded(rect: Graphene.Rect, radius: float) -> Gsk.RoundedRect:
    rounded = Gsk.RoundedRect()
    rounded.init_from_rect(rect, radius)
    return rounded


class PaperView(Gtk.Widget):
    __gtype_name__ = "InklessPaperView"

    def __init__(self) -> None:
        super().__init__()
        self.texture: Gdk.Texture | None = None
        self.dots = (384, 160)
        self.zoom: float | None = None  # None = fit the available width
        self.progress: float | None = None
        self.set_hexpand(True)
        self.set_vexpand(True)
        Adw.StyleManager.get_default().connect("notify::dark", lambda *_: self.queue_draw())

    # ------------------------------------------------------------ state

    def set_image(self, image) -> None:
        """Show a grayscale PIL image (one pixel per printed dot)."""
        gray = image.convert("L")
        data = GLib.Bytes.new(gray.tobytes())
        self.texture = Gdk.MemoryTexture.new(
            gray.width, gray.height, Gdk.MemoryFormat.G8, data, gray.width
        )
        resized = self.dots != gray.size
        self.dots = gray.size
        if resized:
            self.queue_resize()
        self.queue_draw()

    def set_zoom(self, zoom: float | None) -> None:
        """A fixed zoom factor, or None to fit the available width."""
        self.zoom = zoom
        self.queue_resize()

    def zoom_for_width(self, width: int) -> float:
        if self.zoom is not None:
            return self.zoom
        fit = (width - 2 * MARGIN_SIDE) / max(1, self.dots[0])
        # Quarter steps keep dots evenly sized; never blow up past 3x.
        return min(max(int(fit * 4) / 4, 0.5), 3.0)

    @property
    def current_zoom(self) -> float:
        return self.zoom_for_width(self.get_width() or 2 * self.dots[0])

    def set_progress(self, fraction: float | None) -> None:
        self.progress = fraction
        self.queue_draw()

    # ----------------------------------------------------------- layout

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, orientation, for_size):
        width, height = self.dots
        if orientation == Gtk.Orientation.HORIZONTAL:
            if self.zoom is None:
                return int(width * 0.5) + 2 * MARGIN_SIDE, width * 2 + 2 * MARGIN_SIDE, -1, -1
            size = int(width * self.zoom) + 2 * MARGIN_SIDE
            return size, size, -1, -1
        zoom = self.zoom_for_width(for_size if for_size > 0 else width * 2 + 2 * MARGIN_SIDE)
        size = int(height * zoom) + MARGIN_TOP + TEAR + MARGIN_BOTTOM
        return size, size, -1, -1

    def _device_scale(self) -> float:
        native = self.get_native()
        surface = native.get_surface() if native else None
        try:
            return surface.get_scale() if surface else float(self.get_scale_factor())
        except AttributeError:  # GTK < 4.12
            return float(self.get_scale_factor())

    # ------------------------------------------------------------ paint

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        dark = Adw.StyleManager.get_default().get_dark()
        dots_w, dots_h = self.dots
        zoom = self.zoom_for_width(self.get_width())
        pw = round(dots_w * zoom)
        ph = round(dots_h * zoom)
        x0 = max(MARGIN_SIDE, (self.get_width() - pw) // 2)
        y0 = MARGIN_TOP

        # Soft shadow under the paper.
        snapshot.append_outset_shadow(
            _rounded(_rect(x0, y0, pw, ph), 2),
            _rgba("rgba(0,0,0,0.45)" if dark else "rgba(0,0,0,0.16)"),
            0, 3, 0, 14,
        )

        # The paper, with a torn zigzag bottom edge.
        cr = snapshot.append_cairo(_rect(x0, y0, pw, ph + TEAR))
        cr.set_source_rgb(1, 1, 1)
        cr.move_to(x0, y0)
        cr.line_to(x0 + pw, y0)
        cr.line_to(x0 + pw, y0 + ph)
        tooth = max(6.0, pw / 32)
        x = x0 + pw
        down = True
        while x > x0:
            x = max(x0, x - tooth / 2)
            cr.line_to(x, y0 + ph + (TEAR if down else 0))
            down = not down
        cr.close_path()
        cr.fill()

        if self.texture is not None:
            # Whole screen pixels per dot: keep dots crisp. Otherwise smooth,
            # which avoids moire stripes on dithered photos.
            device = zoom * self._device_scale()
            crisp = abs(device - round(device)) < 0.01
            snapshot.append_scaled_texture(
                self.texture,
                Gsk.ScalingFilter.NEAREST if crisp else Gsk.ScalingFilter.LINEAR,
                _rect(x0, y0, pw, ph),
            )

        if self.progress is not None:
            head = y0 + ph * min(max(self.progress, 0.0), 1.0)
            snapshot.append_color(_rgba("rgba(255,255,255,0.72)"),
                                  _rect(x0, head, pw, y0 + ph + TEAR - head))
            accent = _accent()
            snapshot.push_rounded_clip(_rounded(_rect(x0 - 10, head - 2, pw + 20, 4), 2))
            snapshot.append_color(accent, _rect(x0 - 10, head - 2, pw + 20, 4))
            snapshot.pop()

        # The printer's paper slot, drawn last so the paper comes out of it.
        slot = _rect(x0 - 22, y0 - 18, pw + 44, 20)
        snapshot.append_outset_shadow(_rounded(slot, 10), _rgba("rgba(0,0,0,0.25)"), 0, 2, 0, 6)
        snapshot.push_rounded_clip(_rounded(slot, 10))
        snapshot.append_color(_rgba("#3d3846" if not dark else "#5e5c64"), slot)
        snapshot.append_color(_rgba("#241f31"), _rect(x0 - 6, y0 - 4, pw + 12, 6))
        snapshot.pop()


def _accent() -> Gdk.RGBA:
    try:
        return Adw.StyleManager.get_default().get_accent_color_rgba()
    except AttributeError:  # libadwaita < 1.6
        return _rgba("#3584e4")
