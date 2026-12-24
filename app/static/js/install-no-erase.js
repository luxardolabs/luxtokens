// The install page's installers write this server's firmware onto a display already running it
// without erasing the whole chip. ESP Web Tools erases the chip on any install whose firmware it
// does not take for the one installed (install-dialog: `_isSameFirmware ? _startInstall(false) :
// … _startInstall(true)`), and by default it compares Improv's firmware name, "ESPHome", with the
// manifest's name, which never match. The chip erase would wipe the display's lxkeys partition,
// where it keeps each server's key (firmware/d1001/components/luxwx_captive_portal/portal_input.h,
// recall), so a display moved back to a server it was claimed on would be claimed again. The
// factory image still rewrites the bootloader, the partition table, a blank nvs, otadata and the
// app, and the manifest's second part rewrites lxcfg.
//
// Same firmware means ESPHome reporting this firmware's device name: the pattern the server puts
// on each installer (data-own-firmware, install_core_service.OWN_FIRMWARE_NAMES). Any other
// display (a blank one, Seeed's or luxwx's firmware, another ESPHome build, whose partition table
// may differ) is erased whole.
const isOwnFirmware =(pattern, info) =>
  Boolean(pattern) &&
  info !== null &&
  info !== undefined &&
  info.firmware === "ESPHome" &&
  typeof info.name === "string" &&
  new RegExp(pattern).test(info.name);

for (const button of document.querySelectorAll("esp-web-install-button")) {
  const pattern = button.dataset.ownFirmware;
  button.overrides = {
    ...button.overrides,
    checkSameFirmware: (_manifest, info) => isOwnFirmware(pattern, info),
  };
}
