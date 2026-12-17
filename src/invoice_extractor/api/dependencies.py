"""FastAPI dependencies: the application's components, the caller, the reviewer."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from invoice_extractor.api.security import (
    ROLES_THAT_UPLOAD,
    NotAuthenticatedError,
    OpenAccess,
    Principal,
    password_matches,
)
from invoice_extractor.wiring import Components

_BASIC = HTTPBasic(auto_error=False)


def components(request: Request) -> Components:
    found: Components = request.app.state.components
    return found


App = Annotated[Components, Depends(components)]


def principal(app: App, authorization: Annotated[str | None, Header()] = None) -> Principal:
    if isinstance(app.verifier, OpenAccess):
        return app.verifier.verify("")
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "A bearer token is required", {"WWW-Authenticate": "Bearer"})
    try:
        return app.verifier.verify(authorization[7:])
    except NotAuthenticatedError as e:
        raise HTTPException(401, "Invalid token", {"WWW-Authenticate": "Bearer"}) from e


def clerk(user: Annotated[Principal, Depends(principal)]) -> Principal:
    if not user.roles & ROLES_THAT_UPLOAD:
        raise HTTPException(403, "The AP_CLERK or ADMIN role is required")
    return user


Clerk = Annotated[Principal, Depends(clerk)]


def reviewer(app: App, credentials: Annotated[HTTPBasicCredentials | None, Depends(_BASIC)]) -> str:
    expected = app.settings.review_password
    if expected is None:
        raise HTTPException(404, "The review pages are closed")
    if (
        credentials is None
        or not password_matches(credentials.username, app.settings.review_username)
        or not password_matches(credentials.password, expected.get_secret_value())
    ):
        raise HTTPException(401, "Sign in", {"WWW-Authenticate": 'Basic realm="review"'})
    return credentials.username


Reviewer = Annotated[str, Depends(reviewer)]
