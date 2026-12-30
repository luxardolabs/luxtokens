# LUXTOKENS-257: production's off-site backup starts

Production runs a second container, `luxtokens_backup`, from its own image `luxtokens-backup`, at the release's tag. Until its settings are filled in and a first copy has left, it is unhealthy, and `make prod-deploy` counts that as a failed deploy.

1. **Before the deploy,** on the deploying machine, add to `.env.prod` (names in `.env.example`, "The off-site backup"): the six lines of infra's file, moved as they are (the bucket's five and `BACKUP_HEARTBEAT_URL`); `BACKUP_AGE_RECIPIENT`, the owner's public age key; `BACKUP_SIGNING_KEY`, from `openssl rand -hex 32`; and `BACKUP_INTERVAL`, the interval the owner chose. Print none of them.
1. **Deploy the app alone,** `make prod-deploy PROD_PROFILES=prod`: a first copy takes longer than the deploy waits. The same release's migration 021 makes TimescaleDB compress a week or two of usage straight away. Until that run ends, pages can take half a minute and a late export into those weeks waits: on dev it took under 6 minutes. **Admin → Database** shows the compression job's last run.
1. **Start the backup** once that run has ended: on the node, in `PROD_DIR`, `docker compose --profile prod --profile backup up -d backup`. `docker logs luxtokens_backup` then shows `sent s3://…` and `restores, every table to the row` in the first round.
1. **Tell infra it has started, and its interval,** on LUXTOKENS-268: the monitor's deadline is 31 days until infra sets the real one, and a missed copy raises no alert before that.
1. **The first full drill:** docs/HOSTING.md, "Off-site backup". The owner opens the copy on their own computer.
1. **The owner** copies the bucket's key pair and the signing key into their password manager.
1. **The public copy:** `make release-public` makes a new package, `ghcr.io/luxardolabs/luxtokens-backup`. Check that it can be pulled with no login: a new package may start private, and its visibility is the owner's to change on GitHub.
