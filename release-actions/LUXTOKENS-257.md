# LUXTOKENS-257: production's off-site backup starts

Production runs a second container, `luxtokens_backup`, from its own image `luxtokens-backup`, at the release's tag. Until its settings are filled in, every round fails and the container turns unhealthy; the app is not affected.

1. **Before the deploy,** on the deploying machine, add to `.env.prod` (names in `.env.example`, "The off-site backup"): the five lines of infra's file for the bucket, moved as they are; `BACKUP_AGE_RECIPIENT`, the owner's public age key; `BACKUP_SIGNING_KEY`, from `openssl rand -hex 32`; `BACKUP_HEARTBEAT_URL`, from infra; and `BACKUP_INTERVAL`, the interval the owner chose. Print none of them.
1. **Deploy** as usual: `PROD_PROFILES` starts the new service. The same release's migration 021 makes TimescaleDB compress a week or two of usage straight away. Until that run ends, pages can take half a minute and a late export into those weeks waits: on dev it took under 6 minutes. **Admin → Database** shows the compression job's last run. Let it end before judging the pages or the first backup.
1. **After it,** `docker logs luxtokens_backup` on the node: expect `sent s3://…` and `restores, every table to the row` within the first round.
1. **The first full drill:** docs/HOSTING.md, "Off-site backup". The owner opens the copy on their own computer.
1. **The owner** copies the bucket's key pair and the signing key into their password manager.
