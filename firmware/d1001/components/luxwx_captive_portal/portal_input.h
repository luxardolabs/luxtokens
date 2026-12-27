// What the captive portal accepts from the person setting the display up, and how it quotes what
// anyone nearby can broadcast. No ESPHome in here, so firmware/d1001/tests/ can check it.
// A named guard, not #pragma once: ESPHome copies this file into the build's src/ for the
// firmware's includes while the portal includes its own copy, and #pragma once cannot tell two
// copies of one file apart.
#ifndef LUXTOKENS_PORTAL_INPUT_H
#define LUXTOKENS_PORTAL_INPUT_H

#include <cstdint>
#include <cstdio>
#include <string>
#include <vector>

namespace luxtokens_portal {

// The longest server URL kept (flash's server_url).
static const size_t SERVER_URL_MAX = 128;

// An address's scheme and host in lower case, where case means nothing; its path as it is.
inline void lower_host(std::string &url) {
  for (size_t i = 0; i < url.size() && (i < 8 || url[i] != '/'); i++) {
    if (url[i] >= 'A' && url[i] <= 'Z') url[i] = (char)(url[i] - 'A' + 'a');
  }
}

// The server the display talks to: https only (it sends its key on every request), at most
// SERVER_URL_MAX characters, printable ASCII with nothing a JSON string or a header would need
// escaped, a host right after the scheme, no "user@" before it (it would show one host and name
// another), and no query or fragment (every request appends its path, so an address pasted from a
// browser's bar would send them all nowhere). Kept in the form the server's links have, since do_ota
// takes a firmware only from an address that starts with this one: the scheme and host in lower case
// (a proxy may pass the host on so, and case means nothing there; a path is left as typed), and
// ":443" after the host dropped, being https's own port. Trailing slashes are dropped too. False
// when it is not one.
inline bool valid_server_url(std::string &url) {
  while (!url.empty() && url.back() == '/') url.pop_back();
  if (url.size() > SERVER_URL_MAX) return false;
  const size_t host_at = 8;
  lower_host(url);
  if (url.rfind("https://", 0) != 0 || url.size() <= host_at) return false;
  char first = url[host_at];
  if (first == '/' || first == ':' || first == '?' || first == '#' || first == '.') return false;
  for (char c : url) {
    if (c <= ' ' || c > '~' || c == '"' || c == '\\' || c == '<' || c == '>' || c == '@' || c == '?' ||
        c == '#') {
      return false;
    }
  }
  size_t host_end = url.find('/', host_at);
  if (host_end == std::string::npos) host_end = url.size();
  if (host_end > host_at + 4 && url.compare(host_end - 4, 4, ":443") == 0) url.erase(host_end - 4, 4);
  return true;
}

// A server change from the portal is taken only while the display is not claimed: a claimed
// display moves to another server after a factory reset (its button held 8 s), a step someone
// who only reads the setup PIN off its screen cannot take.
inline bool may_change_server(bool claimed) { return !claimed; }

// The portal's answer to a server entered on its form (`entered` and `stored` already normalised
// by valid_server_url, `entered` valid or empty): none needed, a server needed (the display holds
// none, as the published build before the install page), or a change refused on a claimed display.
// A display that holds no server takes a first one even when claimed: that sets, it moves nothing.
enum class PortalServer { Ok, Needed, ClaimedChange };

inline PortalServer portal_server(const std::string &entered, const std::string &stored, bool claimed) {
  if (entered.empty()) return stored.empty() ? PortalServer::Needed : PortalServer::Ok;
  if (stored.empty() || entered == stored || may_change_server(claimed)) return PortalServer::Ok;
  return PortalServer::ClaimedChange;
}

// The WiFi network the display holds a password for, or empty when it holds none and must show
// SETUP. Only ESPHome's own saved settings (`esphome_has_sta`, its preferences in the P4's flash)
// say a password is there: the C6 radio keeps the last network's name in its own flash, which a
// USB flash of the P4 never erases, so its name alone would show WIFI_AUTH_FAIL for a password the
// display no longer has. The name is luxwx_nvs's when the portal wrote it, else the radio's.
inline std::string saved_network(bool esphome_has_sta, bool provisioned, const std::string &nvs_ssid,
                                 const std::string &radio_ssid) {
  if (!esphome_has_sta) return "";
  if (provisioned && !nvs_ssid.empty()) return nvs_ssid;
  return radio_ssid;
}

// The install page's config block (the lxcfg partition, 0xC20000, 4 KB): written by
// the server's browser installer next to the firmware, so a display knows its server with nothing
// typed. Bytes 0-7 "LXCFG1\0\0"; 8-9 the URL's length, little-endian, 1 to LXCFG_URL_MAX; then the
// URL; then the zlib CRC-32 of the URL, little-endian; the rest 0xFF.
static const size_t LXCFG_URL_MAX = 200;

inline uint32_t crc32_ieee(const uint8_t *data, size_t n) {
  uint32_t crc = 0xFFFFFFFFu;
  for (size_t i = 0; i < n; i++) {
    crc ^= data[i];
    for (int k = 0; k < 8; k++) crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
  }
  return ~crc;
}

// The server the block names, or empty when the block is missing, damaged or names no server
// valid_server_url accepts (an https URL; a trailing slash dropped).
inline std::string lxcfg_server(const uint8_t *block, size_t n) {
  static const uint8_t MAGIC[8] = {'L', 'X', 'C', 'F', 'G', '1', 0, 0};
  if (block == nullptr || n < 10) return "";
  for (int i = 0; i < 8; i++) {
    if (block[i] != MAGIC[i]) return "";
  }
  size_t len = (size_t)block[8] | ((size_t)block[9] << 8);
  if (len < 1 || len > LXCFG_URL_MAX || 10 + len + 4 > n) return "";
  const uint8_t *url = block + 10, *c = url + len;
  uint32_t crc = (uint32_t)c[0] | ((uint32_t)c[1] << 8) | ((uint32_t)c[2] << 16) | ((uint32_t)c[3] << 24);
  if (crc != crc32_ieee(url, len)) return "";
  std::string server((const char *)url, len);
  for (char ch : server) {
    if (ch == '\0') return "";
  }
  return valid_server_url(server) ? server : "";
}

// What boot does with the install page's block: a display that holds no server takes the block's
// (as if chosen in the portal) and forgets any id, key and claim it holds, as the portal does on a
// change of server, so a key from another luxtokens (a display that ran luxwx's firmware, which
// keeps the same keys and no server_url) is never sent to the new server. A display that holds a
// server keeps it, block or not.
struct InstallStep {
  bool take;             // write server_url = the block's, server_set = 1
  bool forget_identity;  // erase device_id, api_key, claim_code; claimed = 0
};

inline InstallStep install_step(const std::string &stored_server, const std::string &installed) {
  bool take = stored_server.empty() && !installed.empty();
  return {take, take};
}

// Whether a display not yet on WiFi 30 s after boot waits 60 s more for it: only while ESPHome's
// own saved settings hold a password (as saved_network) and the radio names a network. The C6's
// remembered name alone, all a USB-flashed display has left, sends it to SETUP at once.
inline bool extend_wifi_wait(bool connected, bool esphome_has_sta, const std::string &radio_ssid) {
  return !connected && esphome_has_sta && !radio_ssid.empty();
}

// What GET /config's status means for the display (docs/API.md): "active" shows usage,
// "unclaimed" goes back to claiming with its key kept, "disabled" shows the server's message with
// its key kept. A missing or unknown status (a broken answer) changes nothing: one bad answer
// never costs the display its claim.
enum class ConfigStatus { Active, Unclaimed, Disabled, Unknown };

inline ConfigStatus config_status(const std::string &status) {
  if (status == "active") return ConfigStatus::Active;
  if (status == "unclaimed") return ConfigStatus::Unclaimed;
  if (status == "disabled") return ConfigStatus::Disabled;
  return ConfigStatus::Unknown;
}

// What the display uses at boot. `stored` is flash's server_url, `stored_builtin` the built-in
// server it was written from, `set_in_portal` whether a person chose it in the portal, `builtin`
// this image's built-in server, `arrived_by_ota` whether this image came over the air (its first
// boot after an OTA, whether or not the bootloader can roll it back, or the boot back on it after a
// later one was rolled back). A server never set in the portal follows an image flashed over USB: a prod
// build on a display first used with dev moves to prod, forgetting the id and key it held for dev.
// An image that came by OTA never moves the display: its server sent it, whatever it was built for.
// That first boot records the image's built-in as the one the display's server goes with, so a
// release image (built for prod) sent by a dev server keeps the display on dev at later boots too.
// The built-in server is taken in valid_server_url's form, the one `stored` is in; server_builtin
// records it as built.
struct BootServer {
  std::string server;
  bool write;           // write server_url and server_builtin
  bool forget_identity;  // erase device_id, api_key, claim_code; claimed = 0
};

inline BootServer boot_server(const std::string &stored, const std::string &stored_builtin,
                              bool set_in_portal, const std::string &builtin, bool arrived_by_ota) {
  std::string home = builtin;
  if (!valid_server_url(home)) home = builtin;
  // No server held: the built-in is taken, and any id, key and claim the display holds (from
  // luxwx's firmware, which keeps the same keys and no server_url) are forgotten, so that key is
  // never sent to this server. Not on the boot after an OTA: that image's server sent it.
  if (stored.empty()) return {home, true, !home.empty() && !arrived_by_ota};
  if (arrived_by_ota) return {stored, stored_builtin != builtin, false};
  // An image with no server built in (the published build) never moves a display that holds one,
  // however it arrived: installed over USB onto a configured display, it keeps that server and claim.
  if (builtin.empty()) return {stored, stored_builtin != builtin, false};
  if (set_in_portal || stored_builtin == builtin) return {stored, false, false};
  return {home, true, stored != home};
}

// The network name in a fixed field of ESP-IDF's settings (wifi_config_t's ssid[32]): a name that
// fills the field has no terminator, and the password is the field after it, so the name is read
// to the field's end at most.
inline std::string field_text(const uint8_t *field, size_t size) {
  size_t n = 0;
  while (n < size && field[n] != 0) n++;
  return std::string((const char *)field, n);
}

// A network's name and password into ESP-IDF's fields (32 and 64 bytes, zeroed by the caller),
// whole, or false when one is longer than its field: what is tried is what is saved.
inline bool wifi_fields(const std::string &ssid, const std::string &psk, uint8_t *ssid_field, size_t ssid_size,
                        uint8_t *psk_field, size_t psk_size) {
  if (ssid.empty() || ssid.size() > ssid_size || psk.size() > psk_size) return false;
  for (size_t i = 0; i < ssid.size(); i++) ssid_field[i] = (uint8_t)ssid[i];
  for (size_t i = 0; i < psk.size(); i++) psk_field[i] = (uint8_t)psk[i];
  return true;
}

// A network's name as one row of the on-screen list: the list makes a row of each line, so a
// control character anyone nearby can put in a name shows as "?". The name joined stays exact.
inline std::string list_row_name(const std::string &ssid) {
  std::string out = ssid;
  for (char &c : out) {
    if ((unsigned char)c < 0x20 || c == 0x7f) c = '?';
  }
  return out;
}

// A string as the inside of a JSON string literal: a network name is anyone's to choose.
inline std::string json_escape(const std::string &in) {
  std::string out;
  for (unsigned char c : in) {
    if (c == '"' || c == '\\') {
      out += '\\';
      out += (char)c;
    } else if (c < 0x20) {
      char buf[8];
      snprintf(buf, sizeof(buf), "\\u%04x", c);
      out += buf;
    } else {
      out += (char)c;
    }
  }
  return out;
}

// The flash key of one server's slot field: `prefix` and the server URL's FNV-1a hash in 8 hex
// digits ("ky_1a2b3c4d"), within NVS's 15 characters.
inline std::string slot_key(const char *prefix, const std::string &server) {
  uint32_t h = 2166136261u;
  for (unsigned char c : server) h = (h ^ c) * 16777619u;
  char buf[16];
  snprintf(buf, sizeof(buf), "%s_%08x", prefix, (unsigned)h);
  return buf;
}

// Each server issues the display its own key, and the display keeps each one: `live` is the
// identity it uses now (NVS's device_id, api_key, claim_code, claimed), `kept` a slot per server
// in the lxkeys partition, which the install page's USB flash does not reach (the factory image
// ends at the app, lxkeys sits past lxcfg). Moved prod -> dev -> prod, by a USB flash or a
// firmware built for another server, the display is back on prod with prod's key and claim, and
// shows usage with no new claim. A slot holds its server's URL and is given back only to that URL,
// so a key goes to no server but the one that issued it. A key the server revokes (401) is
// forgotten from both, so it never comes back. `Flash` reads and writes one store: str / put_str
// and u8 / put_u8 by key, "" and 0 when absent, and `kept`'s servers() lists the servers its slots
// name; a display updated over the air keeps its old
// partition table, has no lxkeys, and every kept write is lost, as before.

// Write `v` under `k` unless it is already there: the config poll calls remember every cycle.
template <typename Flash> void put_if_changed(Flash &f, const std::string &k, const std::string &v) {
  if (f.str(k.c_str()) != v) f.put_str(k.c_str(), v);
}
template <typename Flash> void put_if_changed(Flash &f, const std::string &k, uint8_t v) {
  if (f.u8(k.c_str()) != v) f.put_u8(k.c_str(), v);
}

// Keep `live`'s identity as `server`'s: after a registration, a claim, and each config answer.
template <typename Live, typename Kept> void remember(Live &live, Kept &kept, const std::string &server) {
  std::string id = live.str("device_id"), key = live.str("api_key");
  if (server.empty() || id.empty() || key.empty()) return;
  put_if_changed(kept, slot_key("id", server), id);
  put_if_changed(kept, slot_key("ky", server), key);
  put_if_changed(kept, slot_key("cl", server), (uint8_t)(live.u8("claimed") == 1 ? 1 : 0));
  put_if_changed(kept, slot_key("sv", server), server);
}

// The addresses `server`'s slots are kept under, its own first: a slot may name it as it was typed,
// with capitals in the host or https's own port, which valid_server_url takes out.
template <typename Kept> std::vector<std::string> kept_as(Kept &kept, const std::string &server) {
  std::vector<std::string> names;
  if (kept.str(slot_key("sv", server).c_str()) == server) names.push_back(server);
  for (const std::string &s : kept.servers()) {
    std::string form = s;
    if (s == server || !valid_server_url(form) || form != server) continue;
    if (kept.str(slot_key("sv", s).c_str()) == s) names.push_back(s);
  }
  return names;
}

// Forget `server`'s kept identity: its key was revoked, or the display is going to register again.
template <typename Kept> void forget(Kept &kept, const std::string &server) {
  if (server.empty()) return;
  for (const std::string &s : kept_as(kept, server)) {
    kept.put_str(slot_key("sv", s).c_str(), "");
    kept.put_str(slot_key("id", s).c_str(), "");
    kept.put_str(slot_key("ky", s).c_str(), "");
    kept.put_u8(slot_key("cl", s).c_str(), 0);
  }
}

// At boot, on `server`: a display with no id or key takes back the one kept for `server`, if any,
// with no claim code left to show. True when it did. The key is written last: until it is there the
// next boot takes the whole identity back again, so a power cut costs no claim.
template <typename Live, typename Kept> bool recall(Live &live, Kept &kept, const std::string &server) {
  if (server.empty() || (!live.str("device_id").empty() && !live.str("api_key").empty())) return false;
  for (const std::string &slot : kept_as(kept, server)) {
    std::string id = kept.str(slot_key("id", slot).c_str()), key = kept.str(slot_key("ky", slot).c_str());
    if (id.empty() || key.empty()) continue;
    live.put_str("claim_code", "");
    live.put_u8("claimed", kept.u8(slot_key("cl", slot).c_str()) == 1 ? 1 : 0);
    live.put_str("device_id", id);
    live.put_str("api_key", key);
    if (live.str("api_key") != key) live.put_str("api_key", key);  // a write that failed, once more
    return true;
  }
  return false;
}

// A display that moves from `from` to `to` with its flash intact (a firmware built for another
// server, installed over the air or by esphome upload): `from`'s identity is kept and the live one
// cleared. The caller then writes `to` as the address, and only after it recalls `to`'s identity: the
// power can go after any write, and flash must never hold one server's address with another's key.
// False when the old key is still in flash (a write that failed): the display then stays on `from`,
// whose key it is. With no `from` (a display from luxwx's firmware, whose
// keys belong to no server it knows), the live identity is dropped, never kept.
template <typename Live, typename Kept>
bool switch_server(Live &live, Kept &kept, const std::string &from, const std::string &to) {
  if (from == to) return true;
  if (!from.empty()) remember(live, kept, from);
  live.put_str("device_id", "");
  live.put_str("api_key", "");
  live.put_str("claim_code", "");
  live.put_u8("claimed", 0);
  return live.str("api_key").empty();
}

}  // namespace luxtokens_portal

#endif  // LUXTOKENS_PORTAL_INPUT_H
