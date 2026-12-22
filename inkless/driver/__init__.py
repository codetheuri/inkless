"""The CUPS driver: lets any Linux app print on a thermal printer.

CUPS runs two small programs for each job, both thin wrappers around this
package:

* ``rastertoinkless`` (raster.py, filter.py) turns pages into ESC/POS;
* ``inkless`` (backend.py) sends the result over USB or Bluetooth.

ppd.py generates the printer descriptions that tie them together. Nothing in
here may import GTK: these programs run as the ``lp`` user, without a display.
"""
