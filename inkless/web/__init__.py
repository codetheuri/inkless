"""The local web API: lets websites and local programs print.

Security model, in short:

* The server only listens on this computer (127.0.0.1).
* Any website could try to reach it, so browsers must send an Origin the user
  has approved. Browsers don't let pages fake that header.
* The Host header must be ours, which stops DNS rebinding.
* Requests must be JSON, so a plain HTML form can't trigger a print.
* Requests carry content, never file names or addresses to fetch.

Programs running on this computer don't need approval: they could already
print without our help.
"""

DEFAULT_PORT = 4655  # "INKL" on a phone keypad
