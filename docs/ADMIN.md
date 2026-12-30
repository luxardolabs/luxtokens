# Admin guide

Accounts, desk displays and the usage store. Each task has a page under `/admin/` except the password reset, a command run on the server.

Commands here run where your `compose.yml` and `.env` are.

## Signing in

Every page needs a sign-in: the usage page (`/`), Trends, Breakdowns, Report, Insights, Releases (`/releases`) and Docs (`/docs`, these guides), both from the gear menu, `/admin/` and the account pages. Open the site, sign in at `/login`, and you land on the usage page; a page you opened signed out (a display's QR link) opens once you are signed in. A sign-in lasts 8 hours at most, and ends after 30 minutes in which the site is not used; then you sign in again. A Today tab left open uses it (its figures refresh every 30 seconds), so it keeps you signed in, up to the 8 hours. A browser you sign in from is remembered for 90 days (the `__Host-sign_in_device` cookie): after 100 wrong passwords in a day from anywhere else, every other browser is refused for a day, but a remembered one still signs in. Changing your password forgets every browser but the one you changed it from. Your name and **Sign out** are at the right of the top bar on every page.

There is one account. The JSON API under `/api/v1/` does not use it: the OTLP intake takes its bearer token, and the usage reads take a claimed display's key ([API](API.md)).

### The first account

The account is created once, while none exists:

- **At `/setup`:** the app writes a one-time setup token to its log at every start while there is no account. Read it with

  ```sh
  docker compose --profile prod logs app | grep admin_bootstrap
  ```

  The line reads `open /setup and enter the token <token>`. Open `/setup`, paste the token, and choose a username and a password of 12 or more characters. A restart prints the same token again; recreating the container replaces it, and the old one stops working. Once the account exists, `/setup` answers 404 for good.

- **Or from the environment:** set `INITIAL_ADMIN_USERNAME` and `INITIAL_ADMIN_PASSWORD` in `.env` before the first start: a name of 2 to 64 letters, digits, `.`, `_` or `-` (not an email address), and a password of 12 or more characters, [in single quotes](reference/settings.md) if you typed it yourself. The account is created with that password, and the first sign-in asks for a new one. With a name or a password it refuses, the app says why in its log and opens `/setup` instead. Once an account exists these are ignored.

`SECRET_KEY` must be set first ([Settings](reference/settings.md#server)), or the app does not start. Changing it signs everyone out.

### Changing the password

`/account/password` (the **Password** tab of the admin pages): the current password, then the new one twice. Every other session ends; this one stays signed in, on the usage page. After five wrong current passwords the form is locked for a while and says so.

### A forgotten password

```sh
docker compose --profile prod exec app python -m app.cli reset-password <username>
```

It prints a one-time temporary password and ends every session. Sign in with it; the next page is the password change.

### Signing out everywhere

**Sign out** ends every session the account holds, on every browser, not only this one. A password change or a reset does the same.

## Desk displays

### The device list (page)

`/admin/` (**Admin** in the top bar of every page; every admin page shows the same row of tabs under it: Displays, Playlists, USB, Claim, Firmware, Database, Password, and Components on every environment but production) opens straight on a display's page when there is only one display (below). With none, or two and more, it lists every display that has registered: its name (which opens its page, below; its MAC address until it has one), status, WiFi signal (strong, fair or weak), firmware and when it was last heard from. Status is `unclaimed` (registered, showing its claim code), `active` (claimed, showing usage) or `disabled`.

### Claiming a display (page)

A new display, or one reflashed with a factory image (see below), shows a six-character claim code and a QR code.

1. Scan the QR code. It opens `/admin/devices/claim/<code>` (sign in first if asked; you come back to the page with the code filled). A display on firmware older than the release's opens `/admin/devices/claim?code=…`, which fills the code only on a phone already signed in: otherwise type it. Or open the **Claim** tab and type the code.
1. A code filled in from the link: check it matches the screen, tick **This code matches the one on the display in front of me**, then **Check code**.
1. Step 2 shows what the display reports (model, MAC, firmware, when it last showed the code). Give it a name and **Claim display**. A display that registered again is shown with the name it had; cleared, it has none.

The device list then names it, and the display switches to the usage screens within 15 seconds (it asks every 15 seconds while it shows its code). "No display is showing that code" means a typo or a code that expired: a code lasts 24 hours after the display last asked for it.

A display that was already claimed and registers again (after a factory flash) keeps its row: its new key waits until you claim the new code, its pages stay as they were, and so does its name unless you change or clear it when you claim.

### Installing a display over USB (page)

`/admin/install` (the **USB** tab) does everything done over a USB cable from the browser. Its **Install** card flashes a D1001 over USB from the browser (Chrome or Edge on a computer, at this server's https address) and writes this server's address into it, so nothing is typed on the display.

1. Plug the display into the computer with a USB-C cable and press **Install firmware**; pick the display in the browser's list (it shows as USB JTAG/serial), then **Install** in the pop-up (**Update** on a display already running this firmware).
1. The flash takes a minute or two. The display then takes its WiFi over the same cable: after an **Install** the pop-up asks for it; after an **Update** (which keeps no WiFi either), press **Next**, then **Connect to Wi-Fi**, and enter it.
1. The display registers with this server and shows a claim code: claim it (above).

**Change its WiFi**, at the foot of the Install card, sends a display already installed a new WiFi network: **Connect** through the installer and choose **Change Wi-Fi**; that handshake restarts the display. The **Logs** card watches a display's messages over the same cable without reinstalling or restarting it, as ESPHome Web does: **Watch logs**, pick the display, and its messages appear on the page. **Restart display** restarts it so its start is shown, **Download** saves the lines shown, and **Stop** closes the port. The installer's pop-up is drawn in the theme's colors.

It flashes the newest build in the server's firmware folder that has a USB image (`firmware.factory.bin`), and a 4 KB block naming the address the page was opened at. A display takes that address only when it holds none, which a USB flash ensures (it erases the stored WiFi and server). A display running this firmware (the browser asks it) is written without erasing the whole chip, so it keeps each server's key (below); any other display, a blank one or one running other firmware, is erased whole. The page says so when the folder holds no USB image, or when it was opened over plain http (a display takes only an https address). If your sign-in ends while the installer is open, the install stops before anything is erased or written and says so: reload the page, sign in again and start over.

### A display's page

The **Displays** tab lists each display; its name opens `/admin/devices/<id>`, a page of cards:

- **Status and health**: model (the page's subtitle), MAC address, firmware, when it was last heard from, WiFi signal (strong, fair or weak), battery (its voltage; under it, whether it is on USB or battery, and charging), how long it has been up, when it was claimed.
- **Configuration**: its name, theme, clock (and whether it flips), brightness and night hours. The pencil opens its edit page (`/admin/devices/<id>/edit`): its name; the playlist it shows (or the standard screens); day and night brightness and when night starts and ends (a brightness of 0 turns the screen off, and a touch lights it for 30 s); what it does at night (**At night**: dim to the night level, turn off, show the clock, or show the clock in red; a tap on that clock opens the screens at the day brightness, and the clock is back 5 minutes after the last touch); its scheme (Dark or Light) and theme pack, picked from swatches drawn in each pack's own colors for the scheme chosen, as the web's Display settings show them; its clock (12-hour with AM/PM, the default, or 24-hour); whether its clock's digits flip like a vintage split-flap clock when the time changes, its hour always two digits, 03:24 AM (**Flip clock**, off by default); whether its firmware updates over WiFi. **Save** stores them, and the display reads them at its next data read (within a minute at the standard read times, 10 to 60 seconds a screen). A save writes only what you changed on the page: a setting changed elsewhere since you opened it (in another tab, or its brightness and theme on the display's own gear panel) is kept, unless you changed that same setting.
- **Playlist**: the screens it shows, in order, each with how long it stays up. The last screen the display reported is marked **Current**, with when it reported it (a display reports with each config read, every five minutes while it is on); one its playlist no longer holds is listed below the others, marked Current, until the display's next config read. Firmware that predates per-screen show times shows every screen for the default and reports no Current screen.
- **Actions**, one card at the foot of the page, a row each. **New key** and **Delete display** cannot be undone: the first press turns the button solid and reads **Press again to confirm**, and a second press within 4 seconds does it (Escape, or waiting, puts it back).
  - **Turn off / Turn on** (a claimed display): turned off, it shows a message and reads no usage.
  - **New key**: the key the display holds stops working. It registers again and shows a claim code; claim it, and it comes back on the same settings. Use it when a display's key may have leaked.
  - **Delete display**: removes it and its reports. A display still switched on registers again as a new, unclaimed one.
- **Reports, the last hour**: each report the display sent, newest first: the screen it was on, its WiFi signal, free memory, how long it had been up, and each error it reported, by what the error says.

### Playlists

The **Playlists** tab (`/admin/playlists`) lists every playlist with the number of screens it holds and the displays showing it. A playlist is the screens a display turns through, and any number of displays can show one: change it once and each of them reads it at its next data read. **New playlist** starts from the standard screens. On a playlist's page:

- its name (1 to 64 characters, at least one of them visible, no two playlists' names reading the same) and its default show time (30 s for a new playlist; 0: a screen stays until you swipe) and **Countdown line** (on by default: a thin line along the display's bottom edge fills over each screen's show time);
- its screens, in the order they turn: add one from the list under them, move it up or down (or drag it), remove it; give each the seconds it stays up (Shows; blank: the default show time, which the empty box names) and how often it reads fresh numbers while up (Data refresh) (1 to 3600 s; blank: the screen's own default). A show time applies to each of a page's screens: Overview and Today have 2, Trends 3;
- **Delete playlist** (in its Actions card; press again to confirm): only once no display shows it; pick another playlist for those displays first.

A display with no playlist shows the standard screens: Overview, Sessions, Requests, Breakdown, Hosts, Today and Trends, each at its default. A server with no InfluxDB configured (`INFLUX__URL`), or no host named (`METRIC_HOSTS`), has no host figures: it leaves Hosts out of the standard screens, out of every playlist a display reads, and out of the screens a playlist can add. A playlist that already holds Hosts keeps it: its page shows the row in its place, with its times and a line saying why it is not shown, and displays show it again once the server has host figures. A playlist can't be named "Standard screens".

### Reflashing a display

- **USB with a factory image** (`.factory.bin`, what the install page flashes) wipes the display's stored WiFi and server. Each server's id, key and claim are kept in a partition of their own (`lxkeys`), which the install page leaves alone on a display already running this firmware: on a server it was claimed on before (moved to another server and back, say) the display shows usage again with no claim. On a server it has never been claimed on, or when its kept partition is empty (a whole-chip erase, or a display whose partition table has no `lxkeys` yet), it registers and shows a claim code: claim it (above). A factory reset (the button held 8 s) forgets every server's key.
- **Over the network** (`.ota.bin`) keeps them: the server updates a display itself (below).

### Components (page)

`/admin/components` (the **Components** tab, for developers: a server with `ENVIRONMENT=production` has no such tab or page) draws every macro the pages are built from, in your theme: the fleet's buttons, fields, tables and badges, and Today's and Trends' own pieces. It is where to look before adding a control to a page.

### Firmware (page)

`/admin/firmware` (the **Firmware** tab) lists the versions in the server's firmware folder, with the size of an update and of a full install, and, for each display, what it runs and whether it is up to date or being updated. The newest build is the one offered: an `active` display with auto-update on that runs another build gets it when it next checks in (its config read, within five minutes; the page says **Updating: offered when it next checks in**), installs it, and restarts on it; a build that fails to boot rolls back, and so does one that has not reached the server ten minutes after it starts, which the display tries once more. A download that fails is tried again when the display next checks in; after three in a row it waits an hour, then six, then a day between tries, the top of its screen says when it tries next, and the **Reports** on the display's page show a failure of the last hour with where it stopped. Another build offered is tried at once. A display on a build older than `2026.12.2+5a73c9f` is never updated over WiFi (it keeps no server address of its own, so the published build would leave it with none): the page says to reinstall it from the USB page.

There is nothing to upload: each release's image carries that release's firmware, so upgrading the server is what offers it.

## The store

### Database (page)

`/admin/database` (the **Database** tab) shows the usage store's health, read only:

- **The figures:** its size on disk (the large one), what the last 14 days added on disk and the average a settled day adds, and the connections in use against the most it takes. The schema's revision is under the title.
- **Growth:** what each of the last 14 days added on disk, as a chart (metric points and events stacked) and a table with the rows. A day's bytes are its share of each table's chunks: a chunk's size on disk (compressed, once it is) is shared among the days it holds by their rows, so they are close, not exact, and a day's share shrinks once its chunk is compressed.
- **Tables:** `claude_metric`, `claude_event` and the daily rollup `claude_event_daily`, each with its size, its approximate rows, how many of its chunks are compressed and how much compression saves (a chunk is compressed a day after it ends), when its first chunk starts, and its newest point in the last day. A database without the rollup says so at the top of the page.
- **Jobs:** TimescaleDB's policies (compression of each hypertable, the 30-day retention of raw events, the rollup's hourly refresh), each with how often it runs, how its last run ended (a failed run is red), its last success, its next run and its failures.
