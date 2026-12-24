# One-off operator scripts

Each is run once, after or before the release that ships it, as that release's runbook says.

| Script             | What it does                                                                                                                    | Shipped in | Issue         | Re-run                                                                 |
| ------------------ | ------------------------------------------------------------------------------------------------------------------------------- | ---------- | ------------- | ---------------------------------------------------------------------- |
| `move_database.sh` | Moves the database from luxtokens' own image to the public TimescaleDB image, by dump and restore into the volume compose names | 2026.12.24 | LUXTOKENS-231 | under 1 GB in dev; refuses once the new volume exists, so it runs once |

## move_database.sh

Before the deploy of the release that ships it, for a server whose database runs on `luxtokens-timescaledb`:

```sh
DOCKER_HOST=ssh://<node> bash scripts/ops/move_database.sh check   # changes nothing
DOCKER_HOST=ssh://<node> bash scripts/ops/move_database.sh move
```

`move` stops the app, copies the data, compares both sides, removes the old database's container and leaves the app stopped for the deploy. How long depends on the disk: 1 GB took 90 seconds on one machine and 6 minutes on a busy one. If any step fails it removes the copy and starts the app again; if it cannot, it prints the commands that do. The old volume, `luxtokens_db_data`, is only read.

To go back, deploy the release before: its compose file names the old volume, and needs `TIMESCALEDB_TAG=2026.12.0` in the env file, so leave that line there until you are done. What was recorded since the move is not in the old volume. To move again after that, first remove the copy, `docker volume rm luxtokens_timescaledb`: it misses what the old database recorded meanwhile.
