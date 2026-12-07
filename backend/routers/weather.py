"""
Weather endpoints: current conditions for a location and city search.

Both proxy Open-Meteo (no API key) and are used by the job editor's location
picker / weather preview.
"""
import asyncio
import logging

from fastapi import APIRouter, HTTPException, Query

from ..services import weather

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/current")
async def current_weather(
    latitude: float = Query(..., ge=-90, le=90),
    longitude: float = Query(..., ge=-180, le=180),
):
    """Current conditions for a location (cached for a few minutes)."""
    variables, _ = await asyncio.to_thread(weather.get_current_variables, latitude, longitude)
    if not any(variables.values()):
        raise HTTPException(status_code=502, detail="Weather lookup failed")
    return {"weather": variables}


@router.get("/geocode")
async def geocode(q: str = Query(..., min_length=2, max_length=80)):
    """City/town search, for filling latitude/longitude in the job editor."""
    try:
        results = await asyncio.to_thread(weather.geocode, q)
    except Exception as e:
        logger.warning(f"Geocode lookup failed for '{q}': {e}")
        raise HTTPException(status_code=502, detail="Location lookup failed")
    return {"results": results}
