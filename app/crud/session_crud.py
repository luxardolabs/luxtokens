# luxarch:session-layer-crud asset v2 - DO NOT edit this marker line; it is how repo.emitted_assets_current knows your copy is current. Re-emit with `luxarch --emit session-layer-crud`.
"""The user-table half of the session layer. `luxarch --emit session-layer-crud`.

Drop this in at `app/crud/session_crud.py`. With the admin bootstrap's crud it is the only module of
the session layer that knows your user model; the session core (`luxarch --emit session-layer`)
calls these functions and never touches a column. The standard is
`luxarch --doc FLEET-AUTH-SESSION-STANDARD` §2.

A session names its user by the model's primary key, as text. The key column's own type turns it
back (an integer or a UUID key alike), so neither needs an edit; a model whose primary key has more
than one column cannot be named by one value and refuses loudly. The login a session shows is the
column the admin bootstrap core's `LOGIN_KIND` names, read here as fixed text: the user model's
import is the one region.

Revocation is the user's `sessions_valid_after` (§2.1): a session carries the one it was issued under,
and is refused on its next request once the row holds another. It is moved here after the user's row
lock is held, the order of the admin bootstrap crud's `_end_sessions`, so a sign-in that committed first
is ended too. It is the app's clock, and always later than the one before it, so a clock that was set
back or has not ticked never puts back a cut-off that ended sessions carry. SQLite returns a stored
time without its zone; it was written in UTC and is read so.
"""

from __future__ import annotations

from datetime import MAXYEAR, UTC, datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, delete, false, inspect, select
from sqlalchemy.ext.asyncio import AsyncSession

# isort: split
# --- EDIT THIS: your user model. The fleet home is app/models/user_model.py, class User.
from app.models.user_model import User

# The user row this module reads and writes, under a name the module binds itself.
UserRow = User


def login_of(user: User, kind: str) -> str:
    """What the user signs in with: the column the admin bootstrap core's `LOGIN_KIND` names
    (`email` or `username`), which the core passes as `kind`. A model that maps no such column,
    or holds no text in it, refuses loudly: name the column as LOGIN_KIND does."""
    if kind not in ("email", "username") or kind not in inspect(User).column_attrs:
        raise RuntimeError(
            f"session layer: the user model maps no `{kind}` column, the login LOGIN_KIND names"
        )
    login = getattr(user, kind)
    if not isinstance(login, str):
        raise RuntimeError(f"session layer: the user's `{kind}` is not text")
    return login


def _key_column() -> ColumnElement[Any]:
    keys = inspect(User).primary_key
    if len(keys) != 1:
        raise RuntimeError(
            "session layer: the user model's primary key has more than one column, so a session "
            "cannot name its user by one value"
        )
    key: ColumnElement[Any] = keys[0]
    return key


def identity_text(user: User) -> str:
    """The user's primary key as a session carries it."""
    prop = inspect(User).get_property_by_column(_key_column())
    return str(getattr(user, prop.key))


def _identity(subject: str) -> object | None:
    """`subject` as the primary key's own type; None when it is not one (an integer key handed
    `abc`, a UUID key handed `1`): that session names nobody."""
    try:
        # a column type with no Python type cannot be named from text
        kind = _key_column().type.python_type
    except NotImplementedError:
        return None
    try:
        ident: object = kind(subject)
    except ValueError:  # `int("abc")`, `UUID("1")`
        return None
    except TypeError:
        return None
    return ident


async def get_unlocked(db: AsyncSession, subject: str) -> User | None:
    """The user a session names, read WITHOUT the row lock: the gate's read on every request. It
    checks no password and writes nothing."""
    ident = _identity(subject)
    if ident is None:
        return None
    statement = select(User).where(_key_column() == ident)
    user: User | None = (await db.scalars(statement)).first()
    return user


async def get_for_update(db: AsyncSession, subject: str) -> User | None:
    """The user a session names, read fresh and locked until this transaction ends: the read a
    logout and a password change's re-issue make before they stamp the cut-off. PostgreSQL:
    `FOR NO KEY UPDATE`, as the admin bootstrap crud's `get_by_login_for_update`. SQLite has no row
    lock: a write that matches no row takes the database's write lock first."""
    ident = _identity(subject)
    if ident is None:
        return None
    if db.get_bind().dialect.name == "sqlite":
        await db.execute(delete(User).where(false()))
    statement = (
        select(User)
        .where(_key_column() == ident)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    user: User | None = (await db.scalars(statement)).first()
    return user


def _cut_off(user: User) -> datetime | None:
    if "sessions_valid_after" not in inspect(User).column_attrs:
        raise RuntimeError(
            "session layer: the user model maps no `sessions_valid_after` column, so a logout "
            "could revoke nothing. Map it (FLEET-AUTH-SESSION-STANDARD §2.1)"
        )
    cut: datetime | None = user.sessions_valid_after
    return cut.replace(tzinfo=UTC) if cut is not None and cut.tzinfo is None else cut


def sessions_valid_after_of(user: User) -> float | None:
    """The user's revocation cut-off as a UTC timestamp, None when no session was ever ended."""
    cut = _cut_off(user)
    return None if cut is None else cut.timestamp()


async def end_sessions(db: AsyncSession, user: User) -> None:
    """Every session the user holds ends now: move `sessions_valid_after` on the row the caller read
    through `get_for_update` to a later one, and read it back, since a session carries it as the column
    keeps it. A column that rounds is moved a whole second. A cut-off with no later one (PostgreSQL's
    `infinity`) is moved to now."""
    before = _cut_off(user)
    held = sessions_valid_after_of(user)
    last = before is not None and before.year == MAXYEAR
    for step in (timedelta(microseconds=1), timedelta(seconds=1)):
        cut = datetime.now(UTC)
        if before is not None and not last:
            cut = max(cut, before + step)
        user.sessions_valid_after = cut
        await db.flush()
        await db.refresh(user, ["sessions_valid_after"])
        kept = sessions_valid_after_of(user)
        if kept is not None and (held is None or kept > held or (last and kept < held)):
            return
    raise RuntimeError(
        "session layer: `sessions_valid_after` did not move, so no session was ended: keep it as an "
        "aware timestamp of whole seconds or finer (FLEET-AUTH-SESSION-STANDARD §2.1)"
    )
