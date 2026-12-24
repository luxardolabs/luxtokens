"""ESPHome external component: luxwx_nvs.

Wraps ESP-IDF NVS for human-readable key storage in the "luxwx" namespace.

Usage in YAML:
  external_components:
    - source:
        type: local
        path: components
      components: [luxwx_nvs]

  luxwx_nvs:  # Registers the component, calls init() at boot
"""

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import esp32
from esphome.const import CONF_ID

CODEOWNERS = ["@luxardolabs"]

luxwx_nvs_ns = cg.esphome_ns.namespace("luxwx_nvs")
LuxwxNvs = luxwx_nvs_ns.class_("LuxwxNvs", cg.Component)

CONFIG_SCHEMA = cv.Schema(
    {
        cv.GenerateID(): cv.declare_id(LuxwxNvs),
    }
).extend(cv.COMPONENT_SCHEMA)


async def to_code(config):
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    # nvs_flash is a built-in ESP-IDF component, not a PlatformIO library (ESPHome's
    # native ESP-IDF build looks add_library names up in the PlatformIO registry).
    esp32.include_builtin_idf_component("nvs_flash")
    # Make luxwx_nvs:: functions available in YAML lambdas
    # Note: add_global appends a semicolon, causing a harmless compiler warning
    # "extra tokens at end of #include directive". This is an ESPHome limitation.
    cg.add_global(cg.RawStatement('#include "esphome/components/luxwx_nvs/luxwx_nvs.h"'))
