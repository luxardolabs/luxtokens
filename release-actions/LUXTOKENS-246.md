Check before deploying: a server does not start on this release when `DATABASE__URL` holds more than one raw `@` (write any but the one before the host as `%40`), when `OTLP__RATE_LIMIT` is not a rate such as `1200/minute`, or when `DEFAULT_TIMEZONE` is `localtime`. Every other value is unaffected.

After deploying: run `scripts/claude_telemetry.py set` once more on each machine that sends usage. It switches off a telemetry headers helper, which would otherwise replace the token. A machine left as it is goes on sending as before.

Heads-up: an alert about slow hooks that is snoozed in a browser shows once more after the update.
