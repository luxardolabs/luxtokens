Check before deploying: a server whose `OTLP__TOKEN` holds a comma, a semicolon or a percent sign does not start on this release, because Claude Code sends such a token altered. Make a new one of letters and digits (`openssl rand -hex 32`), set it on the server, and run `scripts/claude_telemetry.py set` on each machine. Every other token is unaffected.

Heads-up: each "needs a look" alert snoozed in a browser shows once more after the update.
