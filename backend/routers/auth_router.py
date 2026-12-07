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
    password: str


class PasswordChangeRequest(BaseModel):
    current_password: str
    new_password: str


def _client_host(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@router.get("/status")
async def auth_status(request: Request):
    """Public: tells the SPA whether to show the app or the login screen."""
    return {
        "authenticated": auth.request_has_valid_session(request),
        "password_set": auth.password_is_set(),
    }


@router.post("/login")
async def login(payload: LoginRequest, request: Request, response: Response):
    if auth.login_is_rate_limited(request):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed attempts. Try again in a few minutes.",
        )

    if not auth.check_password(payload.password):
        auth.record_login_failure(request)
        logger.warning("Failed login attempt from %s", _client_host(request))
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect password",
        )

    auth.clear_login_failures(request)
    token = auth.create_session(user_agent=request.headers.get("user-agent", ""))
    auth.set_session_cookie(response, request, token)
    logger.info("Web UI sign-in from %s", _client_host(request))
    return {"authenticated": True}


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
    """Change the web-interface password and re-issue this browser's session."""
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

    if not auth.check_password(payload.current_password):
        auth.record_login_failure(request)
        # 400, not 401: the request itself is authenticated by a valid session;
        # only the supplied current-password value is wrong. A 401 here would
        # make the SPA think the session expired and bounce to the login screen.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password is incorrect",
        )

    auth.clear_login_failures(request)
    # Revokes every session, including this one, then hands this browser a
    # fresh cookie so the person who just changed the password stays signed in
    # while any other device has to log in again.
    auth.set_password(new_password)
    token = auth.create_session(user_agent=request.headers.get("user-agent", ""))
    auth.set_session_cookie(response, request, token)
    logger.info("Web UI password changed from %s", _client_host(request))
    return {"authenticated": True, "message": "Password updated"}
