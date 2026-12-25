"""The ``inkless`` command.

    inkless                       open the app
    inkless text "Hello"          print text (or pipe it in: date | inkless text)
    inkless image photo.jpg       print a picture
    inkless qr https://...        print a QR code
    inkless barcode ABC-123       print a barcode
    inkless test                  print the test page
    inkless list [--scan]         show printers
"""

from __future__ import annotations

import argparse
import os
import sys

from . import __version__


def _fail(message: str) -> int:
    print(f"inkless: {message}", file=sys.stderr)
    return 1


def _progress_printer(enabled: bool):
    if not enabled or not sys.stderr.isatty():
        return None

    def progress(sent: int, total: int) -> None:
        width = 30
        done = int(width * sent / total) if total else width
        sys.stderr.write(f"\r  [{'#' * done}{'.' * (width - done)}] {100 * sent // max(total, 1):3d}%")
        if sent >= total:
            sys.stderr.write("\n")
        sys.stderr.flush()

    return progress


def _pick_printer(args, config):
    from .core.printers import default_printer, list_printers
    from .core.transport import parse_printer_spec

    printers = list_printers(config)
    if args.printer:
        printer = parse_printer_spec(args.printer, printers)
        if printer is None:
            raise SystemExit(_fail(f"no printer matches “{args.printer}”. Try: inkless list --scan"))
        return printer
    printer = default_printer(config, printers)
    if printer is None:
        raise SystemExit(_fail(
            "no printer found. Plug one in with USB, or find a Bluetooth one with: "
            "inkless list --scan"
        ))
    return printer


def _output(args, image, config, printer=None) -> int:
    """Print ``image``, or save it when --preview was given."""
    from .core.printers import print_image
    from .core.transport import PrinterError

    if args.preview:
        image.save(args.preview)
        print(f"Saved preview to {args.preview} ({image.width}×{image.height} dots)")
        return 0
    printer = printer or _pick_printer(args, config)
    if not args.quiet:
        print(f"Printing on {printer.name} ({printer.connection})…", file=sys.stderr)
    try:
        print_image(image, printer, config, progress=_progress_printer(not args.quiet))
    except PrinterError as exc:
        return _fail(str(exc))
    except KeyboardInterrupt:
        return _fail("cancelled")
    return 0


def _apply_common(args, config) -> None:
    if args.paper:
        config["paper"] = args.paper
    if args.feed is not None:
        config["feed_mm"] = args.feed
    if args.cut:
        config["cut"] = True


def _render(doc):
    from .core.render import RenderError, render_document

    try:
        return render_document(doc)
    except RenderError as exc:
        raise SystemExit(_fail(str(exc))) from None


def cmd_text(args, config) -> int:
    from .core.document import Document, TextBlock

    text = " ".join(args.text) if args.text else sys.stdin.read()
    text = text.rstrip("\n")
    if not text.strip():
        return _fail("no text given")
    block = TextBlock(text=text, size=args.size, bold=args.bold, italic=args.italic,
                      align=args.align, invert=args.invert, font=args.font)
    return _output(args, _render(Document([block], paper=config["paper"])), config)


def cmd_image(args, config) -> int:
    from .core.document import Document, ImageBlock

    if not os.path.isfile(args.file):
        return _fail(f"no such file: {args.file}")
    block = ImageBlock(path=os.path.abspath(args.file), width=args.width, dither=args.dither,
                       brightness=args.brightness, contrast=args.contrast)
    return _output(args, _render(Document([block], paper=config["paper"])), config)


def cmd_qr(args, config) -> int:
    from .core.document import Document, QRBlock, TextBlock

    blocks = [QRBlock(data=args.data, size=args.size)]
    if args.caption:
        blocks.append(TextBlock(text=args.caption, size=22, align="center"))
    return _output(args, _render(Document(blocks, paper=config["paper"])), config)


def cmd_barcode(args, config) -> int:
    from .core.document import BarcodeBlock, Document, TextBlock

    blocks = [TextBlock(text=args.title, size=26, align="center")] if args.title else []
    blocks.append(BarcodeBlock(data=args.data, format=args.type, size=args.size,
                               height_mm=args.height, show_text=not args.no_text))
    if not args.data.strip():
        return _fail("nothing to encode")
    return _output(args, _render(Document(blocks, paper=config["paper"])), config)


def cmd_print(args, config) -> int:
    from .core.document import Document

    try:
        doc = Document.load(args.file)
    except (OSError, ValueError) as exc:
        return _fail(f"can't open {args.file}: {exc}")
    if not args.paper:
        config["paper"] = doc.paper
    doc.paper = config["paper"]
    return _output(args, _render(doc), config)


def cmd_test(args, config) -> int:
    from .core.templates import test_page

    printer = None if args.preview else _pick_printer(args, config)
    return _output(args, test_page(config["paper"], printer), config, printer)


def cmd_list(args, config) -> int:
    from .core import config as cfg
    from .core.printers import default_printer, list_printers
    from .core.transport import PrinterError, find_bluetooth_printers

    if args.scan:
        print(f"Searching for Bluetooth printers for {args.scan:g} seconds…", file=sys.stderr)
        try:
            found = find_bluetooth_printers(scan_seconds=args.scan)
        except PrinterError as exc:
            print(f"  {exc}", file=sys.stderr)
        else:
            # Remember them: BlueZ forgets unpaired devices soon after a scan.
            known = {p.address: p for p in cfg.remembered_bluetooth(config)}
            known.update((p.address, p) for p in found)
            config["bluetooth_printers"] = [p.to_dict() for p in known.values()][:10]
            cfg.save(config)
            print(f"Found {len(found)} Bluetooth printer(s).", file=sys.stderr)
    printers = list_printers(config)
    if not printers:
        print("No printers found. Plug one in with USB, or run: inkless list --scan")
        return 1
    chosen = default_printer(config, printers)
    for p in printers:
        mark = "*" if chosen and p.key == chosen.key else " "
        note = "" if p.accessible else "  (needs permission: inkless fix-permissions)"
        print(f"{mark} {p.name:<24} {p.connection:<10} {p.address}{note}")
    print("\n* = default. Choose another with: inkless use <name or address>")
    return 0


def cmd_use(args, config) -> int:
    from .core import config as cfg
    from .core.printers import list_printers
    from .core.transport import parse_printer_spec

    printer = parse_printer_spec(args.printer_spec, list_printers(config))
    if printer is None:
        return _fail(f"no printer matches “{args.printer_spec}”")
    cfg.remember_printer(config, printer)
    cfg.save(config)
    print(f"Default printer: {printer.name} ({printer.connection}, {printer.address})")
    return 0


def cmd_status(args, config) -> int:
    from .core.transport import PrinterError, query_status

    printer = _pick_printer(args, config)
    try:
        status = query_status(printer)
    except PrinterError as exc:
        return _fail(str(exc))
    if status is None:
        print(f"{printer.name}: connected (this printer doesn't report its status)")
    else:
        print(f"{printer.name}: {status.summary}")
    return 0 if status is None or status.ready else 2


def cmd_darkness(args, config) -> int:
    from dataclasses import replace

    from .core import config as cfg
    from .core.printers import print_darkness_test
    from .core.transport import PrinterError
    from .core.tuning import COMMANDS, DARKNESS, SPEED

    printer = _pick_printer(args, config)
    tuning = cfg.tuning_for(config, printer)
    changes = {name: value for name, value in (
        ("darkness", args.level), ("speed", args.speed), ("commands", args.commands)) if value}
    if args.test:
        if args.paper:
            config["paper"] = args.paper
        if args.level or args.speed:
            return _fail("the test prints every level. Choose one afterwards")
        try:
            print_darkness_test(printer, config, args.commands or tuning.commands,
                                progress=_progress_printer(True))
        except PrinterError as exc:
            return _fail(str(exc))
        print("Pick the best strip, for example: inkless darkness dark")
        return 0
    if changes:
        tuning = replace(tuning, **changes)
        cfg.set_tuning(config, printer, tuning)
        cfg.save(config)
    print(f"{printer.name}: darkness {DARKNESS[tuning.darkness].lower()}, "
          f"speed {SPEED[tuning.speed].lower()}, {COMMANDS[tuning.commands]} commands")
    if changes:
        print("To use this in other apps too, run: inkless system-add")
    return 0


def cmd_fix_permissions(args, config) -> int:
    from .core import permissions

    ok, message = permissions.install_rule()
    print(message)
    return 0 if ok else 1


def cmd_system_add(args, config) -> int:
    from .core import system
    from .core.transport import PrinterError

    printer = _pick_printer(args, config)
    try:
        name = system.add_printer(printer, args.paper or config["paper"], args.name,
                                  driverless=args.driverless)
    except PrinterError as exc:
        return _fail(str(exc))
    print(f"Added “{name}”. It now appears in the print dialog of every app.")
    print(f"Try it: echo Hello | lp -d {name}")
    return 0


def cmd_system_remove(args, config) -> int:
    from .core import system
    from .core.transport import PrinterError

    try:
        system.remove_printer(args.name)
    except PrinterError as exc:
        return _fail(str(exc))
    print(f"Removed “{args.name}”.")
    return 0


def cmd_ipp_serve(args, config) -> int:
    from .ipp import DEFAULT_PORT
    from .ipp.server import serve

    return serve(args.port or DEFAULT_PORT)


def cmd_share(args, config) -> int:
    from .core import service
    from .core.transport import PrinterError
    from .ipp import SHARE_PORT, discovery, sharing

    if args.action == "serve":
        return sharing.serve(args.port or SHARE_PORT)
    try:
        if args.action == "off":
            sharing.turn_off()
            print("Sharing is off.")
            return 0
        if args.action == "on":
            sharing.turn_on(_pick_printer(args, config), args.paper or config["paper"])
    except PrinterError as exc:
        return _fail(str(exc))
    share = sharing.load()
    if share is None or not service.active(service.SHARE):
        print("Sharing is off. Turn it on with: inkless share on")
        return 0
    address = sharing.local_address()
    print(f"Sharing “{share.title}” ({share.paper}) with everyone on this network.")
    if address:
        print(f"To add it by hand: {address}:{SHARE_PORT}  (ipp://{address}:{SHARE_PORT}{sharing.PATH})")
    else:
        print("This computer isn't on a local network right now.")
    if discovery.state() != discovery.RUNNING:
        if discovery.state() == discovery.MISSING:
            print("Devices can't find it by themselves. Install Avahi: the avahi-daemon package")
        else:
            print(f"Devices can't find it by themselves yet. Run: {discovery.TURN_ON_COMMAND}")
    if command := sharing.firewall_command():
        print(f"Your firewall may block it. To let it through: {command}")
    return 0


def cmd_web(args, config) -> int:
    from .core import service
    from .core.transport import PrinterError
    from .web import DEFAULT_PORT, sites

    action = args.action
    if action == "serve":
        from .web.server import serve

        return serve(args.port or DEFAULT_PORT)
    if action in ("allow", "remove") and not args.site:
        return _fail(f"which website? For example: inkless web {action} https://shop.example")
    try:
        if action == "on":
            service.enable(service.WEB)
            print(f"Websites can now ask to print. Try it: http://127.0.0.1:{DEFAULT_PORT}/")
        elif action == "off":
            service.disable(service.WEB)
            print("Web printing is off.")
        elif action == "allow":
            print(f"{sites.allow(args.site)} can now print.")
        elif action == "remove":
            if not sites.remove(args.site):
                return _fail(f"{args.site} wasn't on the list")
            print(f"{args.site} can't print anymore.")
        else:
            print(f"Web printing is {'on' if service.active(service.WEB) else 'off'}.")
            allowed = sites.allowed()
            print("Allowed websites:" if allowed else "No websites are allowed yet.")
            for site in allowed:
                print(f"  {site}")
    except (PrinterError, ValueError) as exc:
        return _fail(str(exc))
    return 0


def cmd_gui(args, config) -> int:
    from .app.application import run

    return run([sys.argv[0], *args.files])


def build_parser() -> argparse.ArgumentParser:
    from .core.barcode import FORMATS
    from .core.dither import MODES
    from .core.paper import PAPERS
    from .core.tuning import COMMANDS, DARKNESS, SPEED

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-p", "--printer", help="printer to use: usb, /dev/usb/lp0, a Bluetooth address, or a name")
    common.add_argument("--paper", choices=list(PAPERS), help="paper width (default: from settings, 58mm)")
    common.add_argument("--feed", type=float, metavar="MM", help="paper to feed after printing, in mm")
    common.add_argument("--cut", action="store_true", help="cut the paper afterwards (printers with a cutter)")
    common.add_argument("--preview", metavar="FILE.png", help="save what would print as an image instead of printing")
    common.add_argument("-q", "--quiet", action="store_true", help="no progress output")

    parser = argparse.ArgumentParser(
        prog="inkless",
        description="Print text, pictures, QR codes and barcodes on thermal receipt printers.",
        epilog="Run without a command to open the app.",
    )
    parser.add_argument("--version", action="version", version=f"inkless {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    p = sub.add_parser("gui", help="open the app (the default)")
    p.add_argument("files", nargs="*", help="documents or pictures to open")
    p.set_defaults(func=cmd_gui)

    p = sub.add_parser("text", parents=[common], help="print text (from arguments or stdin)")
    p.add_argument("text", nargs="*")
    p.add_argument("-s", "--size", type=int, default=28, help="text size in dots (default 28)")
    p.add_argument("-b", "--bold", action="store_true")
    p.add_argument("-i", "--italic", action="store_true")
    p.add_argument("--invert", action="store_true", help="white text on black")
    p.add_argument("-a", "--align", choices=["left", "center", "right"], default="left")
    p.add_argument("-f", "--font", default="Sans", help="font name, e.g. 'Monospace' or 'DejaVu Serif'")
    p.set_defaults(func=cmd_text)

    p = sub.add_parser("image", parents=[common], help="print a picture")
    p.add_argument("file")
    p.add_argument("-d", "--dither", choices=list(MODES), default="atkinson")
    p.add_argument("-w", "--width", type=int, default=100, help="width in %% of the paper")
    p.add_argument("--brightness", type=int, default=0, help="-100 to 100")
    p.add_argument("--contrast", type=int, default=0, help="-100 to 100")
    p.set_defaults(func=cmd_image)

    p = sub.add_parser("qr", parents=[common], help="print a QR code")
    p.add_argument("data")
    p.add_argument("-c", "--caption", help="text under the code")
    p.add_argument("-s", "--size", type=int, default=60, help="width in %% of the paper")
    p.set_defaults(func=cmd_qr)

    p = sub.add_parser("barcode", parents=[common], help="print a barcode")
    p.add_argument("data", help="text or number; a missing EAN or UPC check digit is added")
    p.add_argument("-t", "--type", choices=list(FORMATS), default="code128",
                   help="default code128, which takes any text")
    p.add_argument("--title", help="text above the barcode, such as a product name")
    p.add_argument("-s", "--size", type=int, default=80, help="largest width in %% of the paper")
    p.add_argument("--height", type=float, default=12, metavar="MM", help="height of the bars")
    p.add_argument("--no-text", action="store_true", help="don't print the text under the bars")
    p.set_defaults(func=cmd_barcode)

    p = sub.add_parser("print", parents=[common], help="print a saved .inkless document")
    p.add_argument("file")
    p.set_defaults(func=cmd_print)

    p = sub.add_parser("test", parents=[common], help="print the test page")
    p.set_defaults(func=cmd_test)

    p = sub.add_parser("list", help="show printers")
    p.add_argument("--scan", type=float, nargs="?", const=10, default=0, metavar="SECONDS",
                   help="also search for Bluetooth printers (default 10 s)")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("use", help="choose the default printer")
    p.add_argument("printer_spec", metavar="PRINTER")
    p.set_defaults(func=cmd_use)

    p = sub.add_parser("status", parents=[common], help="ask the printer how it's doing")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("darkness", help="print darker, lighter or slower")
    p.add_argument("level", nargs="?", choices=list(DARKNESS), help="without one, show the setting")
    p.add_argument("--speed", choices=list(SPEED), help="slow can make small text sharper")
    p.add_argument("--commands", choices=list(COMMANDS),
                   help="printer commands to use, if the test shows no difference")
    p.add_argument("--test", action="store_true", help="print a strip at every level")
    p.add_argument("-p", "--printer", help="printer to set up (default: the default printer)")
    p.add_argument("--paper", choices=list(PAPERS), help="paper width, for the test")
    p.set_defaults(func=cmd_darkness)

    p = sub.add_parser("system-add", help="let every app print on this printer (Ctrl+P)")
    p.add_argument("-p", "--printer", help="printer to add (default: the default printer)")
    p.add_argument("--paper", choices=list(PAPERS), help="paper width")
    p.add_argument("--name", help="name to show in print dialogs")
    p.add_argument("--driverless", action="store_true",
                   help="use IPP instead of the CUPS driver; needs you to be logged in")
    p.set_defaults(func=cmd_system_add)

    p = sub.add_parser("system-remove", help="undo system-add")
    p.add_argument("name")
    p.set_defaults(func=cmd_system_remove)

    p = sub.add_parser("web", help="let websites and web apps print")
    p.add_argument("action", nargs="?", default="status",
                   choices=["status", "on", "off", "allow", "remove", "serve"],
                   help="on/off: the background service; allow/remove: a website; "
                        "serve: run in this terminal")
    p.add_argument("site", nargs="?", help="website for allow and remove")
    p.add_argument("--port", type=int, help="port for serve (default 4655)")
    p.set_defaults(func=cmd_web)

    p = sub.add_parser("share", help="let phones and computers on your network print")
    p.add_argument("action", nargs="?", default="status", choices=["status", "on", "off", "serve"],
                   help="on/off: the background service; serve: run in this terminal")
    p.add_argument("-p", "--printer", help="printer to share (default: the default printer)")
    p.add_argument("--paper", choices=list(PAPERS), help="paper width")
    p.add_argument("--port", type=int, help="port for serve (default 4657)")
    p.set_defaults(func=cmd_share)

    p = sub.add_parser("ipp-serve", help="run the driverless printer service in this terminal")
    p.add_argument("--port", type=int, help="port (default 4656)")
    p.set_defaults(func=cmd_ipp_serve)

    p = sub.add_parser("fix-permissions", help="let this user print over USB without sudo")
    p.set_defaults(func=cmd_fix_permissions)
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        args = parser.parse_args(["gui"])

    from .core import config as cfg

    config = cfg.load()
    if hasattr(args, "preview"):
        _apply_common(args, config)
    return args.func(args, config)


if __name__ == "__main__":
    sys.exit(main())
