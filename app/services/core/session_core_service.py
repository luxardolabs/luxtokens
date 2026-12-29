# luxarch:session-layer asset v4 - DO NOT edit this marker line; it is how repo.emitted_assets_current knows your copy is current. Re-emit with `luxarch --emit session-layer`.
"""How a fleet app signs a person in, keeps them signed in, and signs them out.

`luxarch --emit session-layer`. Drop this in at `app/services/core/session_core_service.py`. The
standard it implements is `luxarch --doc FLEET-AUTH-SESSION-STANDARD` (§2, §6, §7); the accounts
it signs in are the admin bootstrap's (`luxarch --emit admin-bootstrap`, the set it is built on).
Read both first. It is guarded by `fw.session_layer_canonical`.

## The set (emit all of them; each carries its own marker)

| emit                          | lands at                                             | layer  |
| ----------------------------- | ---------------------------------------------------- | ------ |
| `session-layer`               | `app/services/core/session_core_service.py` (this)   | core   |
| `session-layer-crud`          | `app/crud/session_crud.py`                           | crud   |
| `session-layer-view`          | `app/services/views/session_view_service.py`         | view   |
| `session-layer-router`        | `app/web/routers/session_router.py`                  | router |
| `session-layer-gate`          | `app/web/session_gate.py`                            | gate   |
| `session-layer-secret`        | `app/core/session_secret.py`                         | config |
| `session-layer-login-form`    | `app/templates/web/partials/session_login_form.html` | markup |
| `session-layer-password-form` | `app/templates/web/partials/session_password_form.html` | markup |
| `session-layer-test`          | `tests/test_session_layer.py`                        | tests  |

The admin bootstrap set (all six), `same-origin` (`app/core/same_origin.py`), `trusted-host`
(`app/core/trusted_host.py`) and `safe-redirect` (`app/core/safe_redirect.py`) are emitted too:
the set imports them at those paths.

Wiring, in code you own:

- the settings class declares `SECRET_KEY: SecretKey` (from `app.core.session_secret`) with no
  default, by that name (the core reads `settings.SECRET_KEY` as fixed text: an app whose setting
  is named otherwise renames it), and the app's name (`APP_NAME`, or the field `_app_name` points
  at), which binds the key;
- the app that installs the gate includes `session_router.router` (and
  `admin_bootstrap_router.router`), and no other app or router includes it;
- the gate is the last middleware added to that app but for the cross-site and host guards, which
  run before it: `app.add_middleware(SessionGateMiddleware)`, then
  `app.add_middleware(SameOriginMiddleware, allowed_hosts=settings.ALLOWED_HOSTS)` and
  `app.add_middleware(AllowedHostsMiddleware, ...)`. Any other middleware is added before the gate,
  so it runs inside it; the gate refuses to start on an app where anything else runs first;
- the gate's two EDIT THIS lists name what is public; everything else needs a session;
- `[csrf].session_cookies = ["__Host-session"]` in `.luxarch.toml`, and the repo's tests fill the
  EDIT THIS block of `tests/test_session_layer.py`.

Delete the app's own login, logout, password-change, token and gate code in the same change.

## What it does

- **Sign-in** is the admin bootstrap core's `sign_in(..., client=)`, and only it. On the user it
  returns, a session is issued in the same request transaction: a fresh token each time (a session
  never outlives the sign-in that made it, so a planted one is replaced: OWASP session fixation).
- **A session** is a token signed with HMAC-SHA256 under a key derived from `SECRET_KEY`. It
  carries the user's primary key, when it was issued (`iat`), when it was last used (`act`), an
  HMAC of the user's password hash when it was issued (`crd`, Django's session auth hash), and the
  user's `sessions_valid_after` when it was issued (`cut`, null for none). A token without one of
  them, or of another version, is nobody's.
  It is refused once `SESSION_MAX_SECONDS` have passed since `iat` (the absolute maximum, §2.4:
  8 hours) or `SESSION_IDLE_SECONDS` since `act` (the idle timeout: 30 minutes). An app may make
  either shorter in its EDIT THIS settings (`SHORTER_MAX_SECONDS`, `SHORTER_IDLE_SECONDS`), never
  longer: a longer one stops the app when it starts. A token in use more than
  `SESSION_TOUCH_SECONDS` after `act` is re-signed with `act` moved on and the same `iat`.
- **Every request** that is not public is checked against the database: the user exists, may sign
  in (`is_active`, the bootstrap crud's `may_sign_in`), still has the password hash the token was
  issued on (so a password set ends every other session, and a new row that reuses a deleted
  user's primary key is not that user), and still has the `sessions_valid_after` the token carries
  (§2.1). A user on a seeded or reset password reaches only the change form
  and logout (the bootstrap view's `forced_change_redirect`).
- **Logout** moves `sessions_valid_after` (every session of the user ends, on every device), then
  the router clears the cookie.
- **A password change** re-verifies the current password under the bootstrap's lockout
  (`change_password`; `CurrentPasswordLockedError` answered as its own refusal, never as a wrong
  password), ends every session (§2.5), and issues this session again.

A session's age is counted on the app's clock, from its sign-in. Its revocation is no comparison of
times: the cut-off it carries is the account's or it is not, so a clock that ran ahead, runs behind or
stands still when a cut-off is stamped ends every earlier session and no later one. A session signed
while the clock ran more than five minutes ahead is refused once the clock is right, and the first
request that shows it ends the account's sessions, itself included. A copy nobody shows before its
date opens on that date, for what its idle and maximum time leave.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from dataclasses import dataclass, replace

from sqlalchemy.ext.asyncio import AsyncSession

# isort: split
# The set's own modules and the admin bootstrap's, at the paths the table above gives: fixed text.
from app.core.session_secret import strong_secret_key
from app.crud import admin_bootstrap_crud, session_crud
from app.services.core.admin_bootstrap_core_service import (
    LOGIN_KIND,
    AdminBootstrapCoreService,
)

# isort: split
# --- EDIT THIS: where the settings live (fleet home shown). They declare `SECRET_KEY: SecretKey`
# with no default: the key is read below by that name, as fixed text.
from app.core.config import settings


# --- EDIT THIS: the setting that names this app, required and non-empty. The signing key is bound
# to it, so a session another app signs with the same SECRET_KEY is never one of this app's.
def _app_name() -> str:
    name: str = settings.APP_NAME
    return name


# The longest a session lasts: the absolute maximum from sign-in, whatever its use
# (FLEET-AUTH-SESSION-STANDARD §2.4), and the idle timeout, at the top of OWASP's Session Management
# cheat sheet's ranges for a working day's use (4 to 8 hours absolute, 15 to 30 minutes idle).
# ASVS 5.0.0 7.3.2 asks for an absolute maximum and gives no figure. Fleet choice: the top of
# OWASP's 4 to 8 hours.
_LONGEST_MAX_SECONDS = 8 * 3600
# ASVS 5.0.0 7.3.1 asks for an idle timeout and gives no figure. Fleet choice: the top of
# OWASP's 15 to 30 minutes.
_LONGEST_IDLE_SECONDS = 30 * 60

# --- EDIT THIS: a limit of your own, shorter than the set's, in seconds ("" keeps the set's 8 hours and
# 30 minutes unused). The set's are a ceiling: an app whose limits were shorter before it took up this
# layer keeps them here. A longer one stops the app when it starts, and fw.session_layer_canonical reds it.
SHORTER_MAX_SECONDS = ""
SHORTER_IDLE_SECONDS = ""

# A session in use is re-signed with its last-use time moved on at most this often. Fleet choice: a
# page of twenty requests is one re-sign; the idle limit only ever comes this much early.
SESSION_TOUCH_SECONDS = 60


def _shorter(name: str, text: str, limit: int) -> int:
    """The app's own limit when it gives one, else the set's; ValueError at import for one that is
    longer than the set's, or not whole seconds of at least two re-sign intervals."""
    if not text:
        return limit
    if not text.isdecimal() or int(text) < SESSION_TOUCH_SECONDS * 2:
        raise ValueError(
            f"{name} is {text!r}: give whole seconds, at least {SESSION_TOUCH_SECONDS * 2}"
        )
    if int(text) > limit:
        raise ValueError(f"{name} is {text}, longer than the session layer's {limit}")
    return int(text)


# The limits every session is held to: the set's, or the app's own shorter ones.
SESSION_MAX_SECONDS = _shorter(
    "SHORTER_MAX_SECONDS", SHORTER_MAX_SECONDS, _LONGEST_MAX_SECONDS
)
SESSION_IDLE_SECONDS = _shorter(
    "SHORTER_IDLE_SECONDS", SHORTER_IDLE_SECONDS, _LONGEST_IDLE_SECONDS
)
# A token issued this far in the future of this process's clock is refused (another worker's clock).
# Fleet choice: five minutes covers the drift of clocks kept by NTP on one network.
_FUTURE_SKEW_SECONDS = 300
# The longest token read. Fleet choice: the token's shape is at most 944 characters.
_MAX_TOKEN_LENGTH = 1024
_TOKEN_SHAPE = re.compile(r"[A-Za-z0-9_-]{1,900}\.[A-Za-z0-9_-]{43}")
_VERSION = 2


def _named(name: str) -> str:
    """The app's name, or ValueError at import when it is empty or only whitespace."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError(
            "the session layer needs the app's name (`_app_name`): it is empty"
        )
    return name.strip()


# The signing key, checked when this module is imported: a weak SECRET_KEY or an empty app name stops
# the app starting, whatever type the setting declares. Derived for this app's sessions alone, so a
# value the app signs with the same SECRET_KEY elsewhere, or another app's session, is never one.
_KEY = hmac.new(
    strong_secret_key(settings.SECRET_KEY).encode("utf-8"),
    b"luxarch session-layer v1|" + _named(_app_name()).encode("utf-8"),
    hashlib.sha256,
).digest()


@dataclass(frozen=True)
class IssuedSession:
    """A session just issued: the cookie's value, whose it is, and the admin-bootstrap device
    cookie to set (None when device cookies are off)."""

    token: str
    login: str
    device_cookie: str | None = None


@dataclass(frozen=True)
class CurrentSession:
    """A request's session, checked: whose it is, a re-signed token to set, or "", and the whole
    seconds the session has left (`SESSION_MAX_SECONDS` after its `iat`), the re-signed cookie's
    Max-Age."""

    subject: str
    login: str
    refreshed: str
    seconds_left: int = 0


@dataclass(frozen=True)
class _Claims:
    subject: str
    issued_at: float
    active_at: float
    credential: (
        str  # `_credential` of the user's password hash when the session was issued
    )
    cut_off: float | None  # the user's `sessions_valid_after` when it was issued


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _signature(body: str) -> str:
    return _b64(hmac.new(_KEY, body.encode("ascii"), hashlib.sha256).digest())


def _credential(user: session_crud.UserRow) -> str:
    """An HMAC, under the session key, of the user's current password hash: the session auth hash
    Django's `AbstractBaseUser.get_session_auth_hash` keeps. A session carries the one its user had
    when it was issued, and is honoured only while the row it names still has it: a password set
    (a change, a reset) ends every other session by itself, and a row that reuses a deleted user's
    primary key (SQLite hands the highest freed id to the next row) holds another hash, so the
    departed user's cookie names nobody."""
    stored = admin_bootstrap_crud.password_hash_of(user)
    return _b64(
        hmac.new(_KEY, b"credential|" + stored.encode("utf-8"), hashlib.sha256).digest()
    )


def _sign(claims: _Claims) -> str:
    body = _b64(
        json.dumps(
            {
                "v": _VERSION,
                "sub": claims.subject,
                "iat": claims.issued_at,
                "act": claims.active_at,
                "crd": claims.credential,
                "cut": claims.cut_off,
            },
            separators=(",", ":"),
        ).encode("utf-8")
    )
    return f"{body}.{_signature(body)}"


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _signed(token: str) -> _Claims | None:
    """The claims of a token this layer signed, whatever its times, else None. Never raises: any token
    a client can send is an unauthenticated request."""
    if len(token) > _MAX_TOKEN_LENGTH or not _TOKEN_SHAPE.fullmatch(token):
        return None
    body, signature = token.split(".")
    if not hmac.compare_digest(signature, _signature(body)):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except ValueError:  # bad base64, UTF-8 or JSON: each raises a ValueError
        return None
    if not isinstance(data, dict) or data.get("v") != _VERSION:
        return None
    subject = data.get("sub")
    issued_at = _number(data.get("iat"))
    active_at = _number(data.get("act"))
    credential = data.get("crd")
    if not isinstance(subject, str) or issued_at is None or active_at is None:
        return None
    if not isinstance(credential, str) or "cut" not in data:
        return None
    cut_off = _number(data["cut"])
    if cut_off is None and data["cut"] is not None:
        return None
    if issued_at > active_at:
        return None
    return _Claims(subject, issued_at, active_at, credential, cut_off)


def _dated_ahead(claims: _Claims, now: float) -> bool:
    """Whether this process's clock has not reached the session: the clock that dated it ran ahead."""
    return claims.active_at > now + _FUTURE_SKEW_SECONDS


def _claims(token: str, now: float) -> _Claims | None:
    """The claims of a token this layer signed and that has not expired, else None."""
    claims = _signed(token)
    if (
        claims is None
        or _dated_ahead(claims, now)
        or now - claims.issued_at >= SESSION_MAX_SECONDS
        or now - claims.active_at >= SESSION_IDLE_SECONDS
    ):
        return None
    return claims


def _issue(user: session_crud.UserRow) -> str:
    """A new session for `user`, a row read under its lock: issued now, and bound to its current
    password hash (`_credential`) and its current `sessions_valid_after`."""
    now = time.time()
    return _sign(
        _Claims(
            session_crud.identity_text(user),
            now,
            now,
            _credential(user),
            session_crud.sessions_valid_after_of(user),
        )
    )


def _honoured(claims: _Claims, user: session_crud.UserRow) -> bool:
    """Whether `user`, as just read, may sign in, still has the password hash the session was issued
    on, and has had no cut-off since: its `sessions_valid_after` is the one the session carries. Which
    of the two is later is not asked: they may be stamps of clocks that disagree."""
    if not admin_bootstrap_crud.may_sign_in(user):
        return False
    if not hmac.compare_digest(claims.credential, _credential(user)):
        return False
    cut_off: float | None = session_crud.sessions_valid_after_of(user)
    return claims.cut_off == cut_off


class SessionCoreService:
    """Sign-in, the per-request check, logout and the password change. Transport-agnostic: the view
    and the gate call these with the request's session; none of them opens a transaction here."""

    async def sign_in(
        self,
        db: AsyncSession,
        login: str,
        password: str,
        *,
        client: str,
        device: str | None,
    ) -> IssuedSession | None:
        """A new session for the user whose `login` and `password` match, or None. The admin
        bootstrap's `sign_in` checks the password and returns the user on the row it locked; the
        session is issued on that row, in this transaction (FLEET-AUTH-SESSION-STANDARD §1.2).
        `device` is the request's admin-bootstrap device cookie (None when it has none), and the
        session carries the new one to set."""
        user = await AdminBootstrapCoreService().sign_in(
            db, login, password, client=client, device=device
        )
        if user is None:
            return None
        token = _issue(user)
        return IssuedSession(
            token,
            session_crud.login_of(user, LOGIN_KIND),
            AdminBootstrapCoreService().device_cookie(user),
        )

    async def current(self, db: AsyncSession, token: str) -> CurrentSession | None:
        """The session `token` holds, if it is still honoured: signed here, within its maximum and
        idle time, naming a user who exists and may sign in, whose password hash is still the one
        it was issued on, and whose `sessions_valid_after` is the one it carries. None otherwise. One
        that is refused only because it is dated ahead of this clock is ended (`_end_dated_ahead`)."""
        now = time.time()
        claims = _claims(token, now)
        if claims is None:
            await self._end_dated_ahead(db, token, now)
            return None
        user = await session_crud.get_unlocked(db, claims.subject)
        if user is None or not _honoured(claims, user):
            return None
        refreshed = ""
        if now - claims.active_at >= SESSION_TOUCH_SECONDS:
            refreshed = _sign(replace(claims, active_at=now))
        login = session_crud.login_of(user, LOGIN_KIND)
        left = max(0, int(SESSION_MAX_SECONDS - (now - claims.issued_at)))
        return CurrentSession(claims.subject, login, refreshed, left)

    @staticmethod
    async def _end_dated_ahead(db: AsyncSession, token: str, now: float) -> None:
        """End the account's sessions when `token` is one of them, but for its time: signed while a clock
        ran ahead, it is refused now and would open on its date. Nothing tells it from the account's
        other sessions, so they end with it; it then carries a cut-off the row no longer holds, and
        shown again it ends nothing. The row is locked only for a token that would do so."""
        claims = _signed(token)
        if claims is None or not _dated_ahead(claims, now):
            return
        user = await session_crud.get_unlocked(db, claims.subject)
        if user is None or not _honoured(claims, user):
            return
        locked = await session_crud.get_for_update(db, claims.subject)
        if locked is not None and _honoured(claims, locked):
            await session_crud.end_sessions(db, locked)

    async def current_locked(
        self, db: AsyncSession, token: str
    ) -> CurrentSession | None:
        """`current`, on the user's row read fresh and locked until this transaction ends: for a step
        that makes another credential of the account (an API token). A password set takes the same lock,
        so one in progress commits first and its end of this session is seen here, and one that comes
        later waits, then ends the credential this transaction made (§2.5)."""
        claims = _claims(token, time.time())
        if claims is None:
            return None
        user = await session_crud.get_for_update(db, claims.subject)
        # the lock can be waited for: the limits are asked again, as of now
        if (
            user is None
            or _claims(token, time.time()) is None
            or not _honoured(claims, user)
        ):
            return None
        return CurrentSession(
            claims.subject, session_crud.login_of(user, LOGIN_KIND), ""
        )

    async def sign_out(self, db: AsyncSession, subject: str) -> None:
        """End every session the user holds, on every device (§2.1)."""
        user = await session_crud.get_for_update(db, subject)
        if user is not None:
            await session_crud.end_sessions(db, user)

    async def change_password(
        self, db: AsyncSession, subject: str, current_password: str, new_password: str
    ) -> IssuedSession:
        """The signed-in user's own change, then this session again: every other one has ended
        (§2.5), and a new admin-bootstrap device cookie for this browser, since the change revoked
        every device cookie of the account. Raises the bootstrap's `CurrentPasswordLockedError`
        (refused unchecked), `CurrentPasswordError`, `PasswordPolicyError` and `UnknownUserError`,
        all before anything is written."""
        user = await session_crud.get_unlocked(db, subject)
        if user is None:
            raise LookupError(subject)
        await AdminBootstrapCoreService().change_password(
            db, session_crud.login_of(user, LOGIN_KIND), current_password, new_password
        )
        locked = await session_crud.get_for_update(db, subject)
        if locked is None:
            raise LookupError(subject)
        await session_crud.end_sessions(db, locked)
        return IssuedSession(
            _issue(locked),
            session_crud.login_of(locked, LOGIN_KIND),
            AdminBootstrapCoreService().device_cookie(locked),
        )
