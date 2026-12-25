# Inkless

**Friendly printing for thermal receipt printers on Linux.**
Receipts, labels, notes, photos, QR codes and barcodes, over USB or Bluetooth. No drivers to hunt for, no `sudo`, no fuss.

![Inkless editing a receipt, with a live preview of the paper](docs/screenshot.png)

Cheap 58 mm and 80 mm thermal printers usually ship with drivers for Windows and macOS only.
Linux doesn't need them: the kernel already speaks USB printer, and Bluetooth printers speak a
simple serial protocol. Inkless adds the missing parts: a friendly app, a command line tool,
and the one-time permission setup.

> **Status:** everything described here is built and covered by automated tests, but only some of it
> has been tried on real printers. See [what still needs testing](#project-status), and please
> report how yours does.

## Features

- **What you see is what prints.** The preview shows every single dot, at any zoom.
- **Blocks you stack:** text, item lists with aligned prices, pictures, QR codes, barcodes, dividers and
  blank space.
- **Any font, any language.** Text is drawn by Pango (the engine GTK uses), so Arabic, Chinese,
  Cyrillic and emoji print correctly, even though the printer has no such fonts.
- **Photos that look good on thermal paper,** with four dithering styles (Atkinson,
  Floyd–Steinberg, ordered, threshold), brightness and contrast.
- **Barcodes that scan:** Code 128, EAN-13 (and ISBN), EAN-8 and UPC-A. Check digits are added or
  verified, and bars are never printed too fine to read.
- **Wi-Fi QR codes.** Type a network name and password; guests scan to join.
- **Print from any app.** Add the printer to your system once, then press Ctrl+P in Firefox,
  LibreOffice or anything else. Blank space is skipped to save paper.
- **Print from your phone.** Share the printer with phones and computers on your network. See
  [below](#printing-from-phones-and-other-computers).
- **Print from websites.** Web apps can print receipts without a print dialog, once you allow
  them. See [Printing from websites and scripts](docs/web-api.md).
- **USB and Bluetooth**, found automatically. Many Bluetooth printers don't even need pairing.
- **Cat printers** too: the tiny ones that normally only work with a phone app.
- **Printer status:** ready, out of paper or cover open, when the printer reports it.
- **Templates:** receipt, Wi-Fi card, to-do note, address label, price tag, photo print.
- **Watch it print:** a print head line follows the data as it's sent. Cancel any time.
- **Command line:** `date | inkless text`, `inkless image cat.jpg`, `inkless qr https://…`
- Drag and drop pictures, documents or text onto the window. Your work is saved automatically.

## Install

You need a Linux desktop with **GTK 4.12+ and libadwaita 1.5+**: Ubuntu 24.04, Debian 13,
Fedora 40, Arch, or anything newer.

**Debian, Ubuntu, Kali, Mint:** download the `.deb` from the
[releases page](https://github.com/codetheuri/inkless/releases), then:

```sh
sudo apt install ./inkless_*_all.deb
```

No download there yet? Build it yourself: get the source as shown below, then run
`packaging/build-deb.sh`. The package appears in `dist/`.

**Other distributions:** use the installer script.

```sh
git clone https://github.com/codetheuri/inkless.git
cd inkless
./install.sh
```

The installer:

1. checks for its dependencies (PyGObject, GTK 4, libadwaita, Pillow, qrcode) and offers to
   install any that are missing with your package manager (apt, dnf, pacman or zypper);
2. installs Inkless under `/usr/local`, adds it to your app menu, and installs the CUPS driver;
3. installs a udev rule so the person logged in can print over USB without `sudo`
   (skip it with `--no-udev`).

To remove everything: `sudo ./uninstall.sh` (your settings are kept).

### Try it without installing

```sh
sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1 python3-pil python3-qrcode
python3 -m inkless
```

If USB printing says "no permission", click **Fix…** in the app (or run
`python3 -m inkless fix-permissions`). That installs the same udev rule as the installer.

## Using the app

1. **Pick your printer** with the chip at the top left. USB printers show up when plugged in.
   For Bluetooth, switch the printer on and choose **Search for Bluetooth Printers**.
2. **Build your print** from blocks: click *Text*, *Items*, *Image*, *QR Code*, *Barcode*,
   *Divider* or *Space*, or start from a template in the menu (☰ → New from Template).
3. **Press Print** (Ctrl+P).

Use **☰ → Print Test Page** to check your printer: it prints a ruler with a bar at each edge,
so you can see whether the full width prints. It also prints samples of each dithering style
and of several scripts.

### Too pale, or too dark?

Open **☰ → Print Settings…** and print the **Darkness Test**. It prints a strip at every level: pick
the one with the blackest black where the text is still sharp. If all strips look the same, or
stray characters appear, choose the other *Printer Commands* and test again.

*Slow* speed can make small text and barcodes sharper. Darker prints take longer, use more power,
and wear the print head a little faster, so go no darker than you need. While both are *Normal*,
Inkless leaves the printer's own settings alone.

## Printing from other apps

Choose your printer in Inkless, then **☰ → Use in All Apps…** (or run `inkless system-add`).
It now appears in every print dialog, over USB or Bluetooth. If the printer is off or out of
paper, jobs wait and print once it's ready.

The print dialog offers these options:

| Option | Choices |
| --- | --- |
| Paper Size | 100 mm to 1 m long, or a custom size |
| Picture Style | Crisp, Smooth, Retro, Pure Black and White |
| Save Paper | Skip blank space above and below (default), only below, or print the full page |
| Feed After Printing | 0, 5, 12 or 25 mm |
| Cut Paper | Never, after each job, after each page |
| Darkness, Speed | As in the app's Print Settings, unless you choose otherwise |

After changing darkness or speed in the app, or updating Inkless, choose **Use in All Apps…** again
to pass the change on.

From a terminal: `lp -d MP583 file.pdf`. Undo it with `inkless system-remove MP583`.

### Without a driver

CUPS 3, the next version of the Linux printing system, won't support printer drivers. Inkless is
ready for that: it can also act as a modern driverless (IPP) printer.

```sh
inkless system-add --driverless
```

This switches the printer over; run `inkless system-add` to switch back. For now the driver is
the better choice. The driverless printer needs you to be logged in, because it's a background
service of your user account, and print dialogs show fewer options for it: paper size, copies
and cutting.

## Printing from phones and other computers

Turn on **☰ → Share on Your Network…** (or run `inkless share on`). Phones, tablets and computers
on the same network can then print on your receipt printer without installing anything:

- **Android and iPhone:** open a page or picture, choose *Print* (often under *Share*), and pick
  the printer, for example "MP583 @ laptop".
- **Linux and Mac:** it shows up in the print dialog, or add it in the printer settings.

Your computer passes the prints on, so it has to be on, with you logged in. Large pages lose their
blank margins and shrink to the width of the paper. On Android, choose the 54 × 86 mm paper size;
long pages come out as one strip.

Sharing is off until you turn it on, because **everyone on the network can print** while it's on,
also on public Wi-Fi. Prints aren't encrypted. Devices only see their own prints, can't reach
your other printers, and can print at most 3 m at a time.

> Sharing is new, and hasn't been tried with real phones yet. Please open an issue to say how it
> went with yours, with the output of `journalctl --user -u inkless-share`.

## Printing from websites

Turn on **☰ → Web Printing…** (or run `inkless web on`). Web apps then print with a few lines of
JavaScript, and scripts with a plain HTTP request:

```js
const inkless = new Inkless();
await inkless.connect(); // asks the user, the first time only
await inkless.print([{ type: "items", rows: [["Coffee", "2.50"]] }]);
```

Try it in the playground at <http://127.0.0.1:4655/>, or read the [guide](docs/web-api.md).

## Command line

```sh
inkless                              # open the app
inkless text "Hello, world"          # print text
date | inkless text --size 40 --bold # ...or pipe it in
inkless image photo.jpg --dither floyd
inkless qr "https://example.com" --caption "Scan me"
inkless barcode TICKET-0042          # Code 128, takes any text
inkless barcode 4006381333931 --type ean13 --title "Pencils"
inkless print shopping-list.inkless  # a document saved from the app
inkless test                         # the test page
inkless list --scan                  # find printers, including Bluetooth
inkless use MP583                    # set the default printer
inkless status                       # ready? out of paper?
inkless darkness --test              # which darkness looks best?
inkless darkness dark                # use that one from now on
inkless system-add                   # let every app print on it
inkless web on                       # let websites ask to print
inkless share on                     # let phones and computers on your network print
```

Every printing command accepts `--preview out.png` to save the result as an image instead of
printing, `-p/--printer` to choose a printer (`usb`, `/dev/usb/lp0`, a Bluetooth address or a
name), `--paper 80mm`, `--feed MM` and `--cut`.

## Printers

Inkless should work with most 58 mm and 80 mm **ESC/POS** thermal printers that connect as a
**USB printer**, over **Bluetooth Classic** (serial port profile) or over **Bluetooth Low
Energy**. That covers the large family of no-name receipt printers sold under many brands.

| Printer | USB | Bluetooth | Notes |
| --- | --- | --- | --- |
| MP583 (USB ID `0483:5840`, "MIAOBAO 58Printer") | ✓ * | ✓ | No pairing needed |

\* It prints over USB on Linux, but Inkless itself has only been tried with it over Bluetooth.

Tried another one? Please open an issue or pull request to add it to the table, whether it
worked or not. Include the output of `inkless list` and `lsusb`.

Low Energy support is new and has only been tested against a simulated printer, so reports are
especially welcome. If a printer has both kinds of Bluetooth, Inkless uses Classic, which is
faster. To use Low Energy anyway: `inkless use ble:00:11:22:33:44:55`, with your printer's address.

### Cat printers

"Cat printers" are the tiny, cheap Bluetooth printers for notes, photos and stickers, often shaped
like a cat, that normally only work with a phone app (Fun Print, iPrint, iBleem and others). They
have their own languages instead of ESC/POS, and Inkless speaks the two common ones:

- **Classic:** GB01, GB02, GB03, GT01, YT01, MX05 to MX10, X5, X6 and many others
- **New:** MXW01

Search for them like any Bluetooth printer. Everything works the same: the app, Ctrl+P, websites
and phones. Choose 58 mm paper.

This was built from what other open-source projects found out and has **only been tested against
simulated printers**. Please report how yours does, with its Bluetooth name. Darker prints heat the
paper more, and some of these printers may not protect themselves from overheating. Inkless stays
well below the maximum, but don't leave one alone during a long, dark print. Not supported: gray
prints on the MXW01, and models that ask the app to identify itself first.

## Troubleshooting

**"No permission to use the printer."** Click *Fix…* in the app, or run
`inkless fix-permissions`. On systems without systemd seats, run
`sudo usermod -aG lp $USER` and log out and back in instead.

**Bluetooth: "Couldn't reach the printer."** Most printers accept one connection at a time.
Disconnect your phone from the printer (or switch its Bluetooth off), then try again. If it
still fails, pair the printer in your Bluetooth settings; the PIN is usually `0000` or `1234`.

**Prints are garbled, have gaps, or stop halfway (Bluetooth).** The printer received data faster
than it could print. Please open an issue with your printer model. (Data is currently sent at
about 16 KB/s, see `BluetoothTransport` in `inkless/core/transport.py`, or at most 10 KB/s over
Low Energy, see `BleTransport` in `inkless/core/ble.py`. For cat printers it's 3 to 5 KB/s, see
`bytes_per_second` in `inkless/core/cat.py`.)

**Your Bluetooth printer isn't found.** Switch it off and on, then search again. If it still
doesn't appear, run `bluetoothctl devices` right after a search, and open an issue with the name
your printer has in that list.

**Another app's print never comes out.** Run `lpstat -p` to see what the printer is waiting for.
Only one program can use the printer at a time, so close other apps that are connected to it.

**A phone doesn't list the shared printer.** Run `inkless share` to see what's in the way: network
discovery (Avahi) may be off, or a firewall may block port 4657. The phone has to be on the same
Wi-Fi, and guest networks often keep devices apart. On Android you can also add the address that
`inkless share` shows by hand, under Settings → Printing → Default Print Service.

**The edges of the test page are cut off.** Your printer may print fewer than 384 dots per line.
Please open an issue with a photo of the test page.

## How it works

```
document (blocks) ──render──▶ black & white image ──ESC/POS──▶ bytes ──▶ USB or Bluetooth
```

- `inkless/core/render.py` turns blocks into one image exactly as wide as the paper
  (384 dots for 58 mm, 576 for 80 mm, at 203 dpi), using Pango for text and Pillow for pictures.
- `inkless/core/dither.py` converts gray to black and white dots.
- `inkless/core/escpos.py` encodes the image as `GS v 0` raster commands, a part of ESC/POS
  that practically every thermal printer supports, and decodes status replies.
- `inkless/core/transport.py` finds printers (`/sys/class/usbmisc` for USB, BlueZ over D-Bus
  for Bluetooth) and sends the bytes to `/dev/usb/lpN` or an RFCOMM socket. `ble.py` does the
  same for Low Energy, where BlueZ delivers the bytes in small pieces.
- `inkless/core/cat.py` speaks to cat printers: it gets the image back out of the ESC/POS and
  sends it in their language, so nothing else needs to know about them.
- `inkless/driver/` is the CUPS driver: `rastertoinkless` converts pages from other apps with
  the same dithering and encoding code, the `inkless` backend delivers them, and `ppd.py`
  generates the printer descriptions.
- `inkless/ipp/` is the driverless printer: a small IPP server that only listens on this
  computer, tested with the official IPP 2.0 conformance suite. `sharing.py` is its variant for
  the local network, and `discovery.py` announces that one through Avahi.
- `inkless/web/` is the local web API: a small HTTP server that only listens on this computer,
  run by a systemd user service.
- `inkless/app/` is the GTK 4 + libadwaita interface; `inkless/cli.py` is the command line.

Everything prints as an image, so output is identical on every printer, and the preview is exact.

## Development

```sh
python3 -m venv --system-site-packages .venv   # system site packages provide PyGObject
.venv/bin/pip install qrcode pytest zxing-cpp   # zxing-cpp reads barcodes in the tests
.venv/bin/python -m inkless                     # run the app from source
.venv/bin/python -m pytest                      # run the tests
```

`INKLESS_SCREENSHOT=out.png python3 -m inkless` saves a screenshot of the window once it has
rendered, then quits. This is handy for checking UI changes, including headless runs under
`xvfb-run`.

To release a version, set it in `inkless/__init__.py` and `pyproject.toml`, describe it in
`CHANGELOG.md`, and push a tag such as `v1.0.0`. GitHub runs the tests, builds the `.deb` and
drafts the release.

## Project status

Everything planned for the first versions is built; the [changelog](CHANGELOG.md) has the details.
What's missing before 1.0 is experience with real hardware. These parts have only been tested with
simulated printers and devices:

- [ ] Printing from the app over USB
- [ ] Barcodes on real paper, read by a real scanner
- [ ] Darkness and speed settings
- [ ] Printing from real Android phones and iPhones
- [ ] 80 mm paper
- [ ] Bluetooth Low Energy receipt printers
- [ ] Cat printers

If you can try one of these, please [open an issue](https://github.com/codetheuri/inkless/issues)
to say how it went, whether it worked or not.

## License

MIT. See [LICENSE](LICENSE).
