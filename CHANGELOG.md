# Changelog

## 0.6.0

- **Print from phones and other computers:** ☰ → Share on Your Network (or `inkless share on`)
  offers your printer to everyone on the same network. It's made for Android, iPhone, Mac and
  Linux, with nothing to install on them. It's off until you turn it on.
- Pages from other apps are converted several times faster.

Sharing was tested with CUPS on another (simulated) computer and against what Android's print
service expects, but not yet with real phones. Reports are very welcome.

## 0.5.0

- **Driverless printing:** `inkless system-add --driverless` sets the printer up over IPP, without
  a CUPS driver. This is how printing will work from CUPS 3 on.
- When another program is using the printer for a moment, Inkless now waits for it instead of
  failing with "Device or resource busy".

## 0.4.0

The first public release.

- **Design and print** receipts, labels, photos, QR codes and barcodes on 58 mm and 80 mm
  ESC/POS thermal printers, over USB or Bluetooth, with a preview of every dot.
- **Barcodes:** Code 128, EAN-13 (and ISBN), EAN-8 and UPC-A. Typos in product numbers are
  caught, and codes too long to scan are refused.
- **Print from any app:** add the printer to your system, then use Ctrl+P anywhere.
- **Print from websites and scripts:** a local web API with a small JavaScript client. Each
  website needs your permission first.
- **Command line:** `inkless text`, `image`, `qr`, `barcode` and more.

Developed with an MP583 (58 mm), mostly over Bluetooth. Other ESC/POS printers should work, and
reports about USB and 80 mm printers are especially welcome.
