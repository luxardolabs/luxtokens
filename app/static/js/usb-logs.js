// A display's live log over USB, on the install page's Troubleshoot card ([data-usb-logs]), as
// ESPHome Web shows one (esphome/dashboard src/logs-webserial, src/logs-target): the port is
// opened at 115200 baud and read as it is, with no Improv handshake, so connecting does not
// restart the display. Lines are drawn in the page's own styles (the site's style policy allows
// no inline style element, which ESP Web Tools' console needs). Reset Device is ESPHome Web's RTS
// pulse; Download saves the lines shown; Stop closes the port.

// A line without the ANSI color and cursor codes ESPHome's logger writes around it: each is ESC,
// "[", digits and semicolons, then one letter.
const ESC = 27;
const stripAnsi = (text) => {
  let out = "";
  for (let i = 0; i < text.length; i += 1) {
    if (text.charCodeAt(i) === ESC && text[i + 1] === "[") {
      i += 2;
      while (i < text.length && /[0-9;]/.test(text[i])) i += 1;
      continue; // the closing letter is skipped by the loop's step
    }
    out += text[i];
  }
  return out;
};
// A line's level, from ESPHome's "[E]" / "[W]" / "[D]" tag, as a class.
const LEVEL = /^\[[0-9:]+\]\[([EWIDCV])\]|^\[([EWIDCV])\]/;
// The most lines kept on screen; older ones scroll away.
const KEEP = 5000;

for (const panel of document.querySelectorAll("[data-usb-logs]")) {
  const start = panel.querySelector("[data-usb-logs-start]");
  const controls = panel.querySelector("[data-usb-logs-controls]");
  const screen = panel.querySelector("[data-usb-logs-screen]");
  const reset = panel.querySelector("[data-usb-logs-reset]");
  const download = panel.querySelector("[data-usb-logs-download]");
  const stop = panel.querySelector("[data-usb-logs-stop]");
  const unsupported = panel.querySelector("[data-usb-logs-unsupported]");
  let port = null;
  let abort = null;
  let reading = null;
  const lines = [];

  if (!("serial" in navigator)) {
    start.hidden = true;
    unsupported.hidden = false;
    continue;
  }

  const show = (text) => {
    const clean = stripAnsi(text).replace(/\r$/, "");
    const stamp = new Date().toLocaleTimeString([], { hour12: false });
    const line = `[${stamp}]${clean}`;
    lines.push(line);
    const row = document.createElement("div");
    const level = LEVEL.exec(clean);
    row.className = `usb-log-line${level ? ` usb-log-${(level[1] || level[2]).toLowerCase()}` : ""}`;
    row.textContent = line;
    const atBottom = screen.scrollTop + screen.clientHeight >= screen.scrollHeight - 8;
    screen.append(row);
    while (screen.childElementCount > KEEP) screen.firstElementChild.remove();
    if (atBottom) screen.scrollTop = screen.scrollHeight;
  };

  const read = async (signal) => {
    let pending = "";
    try {
      await port.readable.pipeThrough(new TextDecoderStream(), { signal }).pipeTo(
        new WritableStream({
          write(chunk) {
            pending += chunk;
            const parts = pending.split("\n");
            pending = parts.pop();
            for (const part of parts) show(part);
          },
        }),
      );
    } catch (error) {
      if (!signal.aborted) show(`Disconnected: ${error.message}`);
    }
  };

  const setConnected = (connected) => {
    start.hidden = connected;
    controls.hidden = !connected;
    screen.hidden = !connected && lines.length === 0;
  };

  start.addEventListener("click", async () => {
    try {
      if (navigator.serial) port = await navigator.serial.requestPort();
      if (!port) return;
      await port.open({ baudRate: 115200, bufferSize: 8192 });
    } catch (error) {
      if (error.name !== "NotFoundError") show(`Could not reach the display: ${error.message}`);
      port = null;
      setConnected(false);
      return;
    }
    lines.length = 0;
    screen.replaceChildren();
    setConnected(true);
    abort = new AbortController();
    reading = read(abort.signal);
  });

  reset.addEventListener("click", async () => {
    // ESPHome Web's reset: RTS pulsed with DTR low, then a second for the display to boot.
    await port.setSignals({ dataTerminalReady: false, requestToSend: true });
    await port.setSignals({ dataTerminalReady: false, requestToSend: false });
    await new Promise((resolve) => setTimeout(resolve, 1000));
  });

  download.addEventListener("click", () => {
    const blob = new Blob([lines.join("\n")], { type: "text/plain" });
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = "display-logs.txt";
    link.click();
    URL.revokeObjectURL(link.href);
  });

  stop.addEventListener("click", async () => {
    abort.abort();
    await reading;
    await port.close();
    port = null;
    setConnected(false);
  });
}
