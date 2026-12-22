/*
 * Inkless for websites: print on the visitor's receipt printer.
 * Copy this file into your site. MIT license.
 *
 *   const inkless = new Inkless();
 *   await inkless.connect();                 // asks the user the first time
 *   await inkless.print([
 *     { type: "text", text: "MY SHOP", size: 44, bold: true, align: "center" },
 *     { type: "items", rows: [["Coffee", "2.50"], ["Cake", "3.00"]] },
 *     { type: "qr", data: "https://example.com" },
 *   ]);
 */
class InklessError extends Error {
  constructor(code, message) {
    super(message);
    this.name = "InklessError";
    // unreachable, not_allowed, busy, bad_request, printer, too_large, ...
    this.code = code;
  }
}

class Inkless {
  constructor({ port = 4655 } = {}) {
    this.base = `http://127.0.0.1:${port}/v1`;
  }

  /** Ask to use the printer. The user sees a question the first time only. */
  connect() {
    return this.#json("/connect", {});
  }

  /** The default printer: { printer, ready, status, paper, version }. */
  status() {
    return this.#json("/status");
  }

  /** The user's printers: [{ name, connection, default }]. */
  async printers() {
    return (await this.#json("/printers")).printers;
  }

  /**
   * Print blocks and wait until the printer has them.
   * Options: printer, paper ("58mm" or "80mm"), copies, cut, feed_mm.
   */
  async print(blocks, options = {}) {
    let job = await this.#json("/print", { blocks, ...options });
    while (job.state === "queued" || job.state === "printing") {
      await new Promise((resolve) => setTimeout(resolve, 300));
      job = await this.#json(`/jobs/${job.id}`);
    }
    if (job.state === "failed") throw new InklessError("printer", job.error);
    return job;
  }

  /** What print() would put on paper, as a PNG Blob. */
  async preview(blocks, options = {}) {
    return (await this.#request("/preview", { blocks, ...options })).blob();
  }

  /** Turn an <input type="file"> file, a Blob or a canvas into an image block. */
  static async image(source, options = {}) {
    const blob = source instanceof Blob
      ? source
      : await new Promise((resolve) => source.toBlob(resolve, "image/png"));
    const data = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = () => reject(reader.error);
      reader.readAsDataURL(blob);
    });
    return { type: "image", data, ...options };
  }

  async #json(path, body) {
    return (await this.#request(path, body)).json();
  }

  async #request(path, body) {
    let response;
    try {
      response = await fetch(this.base + path, body === undefined ? {} : {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
    } catch {
      // Browsers don't say why: Inkless isn't running, the browser blocked it,
      // or connect() wasn't called yet.
      throw new InklessError("unreachable",
        "Can't reach Inkless. Check that web printing is on in Inkless, and that your browser " +
        "lets this site connect to apps on this device.");
    }
    if (response.ok) return response;
    const { error } = await response.json().catch(() => ({ error: {} }));
    throw new InklessError(error?.code ?? "internal", error?.message ?? `HTTP ${response.status}`);
  }
}

if (typeof module !== "undefined") module.exports = { Inkless, InklessError };
else Object.assign(globalThis, { Inkless, InklessError });
