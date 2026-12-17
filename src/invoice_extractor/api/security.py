"""Who is calling. The API takes Keycloak tokens (the same realm as the Sage X3 invoice hub); the
review pages take a password, and every form they post carries a signed token against CSRF."""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from dataclasses import dataclass
from typing import Any, Protocol

import jwt

log = logging.getLogger(__name__)

ROLES_THAT_UPLOAD = frozenset({"AP_CLERK", "ADMIN"})


@dataclass(frozen=True)
class Principal:
    username: str
    roles: frozenset[str]


class NotAuthenticatedError(Exception):
    pass


class SigningKeys(Protocol):
    def get_signing_key_from_jwt(self, token: str) -> jwt.PyJWK: ...


class TokenVerifier:
    """Checks a JWT signed by the identity provider: signature, expiry and issuer. The keys are
    fetched from the provider's JWKS endpoint and cached."""

    def __init__(self, issuer: str, jwks_url: str, keys: SigningKeys | None = None) -> None:
        self._issuer = issuer
        self._keys: SigningKeys = keys or jwt.PyJWKClient(jwks_url, cache_keys=True, lifespan=3600)

    def verify(self, token: str) -> Principal:
        try:
            key = self._keys.get_signing_key_from_jwt(token)
            claims: dict[str, Any] = jwt.decode(
                token,
                key.key,
                algorithms=["RS256", "ES256"],
                issuer=self._issuer,
                options={"require": ["exp", "iss"], "verify_aud": False},
            )
        except jwt.PyJWTError as e:
            raise NotAuthenticatedError(str(e)) from e
        return principal_of(claims)


def principal_of(claims: dict[str, Any]) -> Principal:
    access = claims.get("realm_access")
    roles = access.get("roles", []) if isinstance(access, dict) else []
    username = claims.get("preferred_username") or claims.get("sub") or "unknown"
    return Principal(username=str(username), roles=frozenset(str(r) for r in roles))


class OpenAccess:
    """No authentication, for a laptop demo only. Refused when the reader is the paid API."""

    def verify(self, token: str) -> Principal:  # noqa: ARG002 - same interface as TokenVerifier
        return Principal(username="local", roles=frozenset({"ADMIN"}))


def password_matches(given: str, expected: str) -> bool:
    return secrets.compare_digest(given.encode(), expected.encode())


def form_token(secret: str, username: str, document_id: str) -> str:
    message = f"{username}:{document_id}".encode()
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def form_token_matches(secret: str, username: str, document_id: str, token: str) -> bool:
    return hmac.compare_digest(form_token(secret, username, document_id), token)
