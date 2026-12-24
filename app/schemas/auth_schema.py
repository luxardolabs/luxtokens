"""Auth schemas — the typed shapes that cross the view seam."""

from pydantic import BaseModel


class LoginOutcome(BaseModel):
    """The result of a login attempt, as the VIEW shaped it for the router.

    The view service returns this rather than the bare token: deciding that a failed
    attempt reads "Invalid username or password" — and deliberately not distinguishing
    an unknown user from a wrong password — is a presentation decision, so it belongs
    at the web seam, not in the router and not in the core service
    (fw.no_passthrough_view_service).
    """

    token: str | None = None
    error: str | None = None
    # Where a successful sign-in lands: the change form while the account is on a seeded or
    # reset password (must_change_password), the dashboard otherwise. Set only on success.
    destination: str = ""

    @property
    def succeeded(self) -> bool:
        return self.token is not None


class PasswordChangeOutcome(BaseModel):
    """The result of a password change, as the view shaped it: an error to show on the
    form again, or success (the router then signs the browser out)."""

    error: str | None = None
    status_code: int = 200

    @property
    def succeeded(self) -> bool:
        return self.error is None
