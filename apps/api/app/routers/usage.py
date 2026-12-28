"""Per-organisation usage: ASR minutes, TTS characters and LLM tokens."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.auth import get_current_user
from app.models.schemas import UsageResponse
from app.services.usage_service import MAX_RANGE_DAYS, GroupBy, get_usage, range_bounds

router = APIRouter(prefix="/usage", tags=["usage"])

DEFAULT_RANGE_DAYS = 30


def _require_active_org(current_user: dict[str, Any]) -> str:
    org_id = current_user.get("org_id")
    if not org_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No active organisation in token",
        )
    return str(org_id)


@router.get("", response_model=UsageResponse, response_model_by_alias=True)
def get_org_usage(  # plain def: FastAPI runs it in a thread, so Mongo cannot block the event loop
    from_: date | None = Query(
        default=None, alias="from", description="First day (YYYY-MM-DD, UTC). Default: 29 days before `to`."
    ),
    to: date | None = Query(
        default=None, description="Last day, inclusive (YYYY-MM-DD, UTC). Default: today."
    ),
    group_by: GroupBy = Query(default="day"),
    current_user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Usage of the caller's organisation (taken from the token, never a parameter).

    ``calls`` counts calls with metrics. In the ``provider`` and ``model`` views a call
    that used several providers/models is counted in each of them, so the groups'
    ``calls`` can add up to more than ``totals.calls``.
    """
    org_id = _require_active_org(current_user)
    try:
        end = to or datetime.now(timezone.utc).date()
        start = from_ or end - timedelta(days=DEFAULT_RANGE_DAYS - 1)
        range_bounds(start, end)  # raises past the calendar's ends (0001-01-01, 9999-12-31)
    except OverflowError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Dates must be between 0001-01-02 and 9999-12-30",
        ) from None
    if start > end:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="`from` must not be after `to`",
        )
    if (end - start).days + 1 > MAX_RANGE_DAYS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Range is limited to {MAX_RANGE_DAYS} days",
        )
    return get_usage(org_id, start, end, group_by)
