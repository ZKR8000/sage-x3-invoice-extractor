"""The web application: JSON API, review pages, health and metrics."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import text

from invoice_extractor import __version__
from invoice_extractor.api import documents, review_pages
from invoice_extractor.api.dependencies import App
from invoice_extractor.api.problems import problem
from invoice_extractor.persistence.repository import ConcurrentChangeError, DocumentNotFoundError
from invoice_extractor.review import ReviewRefusedError
from invoice_extractor.wiring import Components

_SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; "
    "frame-src 'self'; object-src 'self'; frame-ancestors 'self'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "SAMEORIGIN",
    "Referrer-Policy": "no-referrer",
}


# The API documentation page (Swagger UI) loads its script from a CDN and starts it inline.
_DOCS_POLICY = (
    "default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' https://cdn.jsdelivr.net; img-src 'self' data: https://fastapi.tiangolo.com; "
    "frame-ancestors 'none'"
)


def create_app(components: Components) -> FastAPI:
    app = FastAPI(
        title="Sage X3 Invoice Extractor",
        version=__version__,
        description="Reads supplier invoices, checks them and hands them to the Sage X3 hub.",
    )
    app.state.components = components
    app.include_router(documents.router)
    app.include_router(review_pages.router)

    @app.middleware("http")
    async def security_headers(request: Request, call_next: Any) -> Response:
        response: Response = await call_next(request)
        headers = _SECURITY_HEADERS
        if request.url.path == "/docs":
            headers = {**headers, "Content-Security-Policy": _DOCS_POLICY}
        for name, value in headers.items():
            response.headers.setdefault(name, value)
        return response

    @app.exception_handler(DocumentNotFoundError)
    async def not_found(_: Request, e: DocumentNotFoundError) -> JSONResponse:
        return problem(404, "document-not-found", "Document not found", f"No document {e}")

    @app.exception_handler(ReviewRefusedError)
    async def refused(_: Request, e: ReviewRefusedError) -> JSONResponse:
        return problem(409, "not-allowed-now", "Not allowed now", str(e))

    @app.exception_handler(ConcurrentChangeError)
    async def concurrent(_: Request, __: ConcurrentChangeError) -> JSONResponse:
        return problem(409, "concurrent-change", "Changed by someone else", "Read it again")

    @app.get("/health")
    def health(components: App) -> dict[str, str]:
        with components.repository.session() as session:
            session.execute(text("select 1"))
        return {"status": "UP"}

    @app.get("/metrics")
    def prometheus() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app
