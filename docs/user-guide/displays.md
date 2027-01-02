# Desk display

luxtokens can drive a **Seeed reTerminal D1001**, a 1280 × 800 touch screen for your desk that shows the same figures as the pages. It is optional, and you can have as many as you like.

![The display turning through its screens, from today's spend to the red flip clock](../images/display/reel.webp)

The pictures here are the display's own drawing, taken from its simulator, with made-up usage.

## What to get

- One Seeed reTerminal D1001. Nothing else is needed: the screen, WiFi and battery are built in.
- A USB-C cable that carries data, for the first install.
- A computer with Chrome or Edge, for the same.

## Set one up

You need your server at its `https://` address.

1. In **Admin → USB**, plug the display in and press **Install firmware**. The browser flashes it and asks for its WiFi.
1. The display shows a six-character code and a QR code. Scan it, or type the code in **Admin → Claim**.
1. Give it a name. It shows your figures within 15 seconds.

[Installing a display](../ADMIN.md#installing-a-display-over-usb-page) and [Claiming a display](../ADMIN.md#claiming-a-display-page) have every detail.

The display must trust the server's certificate, so use one from a public authority.

## The screens

A display turns through a **playlist** of screens. The standard ones:

| Screen    | Shows                                                  |
| --------- | ------------------------------------------------------ |
| Overview  | today, week and month, and spend over the last 6 hours |
| Sessions  | what is active now, with each agent's context          |
| Requests  | the latest requests                                    |
| Breakdown | today's spend by repo, host, model and more            |
| Hosts     | processor and memory of the pinned servers             |
| Today     | cache, speed, tools and code                           |
| Trends    | spend over a range, by hour of the week and by day     |

You can add **Insights**, **Clock**, and three with large figures for reading across a room: **Spend chart**, **Now** and **Month**. Playlists are made in [Admin](../ADMIN.md#playlists).

### Overview

Today, this week and this month, over the last 6 hours of spend by model.

![Overview](../images/display/overview.webp)

### Sessions

What is running now. A line that drops is an agent whose context was compacted.

![Sessions](../images/display/sessions.webp)

### Breakdown

Where today's money went, by whichever kind you tap.

![Breakdown](../images/display/breakdown.webp)

### Trends

The last 30 days, then the hours of the week you work in.

![Trends, spend per day](../images/display/trends.webp)

![Trends, spend by hour of the week](../images/display/when.webp)

### Hosts

The servers you [pinned](servers.md#pin-a-server), nine at most. A machine that has sent nothing for 15 minutes says **off**, and its chart is blank for the time it was off.

![Hosts, processor and memory of each machine](../images/display/hosts.webp)

### Insights

![Insights, with the slow hooks and failing tools in red](../images/display/insights.webp)

### For across the room

![Spend chart](../images/display/spark.webp)

![Now](../images/display/now.webp)

![Month](../images/display/month.webp)

## Themes

The same 15 themes as the pages, each dark and light. A display keeps its own.

![The spend ring in all 15 themes, dark and light](../images/display/themes.webp)

## Use it by touch

- **Swipe** left or right to change screen.
- **Touch** anywhere to keep the current screen up for another minute.
- **Pause**, top right, stops the turning until you press it again.
- **Tap a row** in a list to see it in full.
- **Buttons** on Breakdown, Hosts and Trends change what they show, as on the pages.
- **The gear**, top right, sets this display's brightness and theme, opens its WiFi form, and lists its recent errors.

The dots at the bottom are the playlist's screens. The thin line under them fills until the next one.

## At night

Each display has its own night hours. In them it can dim, turn off, or show only a clock, in your theme or in dim red. A dark display lights for 30 seconds when touched. Tap the clock to see your figures at the day brightness: the clock comes back 5 minutes after your last touch. Set this on the display's page in [Admin](../ADMIN.md#a-displays-page).

![The night clock in dim red](../images/display/clock-red.webp)

By day, Clock can be a screen like any other:

![The flip clock](../images/display/clock.webp)

## The button

| Press               | Does                                                                  |
| ------------------- | --------------------------------------------------------------------- |
| short               | reads fresh figures                                                   |
| hold 2 to 8 seconds | restarts it when you let go (the light turns amber)                   |
| hold over 8 seconds | **erases it**: WiFi, server and claim are gone (the light blinks red) |

After an erase it has no server. Install it again from **Admin → USB**.

## Updates

A display with automatic updates on takes the server's firmware by itself, usually within minutes of an upgrade. If the new firmware does not start or cannot reach the server within 10 minutes, it goes back to the one it had.

## When something is wrong

| It shows                   | Do                                                                       |
| -------------------------- | ------------------------------------------------------------------------ |
| Setup                      | it has no WiFi: join the network it names, or set the WiFi on its screen |
| WiFi not found, or refused | check the network is up, or enter the password again                     |
| Reconnecting               | the server does not answer: open the pages to see whether it is up       |
| A claim code               | claim it; this also follows an erase or **New key**                      |
| Low battery                | plug it in                                                               |

**Admin → USB → Logs** shows what a connected display is saying, without reinstalling it. Its page in Admin lists the reports it sent in the last hour, with any errors.
