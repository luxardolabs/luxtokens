#include "luxwx_nvs.h"

#include <cstring>
#include "esp_log.h"
#include "nvs.h"
#include "nvs_flash.h"

static const char *TAG = "luxwx_nvs";
static const char *NVS_NAMESPACE = "luxwx";
static bool nvs_initialized = false;

namespace luxwx_nvs {

bool init() {
  if (nvs_initialized) return true;

  esp_err_t err = nvs_flash_init();
  if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
    ESP_LOGW(TAG, "NVS partition truncated, erasing...");
    ESP_ERROR_CHECK(nvs_flash_erase());
    err = nvs_flash_init();
  }
  if (err != ESP_OK) {
    ESP_LOGE(TAG, "nvs_flash_init failed: %s", esp_err_to_name(err));
    return false;
  }

  nvs_initialized = true;
  ESP_LOGI(TAG, "NVS initialized (namespace: %s)", NVS_NAMESPACE);
  return true;
}

std::string read_string(const char *key) {
  if (!init()) return "";

  nvs_handle_t handle;
  esp_err_t err = nvs_open(NVS_NAMESPACE, NVS_READONLY, &handle);
  if (err != ESP_OK) {
    // Namespace doesn't exist yet — expected on first boot
    if (err != ESP_ERR_NVS_NOT_FOUND) {
      ESP_LOGW(TAG, "nvs_open failed for read_string(%s): %s", key, esp_err_to_name(err));
    }
    return "";
  }

  // Get required buffer size
  size_t required_size = 0;
  err = nvs_get_str(handle, key, nullptr, &required_size);
  if (err != ESP_OK) {
    nvs_close(handle);
    if (err != ESP_ERR_NVS_NOT_FOUND) {
      ESP_LOGW(TAG, "nvs_get_str size(%s) failed: %s", key, esp_err_to_name(err));
    }
    return "";
  }

  // Read the string
  std::string value;
  value.resize(required_size);
  err = nvs_get_str(handle, key, &value[0], &required_size);
  nvs_close(handle);

  if (err != ESP_OK) {
    ESP_LOGW(TAG, "nvs_get_str(%s) failed: %s", key, esp_err_to_name(err));
    return "";
  }

  // Remove null terminator that nvs_get_str includes
  if (!value.empty() && value.back() == '\0') {
    value.pop_back();
  }

  return value;
}

bool write_string(const char *key, const std::string &value) {
  if (!init()) return false;

  nvs_handle_t handle;
  esp_err_t err = nvs_open(NVS_NAMESPACE, NVS_READWRITE, &handle);
  if (err != ESP_OK) {
    ESP_LOGE(TAG, "nvs_open failed for write_string(%s): %s", key, esp_err_to_name(err));
    return false;
  }

  err = nvs_set_str(handle, key, value.c_str());
  if (err != ESP_OK) {
    ESP_LOGE(TAG, "nvs_set_str(%s) failed: %s", key, esp_err_to_name(err));
    nvs_close(handle);
    return false;
  }

  err = nvs_commit(handle);
  nvs_close(handle);

  if (err != ESP_OK) {
    ESP_LOGE(TAG, "nvs_commit failed after write_string(%s): %s", key, esp_err_to_name(err));
    return false;
  }

  return true;
}

uint8_t read_u8(const char *key) {
  if (!init()) return 0;

  nvs_handle_t handle;
  esp_err_t err = nvs_open(NVS_NAMESPACE, NVS_READONLY, &handle);
  if (err != ESP_OK) return 0;

  uint8_t value = 0;
  err = nvs_get_u8(handle, key, &value);
  nvs_close(handle);

  if (err != ESP_OK && err != ESP_ERR_NVS_NOT_FOUND) {
    ESP_LOGW(TAG, "nvs_get_u8(%s) failed: %s", key, esp_err_to_name(err));
  }

  return value;
}

bool write_u8(const char *key, uint8_t value) {
  if (!init()) return false;

  nvs_handle_t handle;
  esp_err_t err = nvs_open(NVS_NAMESPACE, NVS_READWRITE, &handle);
  if (err != ESP_OK) {
    ESP_LOGE(TAG, "nvs_open failed for write_u8(%s): %s", key, esp_err_to_name(err));
    return false;
  }

  err = nvs_set_u8(handle, key, value);
  if (err != ESP_OK) {
    ESP_LOGE(TAG, "nvs_set_u8(%s) failed: %s", key, esp_err_to_name(err));
    nvs_close(handle);
    return false;
  }

  err = nvs_commit(handle);
  nvs_close(handle);

  if (err != ESP_OK) {
    ESP_LOGE(TAG, "nvs_commit failed after write_u8(%s): %s", key, esp_err_to_name(err));
    return false;
  }

  return true;
}

uint32_t read_u32(const char *key) {
  if (!init()) return 0;

  nvs_handle_t handle;
  esp_err_t err = nvs_open(NVS_NAMESPACE, NVS_READONLY, &handle);
  if (err != ESP_OK) return 0;

  uint32_t value = 0;
  err = nvs_get_u32(handle, key, &value);
  nvs_close(handle);

  if (err != ESP_OK && err != ESP_ERR_NVS_NOT_FOUND) {
    ESP_LOGW(TAG, "nvs_get_u32(%s) failed: %s", key, esp_err_to_name(err));
  }

  return value;
}

bool write_u32(const char *key, uint32_t value) {
  if (!init()) return false;

  nvs_handle_t handle;
  esp_err_t err = nvs_open(NVS_NAMESPACE, NVS_READWRITE, &handle);
  if (err != ESP_OK) {
    ESP_LOGE(TAG, "nvs_open failed for write_u32(%s): %s", key, esp_err_to_name(err));
    return false;
  }

  err = nvs_set_u32(handle, key, value);
  if (err != ESP_OK) {
    ESP_LOGE(TAG, "nvs_set_u32(%s) failed: %s", key, esp_err_to_name(err));
    nvs_close(handle);
    return false;
  }

  err = nvs_commit(handle);
  nvs_close(handle);

  if (err != ESP_OK) {
    ESP_LOGE(TAG, "nvs_commit failed after write_u32(%s): %s", key, esp_err_to_name(err));
    return false;
  }

  return true;
}

bool has_key(const char *key) {
  if (!init()) return false;

  nvs_handle_t handle;
  esp_err_t err = nvs_open(NVS_NAMESPACE, NVS_READONLY, &handle);
  if (err != ESP_OK) return false;

  // Try to get the size of the value — works for any type
  // Try string first (most common), then u8, then u32
  size_t required_size = 0;
  err = nvs_get_str(handle, key, nullptr, &required_size);
  if (err == ESP_OK || err == ESP_ERR_NVS_INVALID_LENGTH) {
    nvs_close(handle);
    return true;
  }

  uint8_t u8_val;
  err = nvs_get_u8(handle, key, &u8_val);
  if (err == ESP_OK) {
    nvs_close(handle);
    return true;
  }

  uint32_t u32_val;
  err = nvs_get_u32(handle, key, &u32_val);
  nvs_close(handle);

  return err == ESP_OK;
}

bool erase_all() {
  if (!init()) return false;

  nvs_handle_t handle;
  esp_err_t err = nvs_open(NVS_NAMESPACE, NVS_READWRITE, &handle);
  if (err != ESP_OK) {
    ESP_LOGE(TAG, "nvs_open failed for erase_all: %s", esp_err_to_name(err));
    return false;
  }

  err = nvs_erase_all(handle);
  if (err != ESP_OK) {
    ESP_LOGE(TAG, "nvs_erase_all failed: %s", esp_err_to_name(err));
    nvs_close(handle);
    return false;
  }

  err = nvs_commit(handle);
  nvs_close(handle);

  if (err != ESP_OK) {
    ESP_LOGE(TAG, "nvs_commit failed after erase_all: %s", esp_err_to_name(err));
    return false;
  }

  ESP_LOGW(TAG, "All keys erased from namespace '%s'", NVS_NAMESPACE);
  return true;
}

// lxkeys: its own NVS partition, opened once. Absent (an older partition table) is not an error:
// every read is "" or 0 and every write is lost. Only key names are logged, never a value.
static const char *KEPT_PARTITION = "lxkeys";
static const char *KEPT_NAMESPACE = "keys";
static int kept_state = 0;  // 0 not tried, 1 ready, -1 absent or broken

static bool kept_init() {
  if (kept_state != 0) return kept_state == 1;
  esp_err_t err = nvs_flash_init_partition(KEPT_PARTITION);
  if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
    ESP_LOGW(TAG, "lxkeys truncated, erasing");
    if (nvs_flash_erase_partition(KEPT_PARTITION) == ESP_OK) err = nvs_flash_init_partition(KEPT_PARTITION);
  }
  if (err != ESP_OK) {
    ESP_LOGW(TAG, "lxkeys unavailable (%s): each server's key is not kept", esp_err_to_name(err));
    kept_state = -1;
    return false;
  }
  kept_state = 1;
  return true;
}

static bool kept_open(nvs_open_mode_t mode, nvs_handle_t *handle) {
  return kept_init() && nvs_open_from_partition(KEPT_PARTITION, KEPT_NAMESPACE, mode, handle) == ESP_OK;
}

std::string kept_read_string(const char *key) {
  nvs_handle_t handle;
  if (!kept_open(NVS_READONLY, &handle)) return "";
  size_t len = 0;
  std::string value;
  if (nvs_get_str(handle, key, nullptr, &len) == ESP_OK && len > 0) {
    value.resize(len);
    if (nvs_get_str(handle, key, &value[0], &len) == ESP_OK) value.resize(len - 1);
    else value.clear();
  }
  nvs_close(handle);
  return value;
}

bool kept_write_string(const char *key, const std::string &value) {
  nvs_handle_t handle;
  if (!kept_open(NVS_READWRITE, &handle)) return false;
  esp_err_t err = nvs_set_str(handle, key, value.c_str());
  if (err == ESP_OK) err = nvs_commit(handle);
  nvs_close(handle);
  if (err != ESP_OK) ESP_LOGE(TAG, "lxkeys write %s failed: %s", key, esp_err_to_name(err));
  return err == ESP_OK;
}

uint8_t kept_read_u8(const char *key) {
  nvs_handle_t handle;
  if (!kept_open(NVS_READONLY, &handle)) return 0;
  uint8_t value = 0;
  if (nvs_get_u8(handle, key, &value) != ESP_OK) value = 0;
  nvs_close(handle);
  return value;
}

bool kept_write_u8(const char *key, uint8_t value) {
  nvs_handle_t handle;
  if (!kept_open(NVS_READWRITE, &handle)) return false;
  esp_err_t err = nvs_set_u8(handle, key, value);
  if (err == ESP_OK) err = nvs_commit(handle);
  nvs_close(handle);
  if (err != ESP_OK) ESP_LOGE(TAG, "lxkeys write %s failed: %s", key, esp_err_to_name(err));
  return err == ESP_OK;
}

std::vector<std::string> kept_servers() {
  std::vector<std::string> servers;
  if (!kept_init()) return servers;
  nvs_iterator_t it = nullptr;
  esp_err_t err = nvs_entry_find(KEPT_PARTITION, KEPT_NAMESPACE, NVS_TYPE_STR, &it);
  while (err == ESP_OK) {
    nvs_entry_info_t entry;
    if (nvs_entry_info(it, &entry) == ESP_OK && strncmp(entry.key, "sv_", 3) == 0) {
      std::string server = kept_read_string(entry.key);
      if (!server.empty()) servers.push_back(server);
    }
    err = nvs_entry_next(&it);
  }
  nvs_release_iterator(it);
  return servers;
}

bool kept_erase_all() {
  nvs_handle_t handle;
  if (!kept_open(NVS_READWRITE, &handle)) return false;
  esp_err_t err = nvs_erase_all(handle);
  if (err == ESP_OK) err = nvs_commit(handle);
  nvs_close(handle);
  if (err != ESP_OK) {
    err = nvs_flash_erase_partition(KEPT_PARTITION);  // takes it out of use: the next read starts it again
    kept_state = 0;
  }
  if (err == ESP_OK) ESP_LOGW(TAG, "Every server's kept key erased");
  return err == ESP_OK;
}

}  // namespace luxwx_nvs
