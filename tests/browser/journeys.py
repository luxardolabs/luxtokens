# luxarch:browser-smoke-journeys asset v3 - emitted once by `luxarch --emit browser-smoke-journeys`; this file is yours, and re-emitting never replaces it.
"""This repo's browser-smoke settings, sign-in and journeys (tests/browser/journeys.py). YOURS.

`make smoke-browser` runs it with the guard's conftest.py and test_pages.py beside it. Write each
journey as a person uses the page: find things by role and label (`page.get_by_role("button",
name="Save")`, `page.get_by_label("Email")`), let Playwright's auto-waiting and `expect(...)` wait,
and never sleep. Logic belongs in the pytest suite; a journey proves the browser half (an HTMX swap
lands, a form posts, a script runs). --playbook browser-smoke.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from playwright.sync_api import expect

if TYPE_CHECKING:
    from playwright.sync_api import Page

# --- EDIT THIS: the signed-in roles every page is judged as, one dev-stack test user each. A role
# `member` signs in with the credentials sign_in takes (below), from the environment (or the
# git-ignored SMOKE_BROWSER_ENV_FILE): SMOKE_BROWSER_MEMBER_USER and SMOKE_BROWSER_MEMBER_PASSWORD, or
# SMOKE_BROWSER_MEMBER_PASSWORD alone for a sign-in with no user name (a PIN). A role missing any of
# them fails the run. Empty: every page is judged signed out only, and a page that needs a sign-in
# fails.
ROLES: tuple[str, ...] = ("reader",)

# --- EDIT THIS: pages only some of ROLES may open, each with those roles: `{"/admin": ("admin",)}`.
# Each listed role must open the page, every other role must be refused it (401, 403 or sent
# elsewhere), and it must be refused signed out.
PAGES_FOR: dict[str, tuple[str, ...]] = {}

# --- EDIT THIS: pages the smoke must not visit, each with the reason (shown in every run). A page
# whose visit changes state is one: a GET logout ends the signed-in session the other pages use.
_DEVICE_API = "the displays' API: it answers a device's key, never a signed-in person (make smoke probes it)"
_FRAGMENT = "htmx's fragment: asked for directly it opens the page that holds it, which is visited"
SKIP_PAGES: dict[str, str] = {
    "/admin/devices/claim/verify": "a claim's second step: with no code it returns to the first, which is visited",
    "/admin/install/lxcfg.bin": "a file to download, not a page",
    "/api/v1/usage/breakdown": _DEVICE_API,
    "/api/v1/usage/hosts": _DEVICE_API,
    "/api/v1/usage/insights": _DEVICE_API,
    "/api/v1/usage/overview": _DEVICE_API,
    "/api/v1/usage/requests": _DEVICE_API,
    "/api/v1/usage/sessions": _DEVICE_API,
    "/api/v1/usage/today": _DEVICE_API,
    "/api/v1/usage/trends": _DEVICE_API,
    "/panel": _FRAGMENT,
    "/releases/change-logs/content": _FRAGMENT,
    "/releases/content": _FRAGMENT,
    "/report": "opens this month's report at its own address: the journey below follows it",
    "/setup": "the first admin's form: not found once a stack has one",
}

# --- EDIT THIS: pages that send a signed-in person elsewhere on purpose (a landing page that forwards
# to the app), each with the reason: judged signed out as any page; signed in, their move is expected.
FORWARDS_SIGNED_IN: dict[str, str] = {}

# --- EDIT THIS: pages that answer an HTML fragment (what htmx swaps into a page), not a whole page,
# each with the reason (shown in every run). axe still judges a fragment's content, without the rules
# only a whole page can meet (a lang, a title, landmarks); a fragment path that answers a whole page
# fails the run.
FRAGMENTS: dict[str, str] = {}

# --- EDIT THIS: axe impacts that fail a page. `serious` and `critical` always do; add "moderate"
# (and "minor") to raise the bar.
AXE_FAIL_IMPACTS: set[str] = {"serious", "critical"}


# --- EDIT THIS: how a person signs in, through the app's real sign-in form. Called once per role per
# run on a page whose base URL is the stack; the browser state it leaves is saved and reused by every
# test of that role. Its parameters say what it takes: (page, user, password), or (page, password)
# for a sign-in with no user name (a PIN); nothing else. End it by waiting for something only a
# signed-in person sees, so a failed sign-in fails here and is never saved. For example (with
# `from playwright.sync_api import expect` at the top of this file):
#     page.goto("/login")
#     page.get_by_label("Email").fill(user)
#     page.get_by_label("Password").fill(password)
#     page.get_by_role("button", name="Sign in").click()
#     expect(page.get_by_role("button", name="Sign out")).to_be_visible()
def sign_in(page: Page, user: str, password: str) -> None:
    page.goto("/login")
    page.get_by_label("Login").fill(user)
    page.get_by_label("Password").fill(password)
    page.get_by_role("button", name="Sign in").click()
    expect(page.get_by_role("link", name="Trends").first).to_be_visible()


# --- EDIT THIS: your journeys, one `test_*` function each. Fixtures: `anon_page` (signed out),
# `user_page` (signed in as the first role), `page_as("admin")` (signed in as a role). Each fails the
# journey on a console error, an uncaught exception or a failed request.
def test_the_report_opens_on_this_month(user_page: Page) -> None:
    user_page.goto("/report")
    expect(user_page).to_have_url(re.compile(r"/report/\d{4}-\d{2}$"))
    expect(user_page.get_by_role("heading", level=1)).to_be_visible()


def test_a_servers_pin_and_its_charts_swap_in_place(user_page: Page) -> None:
    """The first server's pin is turned and turned back, so the run leaves the pins as they were."""
    user_page.goto("/servers")
    pin = user_page.get_by_role("button", name=re.compile(r"^pin(ned)?$")).first
    was = pin.get_attribute("aria-pressed")
    other = "false" if was == "true" else "true"
    pin.click()
    expect(pin).to_have_attribute("aria-pressed", other)
    pin.click()
    expect(pin).to_have_attribute("aria-pressed", was or "false")
    expect(user_page).to_have_url(re.compile(r"/servers$"))
    user_page.locator("#server-0").click()
    expect(user_page.locator(".server-detail .host-chart")).to_have_count(2)
    expect(user_page).to_have_url(re.compile(r"/servers\?open="))


def test_a_toggle_swaps_the_panel_in_place(user_page: Page) -> None:
    user_page.goto("/")
    toggle = user_page.locator("#by-host")
    toggle.click()
    expect(toggle).to_have_class(re.compile(r"\bon\b"))
    expect(user_page).to_have_url(re.compile(r"/$"))
