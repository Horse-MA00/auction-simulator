"""Opt-in administrator with a fixed username and password, for local testing only.

Set ``AUCTION_SEED_TEST_ADMIN=true`` to create ``admin`` / ``admin`` at startup if no
account named ``admin`` exists. The app refuses to start with the flag on a Render or
HTTPS deployment, so the well-known password cannot reach a public site.
"""

from collections.abc import Mapping

from .auth import AuthService, UsernameTaken

TEST_ADMIN_USERNAME = "admin"
TEST_ADMIN_PASSWORD = "admin"
SEED_FLAG = "AUCTION_SEED_TEST_ADMIN"
TRUE_VALUES = {"1", "true", "yes", "on"}


def seed_requested(environ: Mapping[str, str]) -> bool:
    enabled = environ.get(SEED_FLAG, "").strip().lower() in TRUE_VALUES
    if enabled and (
        environ.get("RENDER_EXTERNAL_URL", "").strip()
        or environ.get("AUCTION_COOKIE_SECURE", "").strip().lower() in TRUE_VALUES
    ):
        raise RuntimeError(
            f"{SEED_FLAG} creates admin/admin and is for local testing only. "
            "Unset it for Render or HTTPS deployments."
        )
    return enabled


def ensure_test_admin(auth: AuthService) -> bool:
    """Create the test administrator; return False if the username is already taken.

    An existing ``admin`` account is never modified, so a changed password or a
    non-administrator account with that name stays as it is.
    """
    try:
        auth.create_admin(TEST_ADMIN_USERNAME, TEST_ADMIN_PASSWORD)
    except UsernameTaken:
        return False
    return True
