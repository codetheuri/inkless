"use strict";

const EXAMPLES = {
  "Receipt": [
    { type: "text", text: "MY SHOP", size: 44, bold: true, align: "center" },
    { type: "text", text: "12 Market Street", size: 20, align: "center" },
    { type: "divider", style: "dashed" },
    { type: "items", rows: [["Coffee", "2", "5.00"], ["Croissant", "1", "3.20"]] },
    { type: "divider", style: "double" },
    { type: "items", rows: [["TOTAL", "8.20"]], size: 32, bold: true },
    { type: "space", height_mm: 3 },
    { type: "qr", data: "https://example.com/receipt/1042", size: 40 },
    { type: "text", text: "Thank you!", size: 22, align: "center" },
  ],
  "Kitchen order": [
    { type: "text", text: "TABLE 7", size: 64, bold: true, invert: true, align: "center" },
    { type: "items", rows: [["Fish and chips", "2"], ["Garden salad", "1"]], size: 34, bold: true },
    { type: "text", text: "No onions in the salad", size: 26, underline: true },
    { type: "divider", style: "cut" },
  ],
  "Queue ticket": [
    { type: "text", text: "Your number", size: 26, align: "center" },
    { type: "text", text: "A042", size: 130, bold: true, align: "center" },
    { type: "text", text: "6 people are ahead of you", size: 22, align: "center" },
  ],
  "Price tag": [
    { type: "text", text: "House Blend Coffee", size: 30, bold: true, align: "center" },
    { type: "text", text: "7.50", size: 90, bold: true, align: "center" },
    { type: "barcode", format: "ean13", data: "2000000001043" },
  ],
  "Wi-Fi card": [
    { type: "text", text: "Free Wi-Fi", size: 40, bold: true, align: "center" },
    { type: "qr", kind: "wifi", wifi_ssid: "MyNetwork", wifi_password: "password", size: 70 },
    { type: "text", text: "Scan to join", size: 22, align: "center" },
  ],
};

const $ = (id) => document.getElementById(id);
const inkless = new Inkless({ port: Number(location.port) || 80 });
// Talk to the same address this page came from (127.0.0.1 or localhost).
inkless.base = `${location.origin}/v1`;

function format(blocks) {
  return `[\n${blocks.map((block) => `  ${JSON.stringify(block)}`).join(",\n")}\n]`;
}

function say(text) {
  $("message").textContent = text;
}

function readBlocks() {
  try {
    return JSON.parse($("code").value);
  } catch (error) {
    throw new Error(`The JSON has a mistake: ${error.message}`);
  }
}

let previewTimer;
let previewNumber = 0;

async function updatePreview() {
  const number = ++previewNumber;
  try {
    const blob = await inkless.preview(readBlocks());
    if (number !== previewNumber) return; // a newer edit is on its way
    URL.revokeObjectURL($("preview").src);
    $("preview").src = URL.createObjectURL(blob);
    say("");
  } catch (error) {
    if (number === previewNumber) say(error.message);
  }
}

async function updateStatus() {
  try {
    const { printer, status } = await inkless.status();
    $("status").textContent = `${printer}: ${status}`;
  } catch (error) {
    $("status").textContent = error.message;
  }
}

$("print").addEventListener("click", async () => {
  $("print").disabled = true;
  say("Printing…");
  try {
    const job = await inkless.print(readBlocks());
    say(`Printed on ${job.printer}.`);
  } catch (error) {
    say(error.message);
  }
  $("print").disabled = false;
});

$("code").addEventListener("input", () => {
  clearTimeout(previewTimer);
  previewTimer = setTimeout(updatePreview, 300);
});

for (const name of Object.keys(EXAMPLES)) $("example").add(new Option(name));
$("example").addEventListener("change", () => {
  $("code").value = format(EXAMPLES[$("example").value]);
  updatePreview();
});

$("snippet").textContent = `<script src="inkless.js"><\/script>
<script>
  async function printReceipt() {
    const inkless = new Inkless();
    try {
      await inkless.connect();
      await inkless.print([
        { type: "text", text: "Hello", size: 40, align: "center" },
        { type: "items", rows: [["Coffee", "2.50"]] },
      ]);
    } catch (error) {
      alert(error.message);
    }
  }
<\/script>`;
$("curl").textContent = `curl ${location.origin}/v1/print \\
  -H "Content-Type: application/json" \\
  -d '{"blocks": [{"type": "text", "text": "Hello"}], "wait": true}'`;

$("code").value = format(EXAMPLES.Receipt);
updatePreview();
updateStatus();
