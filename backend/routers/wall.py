"""
Per-user Camera Wall preferences.

These endpoints are deliberately session-only instead of using the shared
``verify_api_key`` dependency: the saved wall layout, display options and
camera selection belong to a user account (so they travel across browsers and
devices signed in to that account), and read-only viewer accounts may still
customize their own view. CSRF protection comes from ``require_session_user``.
"""
import logging

from fastapi import APIRouter, Depends, Request

from .. import auth
from ..database import get_db
from ..models import (
    WallLayout, WallPreferencesPayload, WallPreferencesResponse,
)
from ..utils import get_now, to_iso

router = APIRouter()
logger = logging.getLogger(__name__)


def _preference_owner(user: dict) -> str:
    """Stable storage key for a signed-in user.

    Real accounts use their numeric id. Legacy pre-accounts sessions have no
    id and resolve through the username so they still share the admin row.
    """
    user_id = user.get("id")
    if user_id is not None:
        return f"user:{user_id}"
    stored = auth.get_user_by_username(user.get("username") or "admin")
    if stored:
        return f"user:{stored['id']}"
    return f"legacy:{user.get('username') or 'admin'}"


def _normalize_layout(layout: WallLayout) -> WallLayout:
    """Auto layout is saved as a clean mode marker without stale rects."""
    if layout.mode == 'auto':
        return WallLayout(mode='auto', aspect=None, rects={})
    return layout


@router.get("/preferences", response_model=WallPreferencesResponse)
async def get_wall_preferences(
    request: Request,
    user: dict = Depends(auth.require_session_user),
):
    """Return the signed-in user's saved wall preferences, or defaults."""
    owner = _preference_owner(user)
    with get_db() as conn:
        row = conn.execute(
            "SELECT data, updated_at FROM user_wall_preferences WHERE owner = ?",
            (owner,),
        ).fetchone()

    if not row:
        return WallPreferencesResponse()

    try:
        payload = WallPreferencesPayload.model_validate_json(row["data"])
    except Exception as e:
        logger.warning("Ignoring invalid stored wall preferences for %s: %s", owner, e)
        return WallPreferencesResponse()

    return WallPreferencesResponse(
        layout=_normalize_layout(payload.layout),
        options=payload.options,
        selection=payload.selection,
        updated_at=row["updated_at"],
    )


@router.put("/preferences", response_model=WallPreferencesResponse)
async def update_wall_preferences(
    payload: WallPreferencesPayload,
    request: Request,
    user: dict = Depends(auth.require_session_user),
):
    """Save the signed-in user's wall layout, display options and selection."""
    owner = _preference_owner(user)
    normalized = WallPreferencesPayload(
        layout=_normalize_layout(payload.layout),
        options=payload.options,
        selection=payload.selection,
    )
    now = to_iso(get_now())

    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO user_wall_preferences (owner, data, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(owner) DO UPDATE SET
                data = excluded.data,
                updated_at = excluded.updated_at
            """,
            (owner, normalized.model_dump_json(), now),
        )

    return WallPreferencesResponse(
        layout=normalized.layout,
        options=normalized.options,
        selection=normalized.selection,
        updated_at=now,
    )
