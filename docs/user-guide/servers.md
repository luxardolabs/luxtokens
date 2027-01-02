# Servers

Every server on one page: how busy it is, what Claude Code spent on it today, and whether Today shows it.

The page needs an InfluxDB with each server's processor and memory ([setup](../deployment/installation.md#host-cpu-and-memory-optional)). Without one there is no Servers tab. It refreshes itself every 30 seconds.

## The list

| Column    | Shows                                                                                                           |
| --------- | --------------------------------------------------------------------------------------------------------------- |
| processor | how much is in use now; **off** once the server has sent nothing for 15 minutes                                 |
| memory    | how much is in use now                                                                                          |
| today     | what Claude Code spent on it since midnight                                                                     |
| reported  | **now**, or how long ago it last sent a figure; **over 6h** when it sent none in the time frame you are viewing |
| last 6h   | its processor over the time frame                                                                               |
| on Today  | whether it is pinned                                                                                            |

Click a column's name to sort by it. **Find a server** keeps the ones whose name holds what you type. The time frame, 1 to 24 hours, sets how far back the charts reach.

Click a server's name to open its full charts, with its core count, memory size and swap. Click it again to close them. The page's address holds your choices, so a view can be bookmarked.

## Pin a server

**Pin** shows a server on [Today](today.md#servers) and on the [desk display's](displays.md#hosts) Hosts screen. Press it again to take the server off. Pins belong to the luxtokens server, so every browser and display shows the same ones.

A server you add to `METRIC_HOSTS` later starts unpinned. Spend always counts every server: a pin only chooses whose processor and memory are drawn.
