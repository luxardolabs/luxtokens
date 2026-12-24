"""ESP32 firmware binary inspection helpers (luxwx's app/core/esp_firmware.py).

Pure byte-level validation — no DB, no async, no FastAPI types. The firmware
the server offers (FirmwareCoreService) is checked with these before a display
is sent to it, so a broken file in the firmware folder is never offered.

Two distinct binary shapes are recognised:

  APP IMAGE — what `firmware.bin` and `firmware.ota.bin` are. Single
              ESP-IDF app image with the magic byte 0xE9 at offset 0.
              This is what the device flashes during OTA.

  FLASH IMAGE — what `firmware.factory.bin` is. A complete flash dump
                containing bootloader + partition table + otadata + app
                at their respective offsets. Byte 0 may be 0xE9 (when
                the bootloader sits at offset 0x0, e.g. E1001/E1002) OR
                may be 0xff padding (when the bootloader is offset, e.g.
                D1001's 32 MB layout puts the bootloader at 0x2000).
                The 0xE9 app-image magic still appears, just at a
                4-KB-aligned offset within the file.

A check of byte 0 alone accepts E10xx factory images (bootloader at 0x0)
and refuses D1001's, so the flash image is checked at each bootloader offset.
"""

from __future__ import annotations

# ESP-IDF app image magic byte — first byte of every signed/unsigned
# ESP32 application image. Documented in
# https://docs.espressif.com/projects/esp-idf/en/latest/esp32/api-reference/system/app_image_format.html
APP_IMAGE_MAGIC: int = 0xE9


def is_valid_app_image(data: bytes) -> bool:
    """True if `data` looks like an ESP-IDF app image.

    Conservative — only checks that byte 0 is the documented magic. The
    full image header has additional fields (segment count, entry point,
    chip ID, etc.) but validating those would couple this helper to the
    target chip family, which is the next caller's concern, not ours.
    """
    return bool(data) and data[0] == APP_IMAGE_MAGIC


def is_valid_flash_image(data: bytes) -> bool:
    """True if `data` contains an ESP-IDF app image at a recognized
    bootloader offset.

    Factory binaries are flash images, not app images, so byte 0 may be
    padding when the bootloader sits at a non-zero offset. We accept any
    of the offsets ESP-IDF actually uses in practice:

      0x0      — ESP32-S3 default (E1001 / E1002 stock layout)
      0x1000   — older ESP32 default
      0x2000   — ESP32-P4 default + LuxWX D1001 custom 32 MB layout

    Anything not matching one of these is treated as invalid. Empty
    files always fail.
    """
    if not data:
        return False
    # offset 0x0000 — most ESP-IDF app images (raw app binary)
    if data[0] == APP_IMAGE_MAGIC:
        return True
    # offset 0x1000 — ESP32 default bootloader layout
    if len(data) > 0x1000 and data[0x1000] == APP_IMAGE_MAGIC:
        return True
    # offset 0x2000 — ESP32-P4 default + LuxWX D1001 32MB layout
    return len(data) > 0x2000 and data[0x2000] == APP_IMAGE_MAGIC
