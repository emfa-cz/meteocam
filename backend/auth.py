"""
Authentication for Meteocam.

Two credential types protect the API:

* A **session cookie** (`meteocam_session`) issued by the login screen.
  Sessions are opaque random tokens; only a SHA-256 hash of each token is
  stored in the database, so a copy of the database cannot be replayed as a
  live session. Each session belongs to a **user account** with a role
  ('admin' can do everything, 'viewer' is read-only); legacy sessions created
  before user accounts existed are treated as admin.
* An **API key** (`X-API-Key` header or `api_key` query parameter) for external
  integrations. The key is auto-generated on first start and shown on the
  Settings page. API keys always act as admin.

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
import re
import secrets
import sqlite3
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
    """Legacy single-password hash (before user accounts); read for migration
    only — new passwords live on the `users` table."""
    return _get_setting("password_hash")


# ---------------------------------------------------------------------------
# Users and roles
# ---------------------------------------------------------------------------

VALID_ROLES = ('admin', 'viewer')
_USERNAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')


def users_exist() -> bool:
    try:
        with get_db() as conn:
            row = conn.execute("SELECT COUNT(*) FROM users").fetchone()
        return bool(row and row[0])
    except Exception as e:
        logger.error(f"Error counting users: {e}")
        return False


def password_is_set() -> bool:
    """True once at least one account exists (drives the login-screen hint)."""
    return users_exist()


def _user_from_row(row) -> dict:
    return {
        "id": row["id"],
        "username": row["username"],
        "password_hash": row["password_hash"],
        "role": row["role"],
        "created_at": row["created_at"],
    }


def get_user_by_username(username: str) -> Optional[dict]:
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE username = ? COLLATE NOCASE", (username,)
            ).fetchone()
        return _user_from_row(row) if row else None
    except Exception as e:
        logger.error(f"Error loading user '{username}': {e}")
        return None


def get_user(user_id: int) -> Optional[dict]:
    try:
        with get_db() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return _user_from_row(row) if row else None
    except Exception as e:
        logger.error(f"Error loading user {user_id}: {e}")
        return None


def list_users() -> list:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, username, role, created_at FROM users ORDER BY id"
        ).fetchall()
    return [
        {"id": row["id"], "username": row["username"], "role": row["role"],
         "created_at": row["created_at"]}
        for row in rows
    ]


def count_admins() -> int:
    with get_db() as conn:
        row = conn.execute("SELECT COUNT(*) FROM users WHERE role = 'admin'").fetchone()
    return row[0] if row else 0


def _validate_username(username: str) -> str:
    username = (username or "").strip()
    if not _USERNAME_RE.match(username):
        raise ValueError("Username must be 1-64 characters: letters, digits, dot, underscore or dash")
    return username


def create_user(username: str, password: str, role: str = 'viewer') -> dict:
    username = _validate_username(username)
    if role not in VALID_ROLES:
        raise ValueError(f"Role must be one of: {', '.join(VALID_ROLES)}")
    if not isinstance(password, str) or not (1 <= len(password) <= MAX_PASSWORD_LENGTH):
        raise ValueError("Invalid password")
    now = to_iso(get_now())
    try:
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO users (username, password_hash, role, created_at) VALUES (?, ?, ?, ?)",
                (username, hash_password(password), role, now),
            )
            user_id = cursor.lastrowid
    except sqlite3.IntegrityError:
        raise ValueError(f"Username '{username}' already exists")
    return {"id": user_id, "username": username, "role": role, "created_at": now}


def update_user_password(user_id: int, password: str) -> None:
    if not isinstance(password, str) or not (1 <= len(password) <= MAX_PASSWORD_LENGTH):
        raise ValueError("Invalid password")
    with get_db() as conn:
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (hash_password(password), user_id),
        )


def update_user_role(user_id: int, role: str) -> dict:
    if role not in VALID_ROLES:
        raise ValueError(f"Role must be one of: {', '.join(VALID_ROLES)}")
    user = get_user(user_id)
    if not user:
        raise ValueError("User not found")
    if user['role'] == 'admin' and role != 'admin' and count_admins() <= 1:
        raise ValueError("Cannot demote the last administrator")
    with get_db() as conn:
        conn.execute("UPDATE users SET role = ? WHERE id = ?", (role, user_id))
    user['role'] = role
    return user


def delete_user(user_id: int) -> None:
    user = get_user(user_id)
    if not user:
        raise ValueError("User not found")
    if user['role'] == 'admin' and count_admins() <= 1:
        raise ValueError("Cannot delete the last administrator")
    with get_db() as conn:
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        conn.execute(
            "DELETE FROM user_wall_preferences WHERE owner = ?",
            (f"user:{user_id}",),
        )


def check_login(username: str, password: str) -> Optional[dict]:
    """Validate credentials; returns the user dict on success, else None."""
    user = get_user_by_username(username or '')
    if not user:
        # Dummy verify so a missing account isn't faster than a wrong password
        verify_password(password, hash_password(secrets.token_hex(8)))
        return None
    if not verify_password(password, user['password_hash']):
        return None
    return user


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


# ---------------------------------------------------------------------------
# Session storage
# ---------------------------------------------------------------------------

def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(user_agent: str = "", ttl_days: Optional[int] = None,
                   user_id: Optional[int] = None) -> str:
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
            "INSERT INTO sessions (token_hash, created_at, expires_at, user_agent, user_id) "
            "VALUES (?, ?, ?, ?, ?)",
            (token_hash, now, expires_at, (user_agent or "")[:255], user_id),
        )
    return token


def validate_session(token: Optional[str]) -> Optional[dict]:
    """Session owner for a token: {'id', 'username', 'role'}, or None when
    the token is unknown or expired.

    Sessions created before user accounts existed have no user_id and are
    treated as the admin account."""
    if not token:
        return None
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT user_id, expires_at FROM sessions WHERE token_hash = ?",
                (_hash_token(token),),
            ).fetchone()
            if not row:
                return None
            if row["expires_at"] <= int(time.time()):
                conn.execute(
                    "DELETE FROM sessions WHERE token_hash = ?",
                    (_hash_token(token),),
                )
                return None
            user_id = row["user_id"]
    except Exception as e:
        logger.error(f"Error validating session: {e}")
        return None

    if user_id:
        user = get_user(user_id)
        if not user:
            revoke_session(token)
            return None
        return {"id": user["id"], "username": user["username"], "role": user["role"]}
    # Legacy session from before user accounts: it can only be the admin
    return {"id": None, "username": "admin", "role": "admin"}


def get_session_user(request: Request) -> Optional[dict]:
    """The signed-in user for a request, or None."""
    return validate_session(request.cookies.get(SESSION_COOKIE_NAME))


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


def revoke_user_sessions(user_id: int) -> None:
    """Sign a user out everywhere (used on password resets and deletion)."""
    try:
        with get_db() as conn:
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
    except Exception as e:
        logger.error(f"Error revoking sessions for user {user_id}: {e}")


def revoke_all_sessions() -> None:
    try:
        with get_db() as conn:
            conn.execute("DELETE FROM sessions")
    except Exception as e:
        logger.error(f"Error revoking sessions: {e}")


def request_has_valid_session(request: Request) -> bool:
    return get_session_user(request) is not None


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

def require_session_user(request: Request) -> dict:
    """Dependency returning the signed-in user and enforcing CSRF.

    Unlike ``verify_api_key`` this requires a real account, so per-user
    preferences have an owner; read-only viewer accounts can still update
    their own personal preferences.
    """
    user = get_session_user(request)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    _enforce_csrf(request)
    return user


def require_session(request: Request) -> bool:
    """Dependency for endpoints that must be driven by the web UI session."""
    require_session_user(request)
    return True


async def verify_api_key(
    request: Request,
    api_key_header: Optional[str] = Depends(api_key_header),
    api_key_query: Optional[str] = Depends(api_key_query),
):
    """Allow a valid session cookie or a valid API key, reject everything else.

    Viewer accounts are read-only: any non-safe method (POST/PUT/PATCH/DELETE)
    from a viewer session is rejected with 403. API keys always act as admin.
    """
    user = get_session_user(request)
    if user:
        _enforce_csrf(request)
        if request.method not in _SAFE_METHODS and user.get('role') != 'admin':
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This account is read-only (viewer role)",
            )
        return user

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

    return {"id": None, "username": "api-key", "role": "admin"}


def require_admin(request: Request):
    """Extra guard for admin-only endpoints whose methods are otherwise safe
    (e.g. listing user accounts). The router-level `verify_api_key` dependency
    already validated the credential — API keys and admin sessions pass,
    viewer sessions get 403."""
    user = get_session_user(request)
    if user and user.get('role') != 'admin':
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator account required",
        )
    return True


# ---------------------------------------------------------------------------
# Startup bootstrap
# ---------------------------------------------------------------------------

_AMBIGUOUS_SAFE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"


def _generate_initial_password(length: int = 20) -> str:
    return "".join(secrets.choice(_AMBIGUOUS_SAFE_ALPHABET) for _ in range(length))


def ensure_admin_user() -> None:
    """Make sure an admin account exists before the app starts serving.

    * ``ADMIN_PASSWORD`` set  -> the 'admin' account's password is (re)set to
      it, useful for deterministic deployments and as a recovery path.
    * no admin and no env var -> an existing legacy password (from before user
      accounts existed) is migrated onto the 'admin' account when present;
      otherwise a random password is generated and printed once.
    """
    configured = config.ADMIN_PASSWORD
    admin = get_user_by_username('admin')

    if configured:
        if not admin:
            create_user('admin', configured, 'admin')
            logger.info("Admin account initialized from ADMIN_PASSWORD")
        elif not verify_password(configured, admin['password_hash']):
            update_user_password(admin['id'], configured)
            logger.info("Admin password re-applied from ADMIN_PASSWORD")
        return

    if admin is not None and count_admins() > 0:
        return

    # Recovery: accounts exist but none is an admin
    if admin is None and users_exist() and count_admins() == 0:
        password = _generate_initial_password()
        create_user('admin', password, 'admin')
        logger.warning("=" * 64)
        logger.warning("Meteocam: no administrator account existed.")
        logger.warning("Generated admin password: %s", password)
        logger.warning("Sign in as 'admin' with it, then manage users in Settings.")
        logger.warning("=" * 64)
        return

    if users_exist():
        return

    # First run: migrate the legacy single password if one exists, else generate
    legacy_hash = get_password_hash()
    if legacy_hash:
        now = to_iso(get_now())
        with get_db() as conn:
            conn.execute(
                "INSERT INTO users (username, password_hash, role, created_at) VALUES (?, ?, 'admin', ?)",
                ('admin', legacy_hash, now),
            )
        logger.info("Migrated the existing web password to the 'admin' account")
        return

    password = _generate_initial_password()
    create_user('admin', password, 'admin')
    logger.warning("=" * 64)
    logger.warning("Meteocam: no admin password was configured.")
    logger.warning("Generated initial password: %s", password)
    logger.warning("Sign in as 'admin' with it, then change it in Settings > Security.")
    logger.warning("Set ADMIN_PASSWORD to choose the password yourself.")
    logger.warning("=" * 64)


# Backwards-compatible alias (older call sites / docs)
ensure_admin_password = ensure_admin_user
