"""Request-validation error response that survives non-finite numbers."""

from __future__ import annotations

import math
from typing import Any

from fastapi import Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


def _printable(error: dict[str, Any]) -> dict[str, Any]:
    # FastAPI echoes the rejected input; JSON cannot carry NaN/Infinity, so a body
    # containing one would turn a 422 into a 500. Show it as text instead.
    value = error.get("input")
    if isinstance(value, float) and not math.isfinite(value):
        error = {**error, "input": str(value)}
    return error


async def validation_error_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
    """Same 422 body as FastAPI's default, with non-finite inputs written as text."""
    return JSONResponse(
        status_code=422,
        content={"detail": jsonable_encoder([_printable(e) for e in exc.errors()])},
    )
