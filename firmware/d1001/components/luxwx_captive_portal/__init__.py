"""ESPHome external component: luxwx_captive_portal.

Branded captive portal for LuxWX e-ink displays. Replaces ESPHome's built-in
captive_portal with LuxWX branding, removes OTA upload, and sets a unique
AP SSID (LuxWX-{last4MAC}) at runtime.

C++ namespace is `captive_portal` (same as built-in) so ESPHome's wifi
component integration works transparently.

Usage in YAML:
  external_components:
    - source:
        type: local
        path: components
      components: [luxwx_captive_portal]

  luxwx_captive_portal:
"""

import logging

import esphome.codegen as cg
from esphome.components import web_server_base, wifi
from esphome.components.web_server_base import CONF_WEB_SERVER_BASE_ID
from esphome.config_helpers import filter_source_files_from_platform
import esphome.config_validation as cv
from esphome.const import (
    CONF_AP,
    CONF_ID,
    PLATFORM_ESP32,
    PlatformFramework,
)
from esphome.core import CORE, coroutine_with_priority
from esphome.coroutine import CoroPriority
import esphome.final_validate as fv
from esphome.types import ConfigType

_LOGGER = logging.getLogger(__name__)

DEPENDENCIES = ["wifi"]
CODEOWNERS = ["@luxardolabs"]


def AUTO_LOAD() -> list[str]:
    auto_load = ["web_server_base", "captive_portal"]
    if CORE.is_esp32:
        auto_load.append("socket")
    return auto_load


# Use same C++ namespace as built-in so wifi component calls our start()
captive_portal_ns = cg.esphome_ns.namespace("captive_portal")
CaptivePortal = captive_portal_ns.class_("CaptivePortal", cg.Component)

CONFIG_SCHEMA = cv.All(
    cv.Schema(
        {
            cv.GenerateID(): cv.declare_id(CaptivePortal),
            cv.GenerateID(CONF_WEB_SERVER_BASE_ID): cv.use_id(
                web_server_base.WebServerBase
            ),
        }
    ).extend(cv.COMPONENT_SCHEMA),
    cv.only_on([PLATFORM_ESP32]),
)


def _final_validate(config: ConfigType) -> ConfigType:
    full_config = fv.full_config.get()
    wifi_conf = full_config.get("wifi")

    if wifi_conf is None:
        raise cv.Invalid(
            "Captive portal requires the wifi component to be configured"
        )

    if CONF_AP not in wifi_conf:
        _LOGGER.warning(
            "Captive portal is enabled but no WiFi AP is configured. "
            "Add 'ap:' to your WiFi configuration."
        )

    from esphome.components import socket

    socket.consume_sockets(4, "luxwx_captive_portal")(config)

    return config


FINAL_VALIDATE_SCHEMA = _final_validate


@coroutine_with_priority(CoroPriority.CAPTIVE_PORTAL)
async def to_code(config):
    paren = await cg.get_variable(config[CONF_WEB_SERVER_BASE_ID])

    var = cg.new_Pvariable(config[CONF_ID], paren)
    await cg.register_component(var, config)
    cg.add_define("USE_CAPTIVE_PORTAL")
    cg.add_define("USE_CAPTIVE_PORTAL_GZIP")
    # handle_config reads the scan results on the web server's task: without this request
    # wifi::ScanResultsLock compiles to nothing.
    wifi.request_wifi_scan_results_lock()
    # ESPHome's wifi component includes "esphome/components/captive_portal/captive_portal.h";
    # the local `captive_portal` component (AUTO_LOADed above) ships that path as a
    # forwarding header to this component's captive_portal.h.


FILTER_SOURCE_FILES = filter_source_files_from_platform(
    {
        "dns_server_esp32_idf.cpp": {
            PlatformFramework.ESP32_ARDUINO,
            PlatformFramework.ESP32_IDF,
        },
    }
)
