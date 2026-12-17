"""Hands a UBL invoice to the Sage X3 invoice hub, through its gateway, with a service token."""

from __future__ import annotations

import time
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import httpx


class HubUnavailableError(Exception):
    """The hub or its identity provider did not answer properly. Try again later."""


class HubOutcome(StrEnum):
    ACCEPTED = "accepted"
    DUPLICATE = "duplicate"
    """The hub already has this invoice: nothing to do, and nothing to pay twice."""
    REFUSED = "refused"


@dataclass(frozen=True)
class HubResult:
    outcome: HubOutcome
    hub_invoice_id: str | None = None
    errors: tuple[str, ...] = ()


class HubClient:
    def __init__(
        self,
        http: httpx.Client,
        invoices_url: str,
        token_url: str,
        client_id: str,
        client_secret: str,
    ) -> None:
        self._http = http
        self._invoices_url = invoices_url
        self._token_url = token_url
        self._client_id = client_id
        self._client_secret = client_secret
        self._token: str | None = None
        self._token_expires_at = 0.0

    def send(self, ubl: bytes) -> HubResult:
        response = self._post(ubl)
        if response.status_code == 401:
            self._token = None
            response = self._post(ubl)
        if response.status_code == 202:
            return HubResult(HubOutcome.ACCEPTED, hub_invoice_id=_json(response).get("id"))
        if response.status_code == 409:
            return HubResult(HubOutcome.DUPLICATE)
        if response.status_code in (400, 422):
            body = _json(response)
            errors = tuple(
                f"{e.get('code')}: {e.get('message')}" for e in body.get("errors", []) or []
            ) or (str(body.get("detail", response.text[:300])),)
            return HubResult(
                HubOutcome.REFUSED, hub_invoice_id=body.get("invoiceId"), errors=errors
            )
        raise HubUnavailableError(f"The hub answered {response.status_code}")

    def _post(self, ubl: bytes) -> httpx.Response:
        try:
            return self._http.post(
                self._invoices_url,
                content=ubl,
                headers={
                    "Authorization": f"Bearer {self._access_token()}",
                    "Content-Type": "application/xml",
                },
            )
        except httpx.HTTPError as e:
            raise HubUnavailableError(f"The hub cannot be reached: {type(e).__name__}") from e

    def _access_token(self) -> str:
        if self._token and time.monotonic() < self._token_expires_at:
            return self._token
        try:
            response = self._http.post(
                self._token_url,
                data={"grant_type": "client_credentials"},
                auth=(self._client_id, self._client_secret),
            )
        except httpx.HTTPError as e:
            raise HubUnavailableError("The identity provider cannot be reached") from e
        if response.status_code != 200:
            raise HubUnavailableError(f"No service token ({response.status_code})")
        body = _json(response)
        self._token = str(body["access_token"])
        self._token_expires_at = time.monotonic() + max(int(body.get("expires_in", 60)) - 30, 0)
        return self._token


def _json(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}
