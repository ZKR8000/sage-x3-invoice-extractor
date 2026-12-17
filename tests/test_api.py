import re
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from typing import Any

import jwt
import pytest
from fastapi.testclient import TestClient

from invoice_extractor.api.app import create_app
from invoice_extractor.api.security import TokenVerifier
from invoice_extractor.config import Settings
from invoice_extractor.llm.readers import ReplayReader
from invoice_extractor.persistence.repository import invoice_of
from invoice_extractor.persistence.tables import Status
from invoice_extractor.wiring import Components
from tests.conftest import DATASET, RECORDINGS, Clock
from tests.test_readers_and_security import ISSUER, KEY, Keys

BASE = "/api/v1/documents"
REVIEWER = ("reviewer", "s3cret-review")


def upload(client: TestClient, name: str) -> Any:
    return client.post(
        BASE, files={"file": (name, (DATASET / name).read_bytes(), "application/pdf")}
    )


def uploaded(client: TestClient, components: Components, name: str) -> str:
    document_id = str(upload(client, name).json()["id"])
    while components.worker.run_once():
        pass
    return document_id


def detail(client: TestClient, document_id: str) -> dict[str, Any]:
    return dict(client.get(f"{BASE}/{document_id}").json())


# ----------------------------------------------------------------------------- documents


def test_upload_then_follow_a_document(client: TestClient, components: Components) -> None:
    answer = upload(client, "fr-standard.pdf")
    assert answer.status_code == 202
    body = answer.json()
    assert (body["status"], body["duplicate"]) == ("queued", False)
    assert answer.headers["Location"] == f"{BASE}/{body['id']}"
    components.worker.run_once()
    document = detail(client, body["id"])
    assert document["status"] == "ready"
    assert document["invoice"]["invoice_number"] == "FA-2026-0042"
    assert document["uploaded_by"] == "local"
    listed = client.get(BASE, params={"status": "ready"}).json()
    assert [d["id"] for d in listed] == [body["id"]]
    assert client.get(BASE, params={"status": "exported"}).json() == []


def test_the_same_file_twice_is_one_document(client: TestClient) -> None:
    first = upload(client, "fr-standard.pdf").json()
    second = upload(client, "fr-standard.pdf")
    assert second.status_code == 200
    assert second.json() == {**first, "duplicate": True}


def test_a_refused_file_says_why(client: TestClient) -> None:
    answer = client.post(BASE, files={"file": ("x.pdf", b"MZ not a pdf", "application/pdf")})
    assert answer.status_code == 422
    assert answer.headers["Content-Type"] == "application/problem+json"
    assert answer.json()["code"] == "UNSUPPORTED_TYPE"


def test_the_original_file_cannot_run_anything(client: TestClient) -> None:
    document_id = upload(client, "fr-standard.pdf").json()["id"]
    answer = client.get(f"{BASE}/{document_id}/file")
    assert answer.content == (DATASET / "fr-standard.pdf").read_bytes()
    assert answer.headers["Content-Security-Policy"].startswith("sandbox")
    assert answer.headers["Cache-Control"] == "no-store"
    assert answer.headers["X-Content-Type-Options"] == "nosniff"


def test_the_ubl_of_a_read_invoice(client: TestClient, components: Components) -> None:
    document_id = upload(client, "fr-standard.pdf").json()["id"]
    assert client.get(f"{BASE}/{document_id}/ubl").json()["type"].endswith("nothing-read")
    components.worker.run_once()
    answer = client.get(f"{BASE}/{document_id}/ubl")
    assert answer.headers["Content-Type"] == "application/xml"
    assert b"<cbc:ID>FA-2026-0042</cbc:ID>" in answer.content
    incomplete = uploaded(client, components, "missing-order.pdf")
    assert client.get(f"{BASE}/{incomplete}/ubl").status_code == 409


def test_correct_then_approve_an_invoice(client: TestClient, components: Components) -> None:
    document_id = uploaded(client, components, "missing-order.pdf")
    document = detail(client, document_id)
    assert document["status"] == "needs_review"
    assert [i["code"] for i in document["issues"]] == ["MISSING_ORDER_REFERENCE"]
    refused = client.post(f"{BASE}/{document_id}/approve", json={"version": document["version"]})
    assert refused.status_code == 409
    assert "MISSING_ORDER_REFERENCE" in refused.json()["detail"]

    fixed = {**document["invoice"], "order_numbers": ["CF26000123"]}
    corrected = client.put(
        f"{BASE}/{document_id}/invoice", json={"version": document["version"], "invoice": fixed}
    )
    assert corrected.status_code == 200
    assert corrected.json()["issues"] == []
    stale = client.post(f"{BASE}/{document_id}/approve", json={"version": document["version"]})
    assert stale.json()["type"].endswith("concurrent-change")

    approved = client.post(
        f"{BASE}/{document_id}/approve",
        json={"version": corrected.json()["version"], "comment": "PO checked"},
    )
    assert approved.json()["status"] == "ready"
    assert approved.json()["reviewed_by"] == "local"
    assert approved.json()["review_comment"] == "PO checked"


def test_reject_and_retry(client: TestClient, components: Components) -> None:
    document_id = uploaded(client, components, "credit-note.pdf")
    version = detail(client, document_id)["version"]
    refused = client.post(f"{BASE}/{document_id}/approve", json={"version": version})
    assert "credit_note" in refused.json()["detail"]
    rejected = client.post(
        f"{BASE}/{document_id}/reject", json={"version": version, "reason": "Avoir saisi à la main"}
    )
    assert rejected.json()["status"] == "rejected"
    again = client.post(
        f"{BASE}/{document_id}/reject",
        json={"version": rejected.json()["version"], "reason": "again"},
    )
    assert again.status_code == 409
    assert client.post(f"{BASE}/{document_id}/retry").status_code == 409
    components.repository.set_status(document_id, Status.FAILED, components.clock())
    assert client.post(f"{BASE}/{document_id}/retry").status_code == 204
    assert detail(client, document_id)["status"] == "queued"


def test_an_unknown_document_is_not_found(client: TestClient) -> None:
    answer = client.get(f"{BASE}/nope")
    assert answer.status_code == 404
    assert answer.json()["title"] == "Document not found"


def test_health_metrics_and_security_headers(client: TestClient, components: Components) -> None:
    uploaded(client, components, "fr-standard.pdf")
    health = client.get("/health")
    assert health.json() == {"status": "UP"}
    assert health.headers["X-Frame-Options"] == "SAMEORIGIN"
    assert "cdn.jsdelivr.net" not in health.headers["Content-Security-Policy"]
    assert "cdn.jsdelivr.net" in client.get("/docs").headers["Content-Security-Policy"]
    metrics = client.get("/metrics").text
    assert 'extractor_documents_total{method="llm",outcome="ready"}' in metrics


# ----------------------------------------------------------------------------- authentication


@pytest.fixture
def secured(components: Components) -> Iterator[TestClient]:
    verifier = TokenVerifier(ISSUER, "http://unused", keys=Keys())
    with TestClient(create_app(replace(components, verifier=verifier))) as client:
        yield client


def bearer(*roles: str) -> dict[str, str]:
    claims = {
        "iss": ISSUER,
        "exp": int(time.time()) + 60,
        "preferred_username": "clara",
        "realm_access": {"roles": list(roles)},
    }
    return {"Authorization": f"Bearer {jwt.encode(claims, KEY, algorithm='RS256')}"}


def test_the_api_needs_a_token(secured: TestClient) -> None:
    assert secured.get(BASE).status_code == 401
    assert secured.get(BASE, headers={"Authorization": "Basic eDp5"}).status_code == 401
    assert secured.get(BASE, headers={"Authorization": "Bearer junk"}).status_code == 401


def test_the_api_needs_an_accounts_payable_role(secured: TestClient) -> None:
    assert secured.get(BASE, headers=bearer("SUPPLIER")).status_code == 403
    assert secured.get(BASE, headers=bearer("AP_CLERK")).status_code == 200
    answer = secured.post(
        BASE,
        headers=bearer("ADMIN"),
        files={"file": ("a.pdf", (DATASET / "fr-standard.pdf").read_bytes())},
    )
    assert answer.status_code == 202
    assert (
        secured.get(f"{BASE}/{answer.json()['id']}", headers=bearer("ADMIN")).json()["uploaded_by"]
        == "clara"
    )


# ----------------------------------------------------------------------------- review pages


def form_of(page: str) -> dict[str, str]:
    """The fields of the review form, as a browser would send them."""
    fields = dict(re.findall(r'name="([\w-]+)"\s+value="([^"]*)"', page))
    fields.update(re.findall(r'<textarea name="([\w-]+)"[^>]*>([^<]*)</textarea>', page))
    for name, options in re.findall(r'<select name="([\w-]+)"[^>]*>(.*?)</select>', page, re.S):
        selected = re.search(r'<option value="([^"]*)" selected', options)
        fields[name] = selected.group(1) if selected else ""
    return {k: v.replace("&#39;", "'").replace("&amp;", "&") for k, v in fields.items()}


def test_review_pages_need_the_reviewer_password(client: TestClient) -> None:
    assert client.get("/review").status_code == 401
    assert client.get("/review", auth=("reviewer", "wrong")).status_code == 401
    assert client.get("/review", auth=REVIEWER).status_code == 200


def test_review_pages_are_closed_without_a_password(
    make: Callable[..., Components], settings: Settings, clock: Clock
) -> None:
    closed = make(
        settings.model_copy(update={"review_password": None}),
        clock=clock,
        reader=ReplayReader(RECORDINGS),
    )
    with TestClient(create_app(closed)) as client:
        assert client.get("/review", auth=REVIEWER).status_code == 404


def test_a_reviewer_corrects_and_approves_in_the_page(
    client: TestClient, components: Components
) -> None:
    document_id = uploaded(client, components, "missing-order.pdf")
    listing = client.get("/review", auth=REVIEWER).text
    assert document_id in listing
    page = client.get(f"/review/{document_id}", auth=REVIEWER)
    assert "MISSING_ORDER_REFERENCE" in page.text
    assert (
        client.get(f"/review/{document_id}/file", auth=REVIEWER)
        .headers["Content-Security-Policy"]
        .startswith("sandbox")
    )

    form = form_of(page.text)
    read = invoice_of(components.repository.get(document_id))
    assert read is not None
    assert form["invoice_number"] == read.invoice_number
    form.update(order_numbers="CF26000123", action="approve", comment="PO checked")
    answer = client.post(f"/review/{document_id}", data=form, auth=REVIEWER, follow_redirects=False)
    assert answer.status_code == 303
    assert "error" not in answer.headers["Location"]
    row = components.repository.get(document_id)
    assert (row.status, row.reviewed_by, row.review_comment) == (
        Status.READY,
        "reviewer",
        "PO checked",
    )


def test_a_wrong_value_in_the_page_is_explained(client: TestClient, components: Components) -> None:
    document_id = uploaded(client, components, "missing-order.pdf")
    form = form_of(client.get(f"/review/{document_id}", auth=REVIEWER).text)
    for field, value in (
        ("total_vat", "abc"),
        ("issue_date", "20/11"),
        ("line-1-order_line", "1.5"),
        ("kind", "letter"),
    ):
        answer = client.post(
            f"/review/{document_id}",
            data={**form, field: value, "action": "save"},
            auth=REVIEWER,
            follow_redirects=False,
        )
        assert answer.status_code == 303
        assert "error=" in answer.headers["Location"], field
    assert components.repository.get(document_id).reviewed_by is None


def test_approving_an_invoice_with_problems_is_refused_in_the_page(
    client: TestClient, components: Components
) -> None:
    document_id = uploaded(client, components, "missing-order.pdf")
    form = form_of(client.get(f"/review/{document_id}", auth=REVIEWER).text)
    answer = client.post(
        f"/review/{document_id}",
        data={**form, "action": "approve"},
        auth=REVIEWER,
        follow_redirects=False,
    )
    assert "MISSING_ORDER_REFERENCE" in answer.headers["Location"]
    stale = client.post(
        f"/review/{document_id}",
        data={**form, "action": "save"},
        auth=REVIEWER,
        follow_redirects=False,
    )
    assert (
        "Someone+else" in stale.headers["Location"] or "Someone%20else" in stale.headers["Location"]
    )


def test_a_reviewer_rejects_in_the_page(client: TestClient, components: Components) -> None:
    document_id = uploaded(client, components, "credit-note.pdf")
    form = form_of(client.get(f"/review/{document_id}", auth=REVIEWER).text)
    client.post(
        f"/review/{document_id}", data={**form, "action": "reject", "comment": ""}, auth=REVIEWER
    )
    row = components.repository.get(document_id)
    assert (row.status, row.review_comment) == (Status.REJECTED, "Rejected in review")


def test_the_review_form_is_protected_against_forgery(
    client: TestClient, components: Components
) -> None:
    document_id = uploaded(client, components, "missing-order.pdf")
    form = form_of(client.get(f"/review/{document_id}", auth=REVIEWER).text)
    forged = client.post(
        f"/review/{document_id}", data={**form, "token": "0" * 64, "action": "save"}, auth=REVIEWER
    )
    assert forged.status_code == 403
    unknown = client.post(
        f"/review/{document_id}", data={**form, "action": "delete"}, auth=REVIEWER
    )
    assert unknown.status_code == 400


def test_the_page_shows_the_error_it_is_given(client: TestClient, components: Components) -> None:
    document_id = uploaded(client, components, "missing-order.pdf")
    page = client.get(
        f"/review/{document_id}", params={"error": "<script>x</script>"}, auth=REVIEWER
    ).text
    assert "&lt;script&gt;x&lt;/script&gt;" in page
    assert "<script>x</script>" not in page
    assert "à vérifier" in page
