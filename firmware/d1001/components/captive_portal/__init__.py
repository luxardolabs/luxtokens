"""Header-only stand-in for ESPHome's built-in captive_portal.

ESPHome's wifi component includes esphome/components/captive_portal/captive_portal.h
when USE_CAPTIVE_PORTAL is defined. This component ships that header as a forward to
luxwx_captive_portal, which AUTO_LOADs it. Only loaded components reach the build's
source tree, so the header has to live in one.
"""

import esphome.config_validation as cv

CODEOWNERS = ["@luxardolabs"]

CONFIG_SCHEMA = cv.Schema({})
