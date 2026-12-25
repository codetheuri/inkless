"""A driverless printer: IPP in, ESC/POS out the other side.

Printing systems are giving up on drivers. They expect a printer to speak IPP
(RFC 8011) and to describe itself, as in the "IPP Everywhere" standard. This
package makes a receipt printer look like that to CUPS:

    protocol.py   IPP messages to and from bytes
    printer.py    what the printer says about itself, and its jobs
    server.py     HTTP on 127.0.0.1, for this computer
    sharing.py    the same for the local network: phones and other computers
    discovery.py  announcing the shared printer, so they find it

On this computer the printer is named in the address, so there's nothing to
configure:

    ipp://localhost:4656/ipp/print/58mm/bluetooth/00-11-22-33-44-55
    ipp://localhost:4656/ipp/print/80mm/usb/0483/5840
"""

DEFAULT_PORT = 4656
SHARE_PORT = 4657
