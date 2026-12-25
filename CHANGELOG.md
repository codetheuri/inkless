# Changelog

## 0.9.0

- **Cat printers:** the tiny Bluetooth printers that normally only work with a phone app, such as
  GB01, GB02, GB03, GT01, MX05 to MX10, X6 and MXW01. They appear in the Bluetooth search and work
  everywhere: in the app, with Ctrl+P, from websites and from phones.
- Darkness and speed settings work on them too (the MXW01 only has darkness), within safe limits.
- Inkless now also shows when a printer reports that it's too hot or its battery is low.

This was tested against simulated printers, not yet real ones. If you have a cat printer, please
report how it goes, with the name it has in the Bluetooth search.

## 0.8.0

- **Bluetooth Low Energy:** receipt printers that only have this kind of Bluetooth now appear in
  the search and work like any other. Printers that also have classic Bluetooth keep using that,
  because it's faster.

This was tested against a simulated printer, not yet a real one. If you have a Low Energy receipt
printer, please report how it goes. "Cat printers" have a language of their own and still don't work.

## 0.7.0

- **Darker, lighter or slower prints:** ☰ → Print Settings (or `inkless darkness dark`). It applies
  to the app, the command line, websites and phones, and is an option for other apps.
- **Darkness test:** prints a strip at every level, so you can pick the best one for your printer.
- The app now has settings for feeding and cutting the paper after each print.

Printers don't agree on how to set darkness, so Inkless knows two sets of commands. These haven't
been tried on many printers yet: please report what the darkness test shows on yours.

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
