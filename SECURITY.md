# Security Policy

This document outlines LuxTokens' security model, what it protects and how, and the responsible disclosure policy.

______________________________________________________________________

## Reporting a Vulnerability

### Responsible Disclosure

**Please report security vulnerabilities privately**. Do NOT open public GitHub issues for security concerns.

**Contact**: reach the maintainers privately through [www.luxardolabs.com](https://www.luxardolabs.com).

**Include in your report**:

1. **Vulnerability description**: What is the security issue?
1. **Impact assessment**: What can an attacker do?
1. **Steps to reproduce**: Detailed reproduction steps
1. **Proof of concept**: Code, screenshots, or video
1. **Suggested fix**: If you have a proposed solution (optional)

### Response

LuxTokens is open source and maintained on a best-effort basis — there's no guaranteed response SLA. Reports are acknowledged and triaged as soon as the maintainers can, and a fix is released and disclosed once one is available.

______________________________________________________________________

## Supported Versions

LuxTokens is released with calendar versions (`YYYY.MM.N`). Only the latest release receives fixes; upgrade to it to get one.

______________________________________________________________________

## Security Model

### Designed For

- ✅ Self-hosted deployments: one person or one small team watching its own Claude Code usage
- ✅ Trusted networks, or behind your own HTTPS reverse proxy
- ✅ One administrator account

### NOT Designed For

- ❌ Multi-tenant SaaS
- ❌ Untrusted users signing in
- ❌ Serving plain HTTP beyond localhost

______________________________________________________________________

## What Is Protected, and How

### 1. Signing In

- One administrator account. Its password is hashed with argon2.
- A session ends after 8 hours, or after 30 minutes with no request.
- Every page is behind the sign-in except the static files, the JSON API (which authenticates each request itself, below), the sign-in page, the first-admin setup and the health probes.
- The first administrator comes from `INITIAL_ADMIN_USERNAME` and `INITIAL_ADMIN_PASSWORD` on an empty database. With them unset, or refused (a password under 12 characters, a name that is not a username), `/setup` opens with a one-time token written to the server's log.
- `SECRET_KEY`, which signs the session cookie, is required: 32 or more generated characters, refused at start when it is weak.

### 2. The OTLP Intake

Claude Code sends its usage to `/api/v1/otlp/v1/metrics` and `/api/v1/otlp/v1/logs` with a bearer token, `OTLP__TOKEN` (required, 32 or more characters).

- A request without the token, or with a wrong one, is refused.
- The token check is rate limited per client address (`OTLP__RATE_LIMIT`, 1200 a minute by default), so the token cannot be guessed at speed.
- A request body is capped (`OTLP__MAX_BODY_BYTES`, 4 MiB by default).

### 3. Desk Displays

- A display is claimed by the administrator, with the six-character code it shows, before it is served any usage.
- Each display has its own key. The server keeps only the key's SHA-256 hash and compares it in constant time.
- A display takes only an HTTPS server address: its setup page refuses plain HTTP, so its key never crosses in clear.

### 4. Cross-Site Requests

LuxTokens does **not** use CSRF tokens. Cross-site request forgery is prevented by browser-level cookie controls and by the request's own origin:

- The session cookie is `Secure`, `HttpOnly` and `SameSite=Lax`.
- A request a browser marks as coming from another site (`Sec-Fetch-Site`, `Origin`) is refused before any route runs, which also stops a hostile page signing a visitor into another account.
- The JSON API authenticates with bearer tokens and display keys, never cookies.

**Operator responsibility:** terminate HTTPS in front of LuxTokens. The session cookie is `Secure`, so a browser does not send it over plain HTTP.

### 5. Headers and Hosts

- Content-Security-Policy: scripts, styles, images and connections from the app itself only (`script-src 'self'`; no inline script), `object-src 'none'`, `frame-ancestors 'none'`. `style-src-attr 'unsafe-inline'` allows `style=` attributes, which the charts draw with.
- `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`.
- A `Host` header outside `ALLOWED_HOSTS` (required) is refused.

### 6. Data

- **What is stored**: what Claude Code exports: token counts, cost, sessions, tools, hooks, models, repositories, host names, and the account's email and id. Prompt text is stored only if you turn on Claude Code's own prompt logging.
- **Logs**: every email address is masked in every log line, plain or URL-encoded (up to three times over), the web server's access log included.
- **InfluxDB** (optional): read with a read-only token, server-side only, for the hosts' CPU and memory. LuxTokens never writes to it.
- **The database** is reached only on the stack's own network; compose publishes no database port.

______________________________________________________________________

## Security Best Practices

### For Administrators

- ✅ Use a strong password (20+ characters)
- ✅ Deploy behind an HTTPS reverse proxy
- ✅ Restrict the server to the networks your machines and displays are on
- ✅ Generate `SECRET_KEY`, `OTLP__TOKEN` and `POSTGRES_PASSWORD` (`openssl rand -hex 32`), and keep `.env` at mode 600
- ✅ Disable a display you lose from its Admin page

### For Deployments

- ✅ Keep regular database backups (`pg_dump`)
- ✅ Keep LuxTokens updated

______________________________________________________________________

## Database Migrations

The schema is managed by Alembic. A deploy applies the migrations once, before the app starts on the new image; the app's own start never migrates. A failed migration stops the deploy, and the running app keeps running the build it ran. Test a release that ships a migration against a copy of your database before applying it to production.

______________________________________________________________________

## Contact

- **Security issues**: report privately through [www.luxardolabs.com](https://www.luxardolabs.com) — please don't open a public issue.
- **General questions**: [GitHub Discussions](https://github.com/luxardolabs/luxtokens/discussions)
