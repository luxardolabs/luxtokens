Check before deploying: `compose.yml` sets the app's `DATABASE__URL`, from `POSTGRES_PASSWORD`, and `FORWARDED_ALLOW_IPS`, and the ones in `.env` are not read. A server whose proxy is not at `172.30.1.2` on `prod-edge`, or whose database password holds any character but letters, digits, `-`, `_`, `.` and `~`, needs the step in [Upgrades and backup](docs/deployment/upgrading.md) first. Another Docker network on `172.28.57.0/24` has to go, or `luxtokens_front` gets another range.

On the machine that deploys: `Makefile.local` sets `PROD_DOMAIN`, the domain after `https://luxtokens.`; `PROD_URL` there is not read.

Heads-up: everyone signed in goes to the sign-in page once after the update.
