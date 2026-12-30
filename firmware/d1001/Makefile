# D1001 firmware (Seeed reTerminal D1001: ESP32-P4, 1280x800 MIPI-DSI LCD, GSL3670 touch, LVGL).
# Ported from luxwx's eink/ build. Every build runs ESPHome in Docker through compose.yml:
# never run esphome directly.
#
#   make compile            device build against DEV_API: builds/<name>.factory.bin + .ota.bin
#   make release-firmware   the published build (no LAN update or API, no secrets, no server built in)
#                           into DIST/d1001/<build>/ (default dist/)
#   make flash              compile + flash over USB (the device on DEVICE)
#   make host-compile       build the host simulator (the same LVGL pages, rendered by SDL)
#   make host-headless      boot the simulator for 5 s with no display (smoke)
#   make host-snapshot      render one page to screenshots/ (HOST_ARGS="-s host_screen <n>";
#                           add "-s host_detail first" to open a table page's first row)
#   make host-snapshot-all  render every page to screenshots/, the table pages' details too
#   make host-check-dots    fail when a usage page draws in the page dots' band (after host-snapshot-all)
#                           (any host target: HOST_THEME=<pack> HOST_SCHEME=dark|light, default ember
#                           dark; SHOTS=<dir> for where host-snapshot-all writes)
#   make unit               run the firmware's unit tests (tests/: the C++ ones, and the tooling's Python)
#   make dev-display-register  register the test display on dev (once; prints the claim code)
#   make dev-answers        fetch every answer a display reads from dev, with the test display's key
#   make dev-check          the end-to-end check against dev: dev-answers, every answer read by the
#                           device's parsers, every usage page drawn from them (DEV_SHOTS)
#   make cycle-check        run the device's self-scheduling scripts, in their modes, on the host:
#                           the config cycle, claim retries and low-battery rounds keep going
#   make clean              remove the build trees
#
# Flashing a build by hand: the .factory.bin goes over USB with ESPHome Web (web.esphome.io,
# Connect, Install, no erase). It spans flash from 0x0 to the app at 0x20000, so it also blanks NVS
# (0x9000): the display forgets its WiFi password and server. Each server's id, key and claim are
# kept in the lxkeys partition, past the image: on a server it was claimed on before, it takes
# its key back and shows usage; on a new one it registers and shows a claim code. The .ota.bin,
# sent over the network (`esphome upload`, or the server's update), keeps everything, the server too,
# whatever server is built into it. The app alone written over USB (at 0x20000) does not move
# a display that has taken updates either: flash still says its image came over the network, and after
# an odd number of updates the display runs the other slot (0x620000), not the app just written. An install page's block
# (0xC20000, past the factory image) names the server before the one built in: `make flash` blanks it
# when a server is built in. secrets.yaml is made once and kept: a display takes network updates only
# with the ota_password it was built with.

.DEFAULT_GOAL := help
SHELL := /bin/bash

# The firmware's version is the app's (the repo-root VERSION file); a build string adds the commit,
# so every committed source state reports a distinct firmware_version.
VERSION := $(shell cat ../../VERSION 2>/dev/null || echo 0.0.0-dev)
COMMIT  := $(shell git rev-parse --short HEAD 2>/dev/null || echo nogit)
# Staged and untracked changes count, and the repo's VERSION file, so a build string names exactly
# what was built.
# A tree git cannot answer for (no repository, another owner's) counts as changed.
DIRTY   := $(shell s=$$(git status --porcelain -- . ../../VERSION 2>/dev/null) || s=unknown; [ -z "$$s" ] || echo -dirty)
BUILD   := $(VERSION)+$(COMMIT)$(DIRTY)

# This machine's settings, the repo root's gitignored Makefile.local (its Makefile.local.example
# lists them; an issue's worktree links the main checkout's copy in): REGISTRY, the registry the
# simulator image comes from, DEV_DOMAIN and PROD_DOMAIN. A clean copy of the commit has none, and
# the published build needs none.
-include ../../Makefile.local
$(if $(and $(PROD_URL),$(if $(PROD_DOMAIN),,x)),$(warning Makefile.local sets PROD_URL, which make does not read: set PROD_DOMAIN there, the domain after https://luxtokens.))
# The servers a device build and the dev checks talk to: dev is dev-luxtokens on DEV_DOMAIN (the
# name the root's smoke probes), prod is luxtokens on PROD_DOMAIN. Empty when this machine has no settings: a
# device build then has no server built in, and the dev targets refuse.
DEV_API  ?= $(if $(strip $(DEV_DOMAIN)),https://dev-luxtokens.$(strip $(DEV_DOMAIN)))
PROD_API ?= $(if $(strip $(PROD_DOMAIN)),https://luxtokens.$(strip $(PROD_DOMAIN)))
API      ?= $(DEV_API)
require_dev_api = [ -n '$(DEV_API)' ] || { echo "REFUSING: DEV_API is empty: set DEV_DOMAIN in the repo root's Makefile.local (Makefile.local.example), or pass DEV_API=https://<dev server>" >&2; exit 1; }

YAML      := d1001-dev.yaml
# The published build: no ESPHome native API or LAN update, so no secret in it (d1001.yaml).
RELEASE_YAML := d1001.yaml
HOST_YAML := d1001-host.yaml
NAME      := luxtokens_d1001
HOST_NAME := luxtokens_d1001_host
DEVICE    ?= /dev/ttyACM0

# The ESPHome release both builds use (compose.yml pins the same one for the device build), and the
# simulator image luxwx publishes for it.
MIRROR_VERSION := 2026.11.1
REGISTRY       ?=
HOST_TAG       := $(MIRROR_VERSION)
HOST_IMAGE     := $(REGISTRY)/luxardolabs/luxwx-eink-host:$(HOST_TAG)
export REGISTRY HOST_TAG

# Compose runs as the invoking user, so build output on the shared volume is theirs. Root runs as
# the owner of this tree instead: on the share that is 1000, the user the share maps files to (as
# root, ESP-IDF's tool unpacking chowns each file, the share refuses it, and cmake and gcc land
# without their execute bit); in publish-artifact's clean copy of the commit, a root-owned temporary
# directory, it is root, the one user that can write there. `UID` is read-only in bash: env injects
# it. COMPOSE_PROJECT keeps this tree's runs apart from others'.
RUN_UID := $(if $(filter 0,$(shell id -u)),$(shell stat -c %u .),$(shell id -u))
RUN_GID := $(if $(filter 0,$(shell id -g)),$(shell stat -c %g .),$(shell id -g))
COMPOSE_PROJECT ?= luxtokens-d1001
# The firmware tree the simulator targets build and run: this one, or bench-calibrate's copy of a
# release's. Its compose.yml mounts it as /config, so every host-side path below starts with it.
HOST_SRC ?= .
COMPOSE := env UID=$(RUN_UID) GID=$(RUN_GID) docker compose -p $(COMPOSE_PROJECT) --project-directory $(HOST_SRC) -f $(HOST_SRC)/compose.yml
ESPHOME := $(COMPOSE) run --rm esphome
# A server's address as the display keeps it, with no slash at its end (the routes start with one),
# and its host.
server_url   = $(if $(filter %/,$(1)),$(call server_url,$(patsubst %/,%,$(1))),$(1))
server_host  = $(patsubst https://%,%,$(patsubst http://%,%,$(call server_url,$(1))))
# The server a build has built in, quoted: three empty arguments when it has none.
server_subs  = -s api_base '$(call server_url,$(1))' -s web_base '$(call server_url,$(1))' -s web_host '$(call server_host,$(1))'
SUBS        := -s fw_version $(VERSION) -s fw_build $(BUILD) $(call server_subs,$(strip $(API)))

BUILD_DIR   := .esphome/build/$(NAME)/build
OUT_DIR     := builds
# The image names the server it was built for: a dev build is never mistaken for a prod one.
API_HOST    := $(or $(call server_host,$(strip $(API))),no-server)
OUT_FACTORY := $(OUT_DIR)/$(NAME)-$(API_HOST)-$(BUILD).factory.bin
OUT_OTA     := $(OUT_DIR)/$(NAME)-$(API_HOST)-$(BUILD).ota.bin
HOST_BIN    := .esphome/build/$(HOST_NAME)/.pioenvs/$(HOST_NAME)/program

.PHONY: help host-check-dots dev-check release-firmware check-secrets compile flash clean version unit host-pull host-compile host-headless host-snapshot \
	host-snapshot-all host-snapshot-trends host-snapshot-choices host-clean cycle-check host-palette \
	dev-display-register dev-answers host-bench bench-calibrate

# The test display on dev (tooling/dev_display.py): its key lives in the main checkout, beside this
# Makefile, gitignored and mode 0600, so every worktree reads the one key; it is never printed.
MAIN_CHECKOUT := $(abspath $(dir $(shell git rev-parse --path-format=absolute --git-common-dir 2>/dev/null))/)
DEV_KEY       ?= $(MAIN_CHECKOUT)/firmware/d1001/.dev-device.key
DEV_MAC       ?= 02:E2:E0:00:00:01
DEV_ANSWERS   ?= builds/dev-answers

help:
	@sed -n '1,/^$$/p' $(firstword $(MAKEFILE_LIST)) | sed -n 's/^#   //p'
	@echo "  version $(BUILD), API $(API)"

version:
	@echo "version: $(VERSION)"
	@echo "build:   $(BUILD)"
	@echo "api:     $(API)"

# secrets.yaml (from secrets.yaml.example) must hold real values: a placeholder OTA password would
# let anyone on the display's network push a firmware.
# The values as ESPHome reads them (tooling/check_secrets.py, in ESPHome's own image).
check-secrets:
	@$(COMPOSE) run --rm -T --entrypoint python esphome tooling/check_secrets.py secrets.yaml

# Every usage page is its top bar and one body laid out by flow (DESIGN.md, "Laid out by flow"):
# fails naming each block a page places at an x or y of its own.
layout-check:
	@$(COMPOSE) run --rm -T --entrypoint python esphome tooling/check_layout.py common/d1001

# Register the test display on dev, once per machine: its key goes to DEV_KEY (0600) and its id
# beside it; it prints the claim code an admin enters at Admin -> Displays on dev. Refuses when the
# key exists (a second register of the claimed MAC leaves the new key pending).
dev-display-register:
	@$(require_dev_api)
	@python3 tooling/dev_display.py register $(DEV_API) $(DEV_KEY) $(DEV_MAC) $(VERSION)+e2e

# Every answer a display reads, fetched from dev with the test display's key into DEV_ANSWERS: one
# line each with its status and read_at (dev's data is only what its own intake receives, so an old
# read_at is old data). Fails when any answer is not 200.
dev-answers:
	@$(require_dev_api)
	@python3 tooling/dev_display.py answers $(DEV_API) $(DEV_KEY) $(DEV_ANSWERS)

# The gear panel's save against dev, as the test display (tooling/dev_display.py settings): a level
# and a scheme saved and read back, the server's refusals, and the display's own settings put back.
dev-settings:
	@$(require_dev_api)
	@python3 tooling/dev_display.py settings $(DEV_API) $(DEV_KEY)

# The end-to-end check of a display change against dev (DESIGN.md "Validating a change"): dev's
# answers fetched fresh, each read by the device's own parser (tooling/dev_check.cpp, answers.h),
# then every usage page and every saved TRENDS choice drawn from them by the simulator
# (-s host_data dev) into DEV_SHOTS, gitignored: they show dev's real hosts, repos and accounts.
# Fails on any answer not 200, any the parsers refuse, and any page whose drawing logs an LVGL or
# dev-data error.
DEV_SHOTS ?= builds/dev-shots
DEV_PAGES := 12:header 13:sessions 14:requests 15:today_a 16:today_b 17:breakdown 18:hosts 19:trends \
	20:when 21:spark 22:now 23:month 24:days 25:clock 26:insights
dev-check: dev-answers dev-settings host-compile
	$(COMPOSE) run --rm --entrypoint /bin/bash esphome-host -c '\
		g++ -std=c++17 -Wall -Wextra -Werror -isystem $(ARDUINOJSON) -o /tmp/dev_check tooling/dev_check.cpp && \
		/tmp/dev_check $(DEV_ANSWERS)'
	@mkdir -p $(DEV_SHOTS)
	@for entry in $(DEV_PAGES); do \
		$(MAKE) --no-print-directory host-snapshot HOST_ARGS="-s host_screen $${entry%%:*} -s host_chrome 0 -s host_data dev" \
			SNAPSHOT="$(DEV_SHOTS)/d1001-$${entry##*:}.png" || exit 1; \
	done
	@for f in $(DEV_ANSWERS)/trends-*.json; do \
		n=$$(basename $$f .json); n=$${n#trends-}; \
		stack=$${n##*-}; n=$${n%-*}; group=$${n##*-}; n=$${n%-*}; measure=$${n##*-}; range=$${n%-*}; \
		$(MAKE) --no-print-directory host-snapshot \
			HOST_ARGS="-s host_screen 19 -s host_chrome 0 -s host_data dev -s host_trends $$range,$$measure,$$group,$$stack" \
			SNAPSHOT="$(DEV_SHOTS)/trends/d1001-trends-$$range-$$measure-$$group-$$stack.png" || exit 1; \
	done
	@echo "dev-check: every answer read, every page drawn from dev's data: $(DEV_SHOTS)"

compile: check-secrets
	$(ESPHOME) $(SUBS) compile $(YAML)
	@mkdir -p $(OUT_DIR)
	cp $(BUILD_DIR)/firmware.factory.bin $(OUT_FACTORY)
	cp $(BUILD_DIR)/firmware.ota.bin $(OUT_OTA)
	@echo "factory (USB): $(OUT_FACTORY)"
	@echo "OTA:           $(OUT_OTA)"

# The published firmware, for a luxtokens release: the release build (d1001.yaml),
# written to DIST/d1001/<build>/ as firmware.ota.bin, firmware.factory.bin and version.txt (the
# build string the display reports as firmware_version, no newline). The server serves that layout
# (FIRMWARE_DIR). Refuses a tree with uncommitted changes, so a version names one commit.
DIST        ?= dist
# No server built in: a published display takes its server from the install page (the lxcfg
# block) or asks for it in the setup portal. Set RELEASE_API to build one with a server built in.
RELEASE_API ?=
RELEASE_DIR  = $(DIST)/d1001/$(BUILD)
release-firmware:
	@if [ -n "$(DIRTY)" ]; then echo "uncommitted changes under firmware/d1001, or git cannot say (git status): commit them first"; exit 1; fi
	$(ESPHOME) -s fw_version $(VERSION) -s fw_build $(BUILD) $(call server_subs,$(strip $(RELEASE_API))) compile $(RELEASE_YAML)
	@mkdir -p $(RELEASE_DIR)
	cp $(BUILD_DIR)/firmware.ota.bin $(RELEASE_DIR)/firmware.ota.bin
	cp $(BUILD_DIR)/firmware.factory.bin $(RELEASE_DIR)/firmware.factory.bin
	@printf '%s' '$(BUILD)' > $(RELEASE_DIR)/version.txt
	@echo "published firmware $(BUILD) (server: $(or $(RELEASE_API),none built in)): $(RELEASE_DIR)"

# The install page's block (partitions-d1001.csv lxcfg: offset and size).
LXCFG := 0xC20000 0x1000
# Compose with the display's port, and its group, for the esphome-usb service (compose.yml).
ON_DEVICE = DEVICE='$(DEVICE)' DEVICE_GID=$$(stat -Lc %g '$(DEVICE)') $(COMPOSE)
# Compiled before anything on the display changes, so a build that fails leaves it as it was.
flash: check-secrets
	@echo "server built in: $(API_HOST)"
	@[ -e '$(DEVICE)' ] || { echo "REFUSING: no display at $(DEVICE): plug it in over USB, or pass DEVICE=<its port>" >&2; exit 1; }
	$(ESPHOME) $(SUBS) compile $(YAML)
	$(if $(strip $(API)),$(ON_DEVICE) run --rm --entrypoint esptool esphome-usb --chip esp32p4 --port $(DEVICE) --after no-reset erase-region $(LXCFG))
	$(ON_DEVICE) run --rm esphome-usb $(SUBS) upload $(YAML) --device $(DEVICE)
	$(ON_DEVICE) run --rm esphome-usb $(SUBS) logs $(YAML) --device $(DEVICE)

clean:
	$(ESPHOME) clean $(YAML)

# ── Host simulator ────────────────────────────────────────────────────────────────────────────────
host-pull:
	@[ -n '$(REGISTRY)' ] || { echo "REFUSING: REGISTRY is empty: set it in the repo root's Makefile.local (Makefile.local.example), the registry the simulator image is published to" >&2; exit 1; }
	@docker image inspect '$(HOST_IMAGE)' >/dev/null 2>&1 || docker pull '$(HOST_IMAGE)' >/dev/null || { \
		echo "REFUSING: $(HOST_IMAGE) is not in the registry (luxwx publishes it: make publish-mirror in luxwx/eink)" >&2; exit 1; }

# The simulator paints in one of the web page's theme packs, as GET /config's palette would
# (tooling/palette.py writes it from app/static/css/themes.css into common/d1001/host_palette.h).
HOST_THEME  ?= ember
HOST_SCHEME ?= dark
host-palette:
	python3 $(HOST_SRC)/tooling/palette.py $(HOST_SRC)/../../app/static/css/themes.css $(HOST_THEME) $(HOST_SCHEME) \
		$(HOST_SRC)/common/d1001/host_palette.h

# HOST_FIXTURE=huge, empty or nohours (WHEN with no hours sent) shows the hostile answers
# (common/d1001/host_fixtures.h) in place of the sample answers (sample/).
HOST_FIXTURE ?=
host-compile: host-pull host-palette
	$(COMPOSE) run --rm esphome-host $(if $(HOST_FIXTURE),-s host_fixture $(HOST_FIXTURE)) $(HOST_STILL) $(HOST_ARGS) \
		compile $(HOST_YAML)

host-headless: host-compile
	$(COMPOSE) run --rm --entrypoint /bin/bash -e SDL_VIDEODRIVER=dummy esphome-host \
		-c 'timeout 5 $(HOST_BIN); s=$$?; echo "exit=$$s"; [ $$s = 124 ]'
	@echo "the D1001 simulator boots and runs"

# Renders at exactly 1280x800 through an Xvfb of the container's own (compose.yml gives it neither the
# host's X sockets nor its network), so snapshots taken at once never see each other's screen. A page that makes LVGL log a warning or an error fails: on the device
# every such line goes out on the serial log and holds the loop. So does a page drawn from dev's
# answers or the sample's when one is missing or its parser refuses it (host_dev.h). The capture
# waits for the page to be painted (the simulator logs it, up to 30 s), then is taken again each
# second, up to 10 s, while the screen is one colour, and fails if it never draws.
SNAPSHOT ?= screenshots/d1001-latest.png
host-snapshot: HOST_STILL := -s host_still 1
host-snapshot: host-compile
	@mkdir -p $(dir $(SNAPSHOT))
	$(COMPOSE) run --rm --entrypoint /bin/bash esphome-host -c '\
		chmod +x $(HOST_BIN) || exit 1; \
		Xvfb :99 -nolisten tcp -screen 0 1280x800x24 & x=$$!; sleep 0.5; \
		DISPLAY=:99 SDL_VIDEODRIVER=x11 SDL_VIDEO_WINDOW_POS=0,0 $(HOST_BIN) > /tmp/sim.log 2>&1 & p=$$!; \
		for i in $$(seq 60); do grep -aq "\]: screen [0-9]* painted" /tmp/sim.log && break; sleep 0.5; done; \
		sleep 1; for i in 1 2 3 4 5 6 7 8 9 10; do \
			DISPLAY=:99 import -window root /config/$(SNAPSHOT); s=$$?; [ $$s = 0 ] || break; \
			[ "$$(convert /config/$(SNAPSHOT) -format %k info:)" -gt 1 ] && break; s=2; sleep 1; \
		done; \
		kill $$p $$x 2>/dev/null; wait $$p $$x 2>/dev/null; \
		if [ $$s = 2 ]; then echo "$(SNAPSHOT) stayed one colour: the simulator drew nothing"; exit 1; fi; \
		if grep -aE "\[[WE]\]\[lvgl|\[E\]\[dev" /tmp/sim.log | sed "s/^\[[0-9:]*\]//" | sort | uniq -c | sort -rn | head -5 | grep .; then \
			echo "LVGL or the dev data failed while drawing $(SNAPSHOT)"; exit 1; fi; exit $$s'
	@echo "saved $(SNAPSHOT)"

# Every page, named for its page (host_screen values are the simulator's page numbers).
PAGES := 1:setup 3:claim 5:firmware 6:resetting 7:reconnecting 9:wifi_auth_fail \
	10:wifi_not_found 11:low_battery 12:header 13:sessions 14:requests \
	15:today_a 16:today_b 17:breakdown 18:hosts 19:trends 20:when 21:spark 22:now 23:month 24:days 25:clock 26:insights
# The table pages again with their first row's detail open, as a tap on it opens it, and TRENDS
# with a repo and a host chosen and its filter menu open.
DETAIL_PAGES := 13:sessions 14:requests 17:breakdown 19:trends
# Where host-snapshot-all and host-check-dots put and read the screenshots: screenshots/ for the
# default theme; another, such as SHOTS=screenshots/light with HOST_SCHEME=light, for the rest. The
# pages are drawn without the chrome (host_chrome 0), so the dots band shows what the page draws.
SHOTS ?= screenshots
host-snapshot-all:
	@for entry in $(PAGES); do \
		$(MAKE) --no-print-directory host-snapshot HOST_ARGS="-s host_screen $${entry%%:*} -s host_chrome 0" \
			SNAPSHOT="$(SHOTS)/d1001-$${entry##*:}.png" || exit 1; \
	done
	@for entry in $(DETAIL_PAGES); do \
		$(MAKE) --no-print-directory host-snapshot \
			HOST_ARGS="-s host_screen $${entry%%:*} -s host_detail first -s host_chrome 0" \
			SNAPSHOT="$(SHOTS)/d1001-$${entry##*:}-detail.png" || exit 1; \
	done
	@# CLOCK as the night clock shows it, in the theme and in red.
	@$(MAKE) --no-print-directory host-snapshot HOST_ARGS="-s host_screen 25 -s host_night clock -s host_chrome 0" \
		SNAPSHOT="$(SHOTS)/d1001-clock-night.png"
	@$(MAKE) --no-print-directory host-snapshot HOST_ARGS="-s host_screen 25 -s host_night red_clock -s host_chrome 0" \
		SNAPSHOT="$(SHOTS)/d1001-clock-red.png"
	@# And before 10 in 12h, 3:24 AM, its digits centred over the date.
	@$(MAKE) --no-print-directory host-snapshot \
		HOST_ARGS="-s host_screen 25 -s host_night red_clock -s host_clock_at 283 -s host_chrome 0" \
		SNAPSHOT="$(SHOTS)/d1001-clock-red-early.png"
	@# CLOCK with the flip clock on: each digit on its card.
	@$(MAKE) --no-print-directory host-snapshot HOST_ARGS="-s host_screen 25 -s host_flip 1 -s host_chrome 0" \
		SNAPSHOT="$(SHOTS)/d1001-clock-flip.png"
	@$(MAKE) --no-print-directory host-snapshot \
		HOST_ARGS="-s host_screen 25 -s host_night red_clock -s host_flip 1 -s host_chrome 0" \
		SNAPSHOT="$(SHOTS)/d1001-clock-flip-red.png"
	@# And before 10 in 12h, 03:24 AM, where the hour's leading zero has its card.
	@$(MAKE) --no-print-directory host-snapshot \
		HOST_ARGS="-s host_screen 25 -s host_night red_clock -s host_flip 1 -s host_clock_at 283 -s host_chrome 0" \
		SNAPSHOT="$(SHOTS)/d1001-clock-flip-early.png"
	@# The display panel the gear opens, over HEADER with the chrome, so the gear shows too.
	@$(MAKE) --no-print-directory host-snapshot HOST_ARGS="-s host_screen 12 -s host_detail settings -s host_chrome 1" \
		SNAPSHOT="$(SHOTS)/d1001-settings.png"
	@# The pop-ups: the WiFi form over SETUP, and the recent errors over HOSTS.
	@$(MAKE) --no-print-directory host-snapshot HOST_ARGS="-s host_screen 1 -s host_detail wifi -s host_chrome 0" \
		SNAPSHOT="$(SHOTS)/d1001-wifi-popup.png"
	@$(MAKE) --no-print-directory host-snapshot HOST_ARGS="-s host_screen 18 -s host_detail errors -s host_chrome 0" \
		SNAPSHOT="$(SHOTS)/d1001-errors-popup.png"

# TRENDS at each range, each measure, group and stack, and the hostile answers (host_fixture huge
# and empty), each "range,measure,group,stack[:fixture]", into $(SHOTS)/trends/: the chart's scale,
# bars, dates and legend under every choice the page's buttons make.
TRENDS_CHOICES := 7d,usd,day,parts 30d,usd,day,parts 90d,usd,day,parts mtd,usd,day,parts \
	last-month,usd,day,parts all,usd,month,parts 90d,usd,week,repo 30d,tokens,day,parts \
	30d,tokens,week,model 30d,sessions,day,host 30d,usd,day,user 7d,sessions,day,parts 30d,usd,day,parts:huge \
	30d,usd,day,parts:empty
host-snapshot-trends:
	@mkdir -p $(SHOTS)/trends
	@for entry in $(TRENDS_CHOICES); do \
		choice=$${entry%%:*}; fixture=$$(case $$entry in *:*) echo $${entry##*:};; esac); \
		name=$$(echo $$choice | tr , -)$${fixture:+-$$fixture}; \
		$(MAKE) --no-print-directory host-snapshot \
			HOST_ARGS="-s host_screen 19 -s host_chrome 0 -s host_trends $$choice" HOST_FIXTURE="$$fixture" \
			SNAPSHOT="$(SHOTS)/trends/d1001-trends-$$name.png" || exit 1; \
	done

# The other pages with buttons, under each choice, into $(SHOTS)/choices/: TODAY BY (17) under each
# split, and HOSTS (18) under the shortest and longest spans and each sort, each "page:setting:value".
CHOICES := 17:host_breakdown:host 17:host_breakdown:model 17:host_breakdown:skill 17:host_breakdown:user \
	17:host_breakdown:mcp 17:host_breakdown:effort 18:host_hosts:1h,name 18:host_hosts:24h,name \
	18:host_hosts:6h,cpu 18:host_hosts:6h,mem
host-snapshot-choices:
	@mkdir -p $(SHOTS)/choices
	@for entry in $(CHOICES); do \
		page=$${entry%%:*}; rest=$${entry#*:}; setting=$${rest%%:*}; value=$${rest#*:}; \
		name=$$(echo "$$page-$$value" | sed 's/^17-/breakdown-/; s/^18-/hosts-/' | tr , -); \
		$(MAKE) --no-print-directory host-snapshot \
			HOST_ARGS="-s host_screen $$page -s host_chrome 0 -s $$setting $$value" \
			SNAPSHOT="$(SHOTS)/choices/d1001-$$name.png" || exit 1; \
	done

# The usage pages (the ones the rotation shows, with their page dots), by screenshot name.
DOT_PAGES := header sessions requests today_a today_b breakdown hosts trends when days \
	spark now month clock insights
# The page dots' band (y 768-800, DESIGN.md) holds nothing but the dots: fails naming each usage
# page's screenshot that draws there, any second colour or one that is not the theme's background. Run after host-snapshot-all
# (with the same HOST_THEME, HOST_SCHEME and SHOTS); needs ImageMagick on the host.
host-check-dots: host-palette
	@bg=$$(grep -o '"bg":"#[0-9a-f]*"' common/d1001/host_palette.h | cut -d'"' -f4); bad=0; \
	for p in $(DOT_PAGES); do \
		m=$$(magick $(SHOTS)/d1001-$$p.png -crop 1280x32+0+768 +repage -format "%k " -write info: -fuzz 6% \
			-transparent "$$bg" -alpha extract -format "%[fx:mean]" info:) || exit 1; \
		if [ "$${m%% *}" != 1 ] || awk "BEGIN{exit !($${m#* } > 0)}"; then echo "draws in the dots band: $$p"; bad=1; fi; \
	done; \
	if [ $$bad = 1 ]; then exit 1; fi; echo "dots band clear on every usage page"

# What LVGL's drawing costs on each usage page, with the glow and without (common/d1001/host_bench.h):
# each page's entry animations run as the rotation starts them, logged with the device's "entry ...
# frames ... drawing" line, then five full redraws of the still page timed. The build machine is
# faster than the P4: read the pages' order and the glow's share, not the times themselves. Writes
# every line to BENCH_LOG.
BENCH_PAGES := 12 13 14 15 16 17 18 19 20 24 21 22 23 25 26
BENCH_LOG ?= .esphome/bench.log
host-bench:
	@mkdir -p $(HOST_SRC)/$(dir $(BENCH_LOG)); : > $(HOST_SRC)/$(BENCH_LOG)
	@for s in $(BENCH_PAGES); do for g in on 0; do \
		$(MAKE) --no-print-directory host-compile HOST_ARGS="-s host_screen $$s -s host_bench 1 -s host_glow $$g -s host_data fixture" \
			>/dev/null || exit 1; \
		$(COMPOSE) run --rm -T --entrypoint /bin/bash -e SDL_VIDEODRIVER=dummy esphome-host -c '\
			timeout 30 $(HOST_BIN) > $(BENCH_LOG).raw 2>&1' >/dev/null || { \
			echo "screen $$s, glow $$g: the simulator crashed or never finished ($(BENCH_LOG).raw)"; exit 1; }; \
		grep -a "\]\[rotation:\|\]\[bench:[0-9]*\]: screen" $(HOST_SRC)/$(BENCH_LOG).raw \
			| sed "s/^.*\]: /glow $$g: /; s/\x1b\[[0-9;]*m//g" | tee -a $(HOST_SRC)/$(BENCH_LOG); \
		grep -q "^glow $$g: screen $$s: redraw" $(HOST_SRC)/$(BENCH_LOG) || { echo "screen $$s, glow $$g: not timed"; exit 1; }; \
	done; done
	@if [ -f $(BENCH_CAL) ]; then python3 -I tooling/bench_device.py estimate --bench $(HOST_SRC)/$(BENCH_LOG) \
		--calibration $(BENCH_CAL); else echo "no $(BENCH_CAL): run make bench-calibrate for device estimates"; fi

# What LVGL redraws each second on a page standing still, and as CLOCK's time moves on a minute
# (host_redraws.h): CLOCK as a playlist's page (its top bar and chrome refreshed each second), as
# the night clock and as the red night clock, each with the flip clock off and on (screen:night:flip).
# Fails when a still second redraws anything, a minute more than the digits it changes (with the
# flip clock, in any one frame of its flip), or a run does not count every second.
REDRAW_RUNS := 25:: 25:clock: 25:red_clock: 25::1 25:red_clock:1
host-redraws:
	@for r in $(REDRAW_RUNS); do s=$${r%%:*}; rest=$${r#*:}; n=$${rest%%:*}; f=$${rest#*:}; \
		$(MAKE) --no-print-directory host-compile \
			HOST_ARGS="-s host_screen $$s -s host_redraws 1 $${n:+-s host_night $$n} $${f:+-s host_flip $$f}" \
			>/dev/null || exit 1; \
		$(COMPOSE) run --rm -T --entrypoint /bin/bash -e SDL_VIDEODRIVER=dummy esphome-host -c '\
			timeout 30 $(HOST_BIN) 2>&1' | grep -a "\]\[redraws:" \
			| sed "s/^.*\]: /$${n:-page}$${f:+ flip}: /; s/\x1b\[[0-9;]*m//g"; \
	done | tee .esphome/redraws.log
	@! grep -a " OVER$$" .esphome/redraws.log || { echo "a page redraws more than changed on it"; exit 1; }
	@[ "$$(grep -ac " second [0-9]* (" .esphome/redraws.log)" = "$$(( $(words $(REDRAW_RUNS)) * 8 ))" ] || \
		{ echo "a run did not count every second (.esphome/redraws.log)"; exit 1; }

# Which screenshots now differ from the committed ones in their pixels (ImageMagick's compare, in
# the simulator image), not their bytes: a PNG drawn again differs in its bytes alone. Lists each
# changed one with the count of its pixels that differ, and each new one.
host-shots-diff:
	@rm -rf .esphome/committed; mkdir -p .esphome/committed
	@git archive HEAD screenshots | tar -x --no-same-owner -C .esphome/committed
	@$(COMPOSE) run --rm -T --entrypoint /bin/bash esphome-host -c '\
		cd /config; for f in $$(find screenshots -name "*.png" | sort); do \
			old=.esphome/committed/$$f; \
			if [ ! -f $$old ]; then echo "new: $$f"; continue; fi; \
			n=$$(compare -metric AE $$f $$old null: 2>&1); \
			[ "$$n" = "0" ] || echo "$$n px: $$f"; \
		done'

# The flip clock's flips as pictures: CLOCK with the flip clock on (FLIP_NIGHT: empty, clock or
# red_clock), the screen recorded every FRAME_MS through each minute's flip of the redraw count
# (host_redraws.h redraws_tick), laid out a flip a row into FLIP_SHEET: 22:41 to 22:42, 22:59 and
# 23:00. The full frames stay in .esphome/frames, as host-frames' do.
FRAME_MS ?= 40
FLIP_NIGHT ?=
FLIP_SHEET ?= .esphome/flip$(if $(FLIP_NIGHT),-$(FLIP_NIGHT)).png
host-flip:
	@$(MAKE) --no-print-directory host-compile \
		HOST_ARGS="-s host_screen 25 -s host_redraws 1 -s host_flip 1 -s host_frames $(FRAME_MS) $(if $(FLIP_NIGHT),-s host_night $(FLIP_NIGHT))" \
		>/dev/null || exit 1
	@rm -rf .esphome/frames; mkdir -p .esphome/frames
	@$(COMPOSE) run --rm -T --entrypoint /bin/bash -e SDL_VIDEODRIVER=dummy esphome-host -c '\
		timeout 30 $(HOST_BIN) > /dev/null 2>&1; \
		cd /config/.esphome/frames && ls flip-*.ppm >/dev/null 2>&1 || { echo "no flips recorded"; exit 1; }; \
		for s in $$(ls flip-*.ppm | cut -d- -f2 | sort -un); do \
			convert $$(ls flip-$$s-*.ppm | sort) -resize 320x200 -bordercolor white -border 2 +append row-$$s.png; \
		done; \
		convert $$(ls row-*.png | sort -t- -k2,2n) -append /config/$(FLIP_SHEET)'
	@echo "saved $(FLIP_SHEET)"

# A page's entry animation as pictures: SCREEN (a host_screen number) drawn as rotation_show draws
# it, the screen recorded every FRAME_MS from the entry's start, then laid out in time order, four
# a row, into FRAMES_SHEET (convert, not montage: montage draws labels in a font the simulator image
# does not have, and stops). What a motion looks like on the device, frame by frame, without one.
# The full 1280x800 frames stay in .esphome/frames, named for their time in ms. LVGL's clock is
# stepped from one to the next (host_bench.h record_frames), so FRAME_MS=16 is as exact as 50.
SCREEN ?= 15
FRAMES_SHEET ?= .esphome/frames-$(SCREEN).png
host-frames:
	@$(MAKE) --no-print-directory host-compile HOST_ARGS="-s host_screen $(SCREEN) -s host_bench 1 -s host_frames $(FRAME_MS)" \
		>/dev/null || exit 1
	@rm -rf .esphome/frames; mkdir -p .esphome/frames
	@$(COMPOSE) run --rm -T --entrypoint /bin/bash -e SDL_VIDEODRIVER=dummy esphome-host -c '\
		timeout 30 $(HOST_BIN) > /dev/null 2>&1; \
		cd /config/.esphome/frames && ls *.ppm >/dev/null 2>&1 || { echo "no frames recorded"; exit 1; }; \
		i=0; ls *.ppm | sort | xargs -n 4 | while read -r row; do \
			convert $$row -resize 640x400 -bordercolor white -border 4 +append row-$$(printf %03d $$i).png; i=$$((i + 1)); \
		done; \
		convert $$(ls row-*.png | sort) -append /config/$(FRAMES_SHEET)'
	@echo "saved $(FRAMES_SHEET)"

# The simulator draws many times faster than the P4, so host-bench's times are scaled by the
# device's own (telemetry's page_frames, page_frames.h): bench-calibrate runs host-bench on the
# released firmware's commit (FW, its build, e.g. 2026.12.12+3bbe664: its firmware and the theme
# palette the simulator reads, in a copy under .esphome, timed by this tree's host_bench.h so both
# sides are measured alike, and built and run by this Makefile's host-bench with HOST_SRC at the
# copy, so make gitleaks reads every build it runs) and divides the device's
# page_frames on that release (DEVICE_FRAMES, make device-frames' JSON) by it, per screen, into BENCH_CAL,
# committed. host-bench then prints each screen's estimated device times (tooling/bench_device.py).
BENCH_CAL ?= bench/device.json
CAL_DIR = .esphome/calibrate
bench-calibrate:
	@test -n "$(FW)" -a -f "$(DEVICE_FRAMES)" || { echo "usage: make bench-calibrate FW=<build> DEVICE_FRAMES=<json>"; exit 1; }
	rm -rf $(CAL_DIR) && mkdir -p $(CAL_DIR)
	git -C ../.. archive $(lastword $(subst +, ,$(FW))) firmware/d1001 app/static/css/themes.css \
		| tar -x --no-same-owner -C $(CAL_DIR)
	cp common/d1001/host_bench.h $(CAL_DIR)/firmware/d1001/common/d1001/host_bench.h
	$(MAKE) --no-print-directory host-bench HOST_SRC=$(CAL_DIR)/firmware/d1001 COMPOSE_PROJECT=$(COMPOSE_PROJECT)-cal \
		BENCH_CAL=none
	@mkdir -p $(dir $(BENCH_CAL))
	python3 -I tooling/bench_device.py calibrate --bench $(CAL_DIR)/firmware/d1001/.esphome/bench.log \
		--device $(DEVICE_FRAMES) \
		--firmware $(FW) --out $(BENCH_CAL)
	rm -rf $(CAL_DIR)

# The firmware's own logic that runs anywhere (common/d1001/*.h), compiled and run natively in the
# simulator image (it has g++). The answer parsers (answers.h) build on the device's JSON library,
# ArduinoJson at the version ESPHome's json: pins, which the simulator build fetches (ARDUINOJSON).
# Then the YAML's own scripts, over stand-ins for the hardware: updates (tests/ota_update), the setup
# portal (tests/portal), a /config answer that is no config (tests/config_answer) and the state machine
# on ESPHome's scheduler (tests/state_machine).
ARDUINOJSON = $(firstword $(wildcard .esphome/pio_components/host/*/bblanchon/ArduinoJson/src))
unit: host-compile
	@test -n "$(ARDUINOJSON)" || { echo "ArduinoJson not found under .esphome/pio_components/host"; exit 1; }
	$(COMPOSE) run --rm --entrypoint /bin/bash esphome-host -c '\
		mkdir -p /tmp/t; failed=0; for t in tests/test_*.cpp; do \
			n=$$(basename $$t .cpp); \
			g++ -std=c++17 -Wall -Wextra -Werror -isystem $(ARDUINOJSON) -o /tmp/t/$$n $$t && /tmp/t/$$n || failed=$$((failed + 1)); \
		done; \
		for t in tests/test_*.py; do python3 $$t || failed=$$((failed + 1)); done; \
		tests/ota_update/run.sh || failed=$$((failed + 1)); \
		tests/portal/run.sh || failed=$$((failed + 1)); \
		tests/config_answer/run.sh $(ARDUINOJSON) || failed=$$((failed + 1)); \
		tests/usage_net/run.sh || failed=$$((failed + 1)); \
		tests/screen_rules/run.sh $(ARDUINOJSON) || failed=$$((failed + 1)); \
		tests/night_clock/run.sh $(ARDUINOJSON) || failed=$$((failed + 1)); \
		tests/page_motion/run.sh $(ARDUINOJSON) || failed=$$((failed + 1)); \
		tests/state_machine/run.sh $(ARDUINOJSON) || failed=$$((failed + 1)); \
		if [ $$failed -gt 0 ]; then echo "$$failed test file(s) failed"; exit 1; fi'

# The modes base-d1001.yaml gives state_operational, state_idle, state_claiming and
# state_low_battery, run in tests/cycle_loop_host.yaml for 8 s: fails unless the config cycle (a
# 200 ms idle), the claim retries and the low-battery rounds each ran at least 5 times (a script
# that stops does so after 2).
script_mode = $(shell awk '/^  - id: $(1)$$/{f=1;next} f&&/^    mode:/{print $$2;exit}' common/base-d1001.yaml)
cycle-check: host-pull
	$(COMPOSE) run --rm esphome-host -s operational_mode $(call script_mode,state_operational) \
		-s idle_mode $(call script_mode,state_idle) -s claiming_mode $(call script_mode,state_claiming) \
		-s low_battery_mode $(call script_mode,state_low_battery) \
		compile tests/cycle_loop_host.yaml >/dev/null
	@$(COMPOSE) run --rm -T --entrypoint /bin/bash esphome-host -c '\
		out=$$(timeout 20 tests/.esphome/build/cycle-loop/.pioenvs/cycle-loop/program 2>&1 | tail -1); \
		echo "$$out"; c=$${out#cycles=}; c=$${c%% *}; k=$${out#*claims=}; k=$${k%% *}; l=$${out##*lows=}; \
		[ "$${c:-0}" -ge 5 ] && [ "$${k:-0}" -ge 5 ] && [ "$${l:-0}" -ge 5 ] || { echo "a self-scheduling script stopped"; exit 1; }'

host-clean:
	$(COMPOSE) run --rm esphome-host clean $(HOST_YAML)
