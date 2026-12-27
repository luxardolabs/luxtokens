"""d1001.yaml and common/base-d1001.yaml wire the reTerminal D1001 as the Seeed BSP does, as
luxwx's D1001 is wired: the panel reset left to ESPHome's display model, VSYS power-good read and
reported with the power flags in telemetry, CHARGE_EN undeclared, and the speaker (ES8311 on
i2c_misc, I2S into the NS4150B amp on XL9535 pin 13) playing a chime on power-on only and one beep
on entering low battery. Run with `make unit`, from firmware/d1001 (or pass another directory
holding the two files)."""

import os
import re
import sys

_DIR = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


def read(name):
    return open(os.path.join(_DIR, name), encoding="utf-8").read()


def block(text, key):
    """The lines of a top-level YAML key's block, comments dropped."""
    out, inside = [], False
    for line in text.splitlines():
        if re.match(r"^\S", line):
            inside = line.startswith(key + ":")
            continue
        if inside:
            out.append(line.split("#", 1)[0].rstrip())
    return "\n".join(out)


def item(text, item_id):
    """The list item (`- ...`) holding `id: item_id`, comments dropped, or ''."""
    items, cur = [], []
    for line in text.splitlines():
        if re.match(r"^  - ", line):
            items.append("\n".join(cur))
            cur = []
        cur.append(line)
    items.append("\n".join(cur))
    for it in items:
        if re.search(r"^\s*-?\s*id:\s*" + re.escape(item_id) + r"\s*$", it, re.M):
            return it
    return ""


def on_expander_pin(text, number):
    """Whether `text` puts a pin on the XL9535's `number`, in either YAML form and order."""
    a, b = r"xl9535:\s*xl9535_hub\b", rf"number:\s*{number}\b"
    between = r"[\s,]*(?:\w+:[^\n,}]*[\s,]+)*?"
    return bool(re.search(a + between + b, text) or re.search(b + between + a, text))


device = read("d1001.yaml")
base = read("common/base-d1001.yaml")
failures = []


def expect(ok, what):
    if not ok:
        failures.append(what)


# The panel reset: ESPHome's SEEED-RETERMINAL-D1001 model pulses LCD_RST (XL9535 pin 2) at init.
display = block(device, "display")
expect(re.search(r"model:\s*SEEED-RETERMINAL-D1001\s*$", display, re.M),
       "display: the SEEED-RETERMINAL-D1001 model, which resets the panel (LCD_RST, XL9535 pin 2)")
outputs = block(device, "output")
expect(not on_expander_pin(outputs, 2),
       "no output on XL9535 pin 2: the display model drives LCD_RST")

# VSYS_PG on GPIO4 (low on USB, high on battery), sent with on_ac and is_charging; CHARGE_EN undeclared.
pg = item(block(base, "binary_sensor"), "vsys_pg")
expect(re.search(r"number:\s*GPIO4\s*$", pg, re.M), "a vsys_pg binary_sensor on GPIO4 (VSYS_PG)")
expect(re.search(r"pullup:\s*true\s*$", pg, re.M),
       "GPIO4 pulled up, as the BSP configures it (bsp_battery_manage_start: pull_up_en = 1)")
# The charge state: the BSP pulls GPIO15 up and reads it active-low (low: charging, high: done).
chg = item(block(base, "binary_sensor"), "charge_state")
expect(re.search(r"number:\s*GPIO15\s*$", chg, re.M), "a charge_state binary_sensor on GPIO15")
expect(re.search(r"pullup:\s*true\s*$", chg, re.M), "GPIO15 pulled up, as the BSP configures it")
expect(re.search(r"inverted:\s*true\s*$", chg, re.M),
       "GPIO15 read active-low, as bsp_battery_charge_status_read does (low: charging)")
for flag, sensor in (("on_ac", "usb_present"), ("is_charging", "charge_state"), ("vsys_pg", "vsys_pg")):
    expect(f'"\\"{flag}\\":") + (id({sensor}).state' in base, f"telemetry sends {flag} from {sensor}")
expect(not re.search(r"^\s*-?\s*id:\s*charge_en\b", device + base, re.M),
       "CHARGE_EN stays undeclared: nothing drives it, and a wrong boot level stops charging")

# The speaker: the amp on XL9535 pin 13, the codec, I2S, and the player turning the amp off.
amp = item(outputs, "power_amp_en")
expect(re.search(r"xl9535:\s*xl9535_hub,\s*number:\s*13\s*\}", amp), "power_amp_en on XL9535 pin 13 (NS4150B enable)")
expect(re.search(r"platform:\s*es8311", block(device, "audio_dac")) and "i2c_id: i2c_misc" in block(device, "audio_dac"),
       "the ES8311 codec on i2c_misc")
i2s = block(device, "i2s_audio")
for pin, gpio in (("mclk", 33), ("bclk", 32), ("lrclk", 31)):
    expect(re.search(rf"i2s_{pin}_pin:\s*GPIO{gpio}\s*$", i2s, re.M), f"I2S {pin.upper()} on GPIO{gpio}")
speaker = block(device, "speaker")
expect(re.search(r"i2s_dout_pin:\s*GPIO30\s*$", speaker, re.M) and "audio_dac: speaker_dac" in speaker,
       "the speaker's DOUT on GPIO30, through the ES8311")
rtttl = block(device, "rtttl")
expect("speaker: speaker_out" in rtttl and re.search(r"on_finished_playback:\s*\n\s*- output.turn_off: power_amp_en", rtttl),
       "the RTTTL player on the speaker turns the amp off when it finishes")
chime = item(block(device, "script"), "play_chime")
expect(chime.index("output.turn_on: power_amp_en") < chime.index("rtttl.play") if "rtttl.play" in chime and "output.turn_on: power_amp_en" in chime else False,
       "play_chime turns the amp on, then plays")

# The chimes: power-on only, and one beep on entering low battery.
on_boot = block(device, "esphome")
expect("esp_reset_reason() == ESP_RST_POWERON" in on_boot and "id: play_chime" in on_boot,
       "a chime at boot only after a power-on (never after an OTA, a crash or a restart)")
low = item(block(base, "script"), "state_low_battery")
expect('id(wake_reason) != "low_battery"' in low and "id: play_chime" in low
       and low.index("id: play_chime") < low.index('id(wake_reason) = "low_battery"'),
       "one beep on entering low battery, not on each retry")

# The server choice reads whether the image came over the air, so that is known before it runs.
boots = {text: int(at) for at, text in re.findall(r"- priority: (-?\d+)\n(.*?)(?=\n    - priority:|\Z)", block(base, "esphome"), re.S)}
found = [at for text, at in boots.items() if "id(image_by_ota) = true" in text]
starts = [at for text, at in boots.items() if "script.execute: state_machine" in text]
expect(len(found) == 1 and len(starts) == 1 and found[0] > starts[0], f"image_by_ota set before state_machine, got {found}, {starts}")

# The helpers themselves, on the shapes they must read.
if item("  - id: a\n    x: 1\n  - id: b\n    x: 2\n", "b").strip() != "- id: b\n    x: 2":
    failures.append("item() misreads a list")

for form in ("pin: { xl9535: xl9535_hub, number: 2 }", "pin:\n      xl9535: xl9535_hub\n      number: 2\n",
             "pin:\n      number: 2\n      xl9535: xl9535_hub\n", "pin: { xl9535: xl9535_hub, inverted: true, number: 2 }"):
    if not on_expander_pin(form, 2) or on_expander_pin(form.replace("2", "12"), 2):
        failures.append(f"on_expander_pin() misreads {form!r}")

for f in failures:
    print(f"FAIL {f}")
if failures:
    sys.exit(1)
print("hardware_wiring: all passed")
