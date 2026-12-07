"""
Authentication API: browser login, logout, and password changes.

These endpoints deliberately do not use the global ``verify_api_key``
dependency — ``/status`` and ``/login`` must be reachable while signed out, and
``/password`` requires a real session rather than an API key.
"""
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel

from .. import auth

router = APIRouter()
logger = logging.getLogger(__name__)


class LoginRequest(BaseModel):
    username: str = "admin"
    password: str


class PasswordChangeRequest(BaseModel):
    current_password: str
    new_password: str


def _client_host(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@router.get("/status")
async def auth_status(request: Request):
    """Public: tells the SPA whether to show the app or the login screen."""
    user = auth.get_session_user(request)
    return {
        "authenticated": bool(user),
        "password_set": auth.password_is_set(),
        "username": user["username"] if user else None,
        "role": user["role"] if user else None,
    }


@router.post("/login")
async def login(payload: LoginRequest, request: Request, response: Response):
    if auth.login_is_rate_limited(request):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed attempts. Try again in a few minutes.",
        )

    user = auth.check_login(payload.username, payload.password)
    if not user:
        auth.record_login_failure(request)
        logger.warning(
            f"Failed login attempt for '{payload.username}' from {_client_host(request)}"
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
        )

    auth.clear_login_failures(request)
    token = auth.create_session(
        user_agent=request.headers.get("user-agent", ""),
        user_id=user["id"],
    )
    auth.set_session_cookie(response, request, token)
    logger.info(f"Web UI sign-in from {_client_host(request)} as '{user['username']}'")
    return {"authenticated": True, "username": user["username"], "role": user["role"]}


@router.post("/logout")
async def logout(request: Request, response: Response):
    auth.revoke_session(request.cookies.get(auth.SESSION_COOKIE_NAME))
    auth.clear_session_cookie(response)
    return {"authenticated": False}


@router.post("/password")
async def change_password(
    payload: PasswordChangeRequest,
    request: Request,
    response: Response,
    _session: bool = Depends(auth.require_session),
):
    """Change the signed-in user's password and re-issue this browser's session."""
    user = auth.get_session_user(request)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )

    if auth.login_is_rate_limited(request):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed attempts. Try again in a few minutes.",
        )

    new_password = payload.new_password
    if len(new_password) < auth.MIN_PASSWORD_LENGTH:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Password must be at least {auth.MIN_PASSWORD_LENGTH} characters",
        )
    if len(new_password) > auth.MAX_PASSWORD_LENGTH:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Password must be at most {auth.MAX_PASSWORD_LENGTH} characters",
        )
    if new_password == payload.current_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="New password must be different from the current one",
        )

    if not auth.check_login(user["username"], payload.current_password):
        auth.record_login_failure(request)
        # 400, not 401: the request itself is authenticated by a valid session;
        # only the supplied current-password value is wrong. A 401 here would
        # make the SPA think the session expired and bounce to the login screen.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password is incorrect",
        )

    # Legacy pre-users sessions carry no user id — resolve via the username
    user_id = user["id"]
    if user_id is None:
        stored = auth.get_user_by_username(user["username"])
        user_id = stored["id"] if stored else None
    if user_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This session has no account to update; sign in again",
        )

    auth.clear_login_failures(request)
    # Revokes every session, including this one, then hands this browser a
    # fresh cookie so the person who just changed the password stays signed in
    # while any other device has to log in again.
    auth.update_user_password(user_id, new_password)
    auth.revoke_all_sessions()
    token = auth.create_session(
        user_agent=request.headers.get("user-agent", ""),
        user_id=user_id,
    )
    auth.set_session_cookie(response, request, token)
    logger.info(
        f"Web UI password changed from {_client_host(request)} for '{user['username']}'"
    )
    return {"authenticated": True, "message": "Password updated"}
