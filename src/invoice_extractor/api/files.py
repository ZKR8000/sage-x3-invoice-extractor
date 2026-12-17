"""Serving an uploaded file back, without letting it run anything in our origin."""

from __future__ import annotations

from fastapi.responses import Response

from invoice_extractor.wiring import Components


def original_file(app: Components, document_id: str) -> Response:
    row = app.repository.get(document_id)
    return Response(
        app.storage.read(row.sha256),
        media_type=row.media_type,
        headers={
            "Content-Disposition": "inline",
            "Content-Security-Policy": "sandbox; default-src 'none'; object-src 'self'",
            "Cache-Control": "no-store",
        },
    )
