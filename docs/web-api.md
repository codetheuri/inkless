# Printing from websites and scripts

Inkless can let web apps (a till, a kitchen screen, a ticket system) print on the receipt printer
of the computer they're opened on, without a print dialog. Scripts on that computer can use the
same API.

## Turn it on

In Inkless: **☰ → Web Printing…**, then switch on **Let Websites Print**. Or run `inkless web on`.

Open <http://127.0.0.1:4655/> for a playground with a live preview.

## From a website

Copy [inkless.js](../inkless/data/web/inkless.js) into your site.

```html
<script src="inkless.js"></script>
<button id="print">Print receipt</button>
<script>
  const inkless = new Inkless();

  document.getElementById("print").addEventListener("click", async () => {
    try {
      await inkless.connect(); // asks the user, the first time only
      await inkless.print([
        { type: "text", text: "MY SHOP", size: 44, bold: true, align: "center" },
        { type: "items", rows: [["Coffee", "2", "5.00"], ["Croissant", "1", "3.20"]] },
        { type: "divider", style: "double" },
        { type: "items", rows: [["TOTAL", "8.20"]], size: 32, bold: true },
        { type: "qr", data: "https://example.com/receipt/1042", size: 40 },
      ]);
    } catch (error) {
      alert(error.message); // error.code is listed below
    }
  });
</script>
```

| Method | Result |
| --- | --- |
| `connect()` | Asks to use the printer. Call it before anything else. |
| `print(blocks, options)` | Prints, and resolves once everything was sent to the printer |
| `preview(blocks, options)` | A PNG `Blob` of what `print()` would put on paper |
| `status()` | `{ printer, ready, status, paper, version }` |
| `printers()` | `[{ name, connection, default }]` |
| `Inkless.image(source, options)` | An image block from a file input's file, a `Blob` or a canvas |

**The site must use `https://`** (or be on `localhost`). Chrome and other Chromium browsers also
ask the user whether the site may connect to apps on the device. Call `connect()` from a button,
so the user knows why they're being asked. If they say no, `connect()` fails with `unreachable`.

## From a script

Programs on the same computer don't need permission.

```sh
curl http://127.0.0.1:4655/v1/print \
  -H "Content-Type: application/json" \
  -d '{"blocks": [{"type": "text", "text": "Hello"}], "wait": true}'
```

```php
$request = json_encode(["blocks" => [["type" => "text", "text" => "Hello"]], "wait" => true]);
$curl = curl_init("http://127.0.0.1:4655/v1/print");
curl_setopt_array($curl, [
    CURLOPT_POSTFIELDS => $request,
    CURLOPT_RETURNTRANSFER => true,
    CURLOPT_HTTPHEADER => ["Content-Type: application/json"],
]);
$job = json_decode(curl_exec($curl), true); // ["state" => "done", ...]
```

PHP runs on the server, so this only works when the server is the computer with the printer.
Otherwise, print from the browser with `inkless.js`.

## Endpoints

| Request | Answer |
| --- | --- |
| `GET /v1/status` | The default printer and whether it's ready |
| `GET /v1/printers` | The printers Inkless knows |
| `POST /v1/connect` | Asks the user to allow the calling website. Send `{}`. |
| `POST /v1/print` | `202` and a job. With `"wait": true`: `200` when done, `502` if it failed, or `202` if it's still going after 90 seconds. |
| `GET /v1/jobs/ID` | `{ id, state, printer, error }`; state is `queued`, `printing`, `done` or `failed` |
| `POST /v1/preview` | A PNG |

`print` and `preview` take a JSON object:

| Field | Meaning |
| --- | --- |
| `blocks` | What to print, from top to bottom (required) |
| `paper` | `"58mm"` or `"80mm"` |
| `printer` | A printer's name from `/v1/printers` |
| `copies` | 1 to 20 |
| `cut` | `true` to cut the paper afterwards |
| `feed_mm` | Blank paper after the print, 0 to 100 |
| `wait` | `true` to answer only when the print is finished |

Left out, `paper`, `printer`, `cut` and `feed_mm` follow the user's settings in Inkless.

## Blocks

Every field except those in bold is optional. Sizes of text are in dots; there are 8 per millimetre.

| Type | Fields |
| --- | --- |
| `text` | **`text`**, `size` (28), `font` ("Sans"), `bold`, `italic`, `underline`, `invert`, `align` (`left`, `center`, `right`), `line_spacing` (1) |
| `items` | **`rows`**: lists of up to 4 texts, such as `["Coffee", "2.50"]`; `size` (24), `font`, `bold` |
| `image` | **`data`**: base64 or a `data:` URL; `width` (100, percent), `align`, `dither` (`atkinson`, `floyd`, `ordered`, `threshold`), `brightness` and `contrast` (-100 to 100), `auto_contrast`, `invert` |
| `qr` | **`data`**, `size` (60, percent), `align`, `error_correction` (`L`, `M`, `Q`, `H`) |
| `qr` for Wi-Fi | `kind: "wifi"`, **`wifi_ssid`**, `wifi_password`, `wifi_security` (`WPA`, `WEP`, `nopass`), `wifi_hidden` |
| `barcode` | **`data`**, `format` (`code128`, `ean13`, `ean8`, `upca`), `size` (80, percent at most), `height_mm` (12), `show_text` (true), `align` |
| `divider` | `style` (`solid`, `dashed`, `dotted`, `double`, `zigzag`, `cut`), `thickness`, `spacing` |
| `space` | `height_mm` (5) |

A print can have 500 blocks, 12 MB of data and 3 metres of paper.

## Errors

Errors look like `{"error": {"code": "...", "message": "..."}}`. In `inkless.js` they're thrown as
an `InklessError` with the same `code` and `message`.

| Code | Meaning |
| --- | --- |
| `unreachable` | `inkless.js` only: Inkless isn't running, the browser blocked the connection, or `connect()` wasn't called |
| `not_allowed` | The user said no. They aren't asked again for 10 minutes. |
| `bad_request` | Something in the request is wrong; the message says what |
| `too_large` | More than 12 MB |
| `printer` | No printer, out of paper, switched off… |
| `busy` | Too many prints are waiting, or the user is being asked about another site |

"Done" means the printer received everything. Most of these printers can't confirm that the paper
came out.

## Security

- Inkless listens on `127.0.0.1` only. Other computers can't reach it.
- Each website needs the user's permission once. Remove it in **Web Printing…** or with
  `inkless web remove SITE`.
- An allowed website can print and see printer names and status. It can't read files, choose
  devices, or make Inkless download anything.
- Any program running on the computer can print, just as it could without Inkless.

## Command line

```sh
inkless web                             # is it on? which websites are allowed?
inkless web on                          # start now and at every login
inkless web off
inkless web allow https://shop.example  # skip the question, e.g. when setting up a till
inkless web remove https://shop.example
inkless web serve --port 5000           # run in this terminal, without systemd
```
