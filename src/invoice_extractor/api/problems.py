"""Errors in the format of RFC 9457, as the invoice hub answers them."""

from __future__ import annotations

from typing import Any

from fastapi.responses import JSONResponse


def problem(status: int, kind: str, title: str, detail: str, **extra: Any) -> JSONResponse:
    return JSONResponse(
        {"type": f"/problems/{kind}", "title": title, "status": status, "detail": detail, **extra},
        status_code=status,
        media_type="application/problem+json",
    )
