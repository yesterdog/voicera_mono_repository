"""``GET /metrics``: Prometheus scrape endpoint for per-organisation usage."""

from __future__ import annotations

import hmac

from fastapi import APIRouter, Header, HTTPException, Response, status
from prometheus_client import CONTENT_TYPE_PLAIN_0_0_4, CollectorRegistry, generate_latest

from app.config import settings
from app.services.usage_metrics import REGISTRY

router = APIRouter(tags=["metrics"], include_in_schema=False)


def _token_matches(header: str | None, expected: str) -> bool:
    scheme, _, supplied = (header or "").partition(" ")
    if scheme.lower() != "bearer":
        return False
    # Constant time, on bytes so a non-ASCII header cannot raise.
    return hmac.compare_digest(supplied.strip().encode(), expected.encode())


# The classic text format every Prometheus version scrapes (0.27's "latest" is 1.0.0).
def render(registry: CollectorRegistry = REGISTRY) -> bytes:
    return generate_latest(registry)


@router.get("/metrics")
def metrics(authorization: str | None = Header(default=None)) -> Response:
    """Disabled (404) unless ``METRICS_TOKEN`` is set; then needs that bearer token."""
    expected = settings.METRICS_TOKEN
    if not expected:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    if not _token_matches(authorization, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing metrics token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return Response(content=render(), media_type=CONTENT_TYPE_PLAIN_0_0_4)
