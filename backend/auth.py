"""
Authentication for Meteocam.

Two credential types protect the API:

* A **session cookie** (`meteocam_session`) issued by the login screen. Sessions
  are opaque random tokens; only a SHA-256 hash of each token is stored in the
  database, so a copy of the database cannot be replayed as a live session.
* An **API key** (`X-API-Key` header or `api_key` query parameter) for external
  integrations. The key is auto-generated on first start and shown on the
  Settings page.

The old "same-origin Referer means trusted" shortcut is deliberately gone: it
was trivially forgeable by any non-browser client and made the API effectively
public to anyone who could reach the port.
"""
from fastapi import Request, HTTPException, status, Depends
from fastapi.security import APIKeyHeader, APIKeyQuery
from starlette.responses import Response
from typing import Optional
from urllib.parse import urlparse
import hashlib
import hmac
import logging
import secrets
import threading
import time

from .database import get_db
from .utils import get_now, to_iso
from . import config

logger = logging.getLogger(__name__)

# API key can be provided via header or query parameter
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)
api_key_query = APIKeyQuery(name="api_key", auto_error=False)

SESSION_COOKIE_NAME = "meteocam_session"
SESSION_TOKEN_BYTES = 32

# Password hashing (stdlib only, no new dependencies)
PASSWORD_ALGORITHM = "pbkdf2_sha256"
PASSWORD_ITERATIONS = 260_000
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 256

# Login throttling: a handful of failures per client per window is plenty for
# a human typo; more than that is a brute-force attempt.
LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW_SECONDS = 300
_LOGIN_FAILURES: dict = {}
_LOGIN_LOCK = threading.Lock()

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}


# ---------------------------------------------------------------------------
# Settings helpers
# ---------------------------------------------------------------------------

def get_stored_api_key() -> Optional[str]:
    """Retrieve the API key from the database"""
    try:
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT value FROM settings WHERE key = 'api_key'")
            row = cursor.fetchone()
            return row[0] if row else None
    except Exception as e:
        logger.error(f"Error retrieving API key: {e}")
        return None


def _get_setting(key: str) -> Optional[str]:
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
            return row[0] if row else None
    except Exception as e:
        logger.error(f"Error reading setting '{key}': {e}")
        return None


def _set_setting(key: str, value: str) -> None:
    with get_db() as conn:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (key, value, to_iso(get_now())),
        )


def get_password_hash() -> Optional[str]:
    """Return the stored password hash, or None when no password is set."""
    return _get_setting("password_hash")


def password_is_set() -> bool:
    return get_password_hash() is not None


# ---------------------------------------------------------------------------
# Password hashing
# ---------------------------------------------------------------------------

def hash_password(password: str) -> str:
    """Hash a password as ``pbkdf2_sha256$iterations$salt_hex$hash_hex``."""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS
    )
    return f"{PASSWORD_ALGORITHM}${PASSWORD_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """Constant-time check of a password against a stored hash."""
    if not stored or not isinstance(stored, str):
        return False
    try:
        algorithm, iterations, salt_hex, hash_hex = stored.split("$", 3)
        if algorithm != PASSWORD_ALGORITHM:
            return False
        rounds = int(iterations)
        # Guard against a corrupted/hostile row forcing an absurdly slow hash.
        if rounds < 1 or rounds > 2_000_000:
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except (ValueError, TypeError):
        return False

    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, rounds)
    return hmac.compare_digest(digest, expected)


def check_password(password: str) -> bool:
    """Validate a login attempt against the configured password."""
    stored = get_password_hash()
    if not stored:
        # No password configured: perform a dummy hash so the response time
        # does not reveal that the account is unconfigured.
        verify_password(password, hash_password(secrets.token_hex(8)))
        return False
    return verify_password(password, stored)


def set_password(password: str, revoke_existing: bool = True) -> None:
    """Store a new password (already validated by the caller)."""
    _set_setting("password_hash", hash_password(password))
    if revoke_existing:
        revoke_all_sessions()


# ---------------------------------------------------------------------------
# Session storage
# ---------------------------------------------------------------------------

def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(user_agent: str = "", ttl_days: Optional[int] = None) -> str:
    """Create a session row and return the raw token to put in the cookie."""
    ttl_days = config.SESSION_MAX_AGE_DAYS if ttl_days is None else ttl_days
    now = int(time.time())
    expires_at = now + int(ttl_days * 86400)
    token = secrets.token_urlsafe(SESSION_TOKEN_BYTES)
    token_hash = _hash_token(token)

    with get_db() as conn:
        conn.execute(
            "DELETE FROM sessions WHERE expires_at <= ?", (now,)
        )
        conn.execute(
            "INSERT INTO sessions (token_hash, created_at, expires_at, user_agent) "
            "VALUES (?, ?, ?, ?)",
            (token_hash, now, expires_at, (user_agent or "")[:255]),
        )
    return token


def validate_session(token: Optional[str]) -> bool:
    """Return True when the token matches a non-expired session."""
    if not token:
        return False
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT expires_at FROM sessions WHERE token_hash = ?",
                (_hash_token(token),),
            ).fetchone()
            if not row:
                return False
            if row[0] <= int(time.time()):
                conn.execute(
                    "DELETE FROM sessions WHERE token_hash = ?",
                    (_hash_token(token),),
                )
                return False
            return True
    except Exception as e:
        logger.error(f"Error validating session: {e}")
        return False


def revoke_session(token: Optional[str]) -> None:
    if not token:
        return
    try:
        with get_db() as conn:
            conn.execute(
                "DELETE FROM sessions WHERE token_hash = ?", (_hash_token(token),)
            )
    except Exception as e:
        logger.error(f"Error revoking session: {e}")


def revoke_all_sessions() -> None:
    try:
        with get_db() as conn:
            conn.execute("DELETE FROM sessions")
    except Exception as e:
        logger.error(f"Error revoking sessions: {e}")


def request_has_valid_session(request: Request) -> bool:
    return validate_session(request.cookies.get(SESSION_COOKIE_NAME))


# ---------------------------------------------------------------------------
# Cookies
# ---------------------------------------------------------------------------

def _is_https(request: Request) -> bool:
    forwarded = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    if forwarded:
        return forwarded == "https"
    return request.url.scheme == "https"


def set_session_cookie(response: Response, request: Request, token: str) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=int(config.SESSION_MAX_AGE_DAYS * 86400),
        httponly=True,
        samesite="lax",
        secure=_is_https(request),
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
    )


# ---------------------------------------------------------------------------
# Login throttling
# ---------------------------------------------------------------------------

def _client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def login_is_rate_limited(request: Request) -> bool:
    key = _client_key(request)
    cutoff = time.time() - LOGIN_WINDOW_SECONDS
    with _LOGIN_LOCK:
        attempts = [t for t in _LOGIN_FAILURES.get(key, []) if t > cutoff]
        if attempts:
            _LOGIN_FAILURES[key] = attempts
        else:
            _LOGIN_FAILURES.pop(key, None)
        return len(attempts) >= LOGIN_MAX_FAILURES


def record_login_failure(request: Request) -> None:
    key = _client_key(request)
    with _LOGIN_LOCK:
        # Keep the dict from growing without bound if someone sprays many IPs.
        if len(_LOGIN_FAILURES) > 1000:
            _LOGIN_FAILURES.clear()
        _LOGIN_FAILURES.setdefault(key, []).append(time.time())


def clear_login_failures(request: Request) -> None:
    with _LOGIN_LOCK:
        _LOGIN_FAILURES.pop(_client_key(request), None)


# ---------------------------------------------------------------------------
# CSRF
# ---------------------------------------------------------------------------

def _enforce_csrf(request: Request) -> None:
    """Reject cookie-authenticated state changes coming from another origin.

    SameSite=Lax already blocks cross-site cookies on POST, but an explicit
    Origin check is cheap and also covers proxy/misconfiguration cases.
    """
    if request.method in _SAFE_METHODS:
        return
    origin = request.headers.get("origin")
    if not origin:
        # Non-browser clients do not send Origin; they cannot be tricked into
        # attaching a victim's cookie, so there is nothing to protect against.
        return
    parsed = urlparse(origin)
    host = request.headers.get("host", "")
    # Compare hostnames only: reverse proxies commonly forward `Host` without
    # the public port, while the browser's Origin still carries it.
    origin_host = parsed.hostname or ""
    request_host = host.split(":", 1)[0]
    if origin_host and request_host and origin_host != request_host:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cross-origin request rejected",
        )


# ---------------------------------------------------------------------------
# Dependencies
# ---------------------------------------------------------------------------

def require_session(request: Request) -> bool:
    """Dependency for endpoints that must be driven by the web UI session."""
    if not request_has_valid_session(request):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    _enforce_csrf(request)
    return True


async def verify_api_key(
    request: Request,
    api_key_header: Optional[str] = Depends(api_key_header),
    api_key_query: Optional[str] = Depends(api_key_query),
):
    """Allow a valid session cookie or a valid API key, reject everything else."""
    if request_has_valid_session(request):
        _enforce_csrf(request)
        return "session"

    provided_key = api_key_header or api_key_query

    if not provided_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Sign in or provide an API key.",
        )

    stored_key = get_stored_api_key()

    if not stored_key:
        logger.error("No API key configured in database")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="API key not configured",
        )

    if not hmac.compare_digest(provided_key, stored_key):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key",
        )

    return "api_key"


# ---------------------------------------------------------------------------
# Startup bootstrap
# ---------------------------------------------------------------------------

_AMBIGUOUS_SAFE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"


def _generate_initial_password(length: int = 20) -> str:
    return "".join(secrets.choice(_AMBIGUOUS_SAFE_ALPHABET) for _ in range(length))


def ensure_admin_password() -> None:
    """Make sure a password exists before the app starts serving requests.

    * ``ADMIN_PASSWORD`` set  -> that value is (re)applied, useful for
      deterministic deployments and as a recovery path.
    * no hash and no env var  -> a random password is generated and printed to
      the container log exactly once.
    """
    configured = config.ADMIN_PASSWORD
    stored = get_password_hash()

    if configured:
        if not stored or not verify_password(configured, stored):
            set_password(configured, revoke_existing=False)
            logger.info("Admin password initialized from ADMIN_PASSWORD")
        return

    if stored:
        return

    password = _generate_initial_password()
    set_password(password, revoke_existing=False)
    logger.warning("=" * 64)
    logger.warning("Meteocam: no admin password was configured.")
    logger.warning("Generated initial password: %s", password)
    logger.warning("Sign in with it, then change it in Settings > Security.")
    logger.warning("Set ADMIN_PASSWORD to choose the password yourself.")
    logger.warning("=" * 64)
