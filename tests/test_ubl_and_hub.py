import json
from collections.abc import Iterator
from decimal import Decimal

import httpx
import pytest
import respx
from defusedxml import ElementTree

from invoice_extractor.export.hub import HubClient, HubOutcome, HubUnavailableError
from invoice_extractor.export.ubl import IncompleteInvoiceError, to_ubl
from tests.conftest import invoice, line

NS = {
    "": "urn:oasis:names:specification:ubl:schema:xsd:Invoice-2",
    "cac": "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2",
    "cbc": "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2",
}
HUB = "http://hub.test/api/v1/invoices"
TOKEN = "http://idp.test/token"


def text(element: object, path: str) -> str | None:
    found = element.find(path, NS)  # type: ignore[attr-defined]
    return None if found is None else found.text


# ----------------------------------------------------------------------------- UBL


def test_writes_what_the_hub_reads() -> None:
    """The paths are those of the hub's UblInvoiceParser."""
    root = ElementTree.fromstring(to_ubl(invoice()))
    assert text(root, "cbc:ID") == "FA-2026-0042"
    assert text(root, "cbc:IssueDate") == "2026-11-20"
    assert text(root, "cbc:DueDate") == "2026-12-20"
    assert text(root, "cbc:DocumentCurrencyCode") == "EUR"
    assert text(root, "cac:OrderReference/cbc:ID") == "CF26000123"
    supplier = "cac:AccountingSupplierParty/cac:Party/cac:PartyLegalEntity/"
    assert text(root, supplier + "cbc:CompanyID") == "123456782"
    assert text(root, supplier + "cbc:RegistrationName") == "Cartonnages du Centre SA"
    customer = "cac:AccountingCustomerParty/cac:Party/cac:PartyLegalEntity/cbc:CompanyID"
    assert text(root, customer) == "987654324"
    assert text(root, "cac:LegalMonetaryTotal/cbc:TaxExclusiveAmount") == "195.00"
    assert text(root, "cac:TaxTotal/cbc:TaxAmount") == "39.00"
    assert text(root, "cac:LegalMonetaryTotal/cbc:TaxInclusiveAmount") == "234.00"
    lines = root.findall("cac:InvoiceLine", NS)
    assert [text(x, "cbc:ID") for x in lines] == ["1", "2"]
    assert [text(x, "cac:OrderLineReference/cbc:LineID") for x in lines] == ["1000", "2000"]
    assert [text(x, "cac:Item/cac:SellersItemIdentification/cbc:ID") for x in lines] == [
        "EMB-0001",
        "ETQ-0003",
    ]
    assert text(lines[1], "cbc:InvoicedQuantity") == "2000"
    assert text(lines[1], "cac:Price/cbc:PriceAmount") == "0.035"
    assert text(lines[1], "cbc:LineExtensionAmount") == "70.00"
    assert text(lines[1], "cac:Item/cac:ClassifiedTaxCategory/cbc:Percent") == "20"


def test_a_zero_rate_line_has_the_zero_rated_category() -> None:
    zero = invoice(lines=(line(0, vat_rate=Decimal(0)),))
    root = ElementTree.fromstring(to_ubl(zero))
    assert text(root, "cac:InvoiceLine/cac:Item/cac:ClassifiedTaxCategory/cbc:ID") == "Z"


def test_refuses_to_write_an_incomplete_invoice() -> None:
    with pytest.raises(IncompleteInvoiceError) as error:
        to_ubl(invoice(order_numbers=(), total_vat=None))
    assert "order" in str(error.value)
    assert "total_vat" in str(error.value)


def test_escapes_text_from_the_document() -> None:
    hostile = invoice(supplier=invoice().supplier.model_copy(update={"name": "A&B <x>"}))
    root = ElementTree.fromstring(to_ubl(hostile))
    path = "cac:AccountingSupplierParty/cac:Party/cac:PartyLegalEntity/cbc:RegistrationName"
    assert text(root, path) == "A&B <x>"


# ----------------------------------------------------------------------------- hub client


def hub(http: httpx.Client) -> HubClient:
    return HubClient(http, HUB, TOKEN, "invoice-extractor", "secret")


@pytest.fixture
def idp() -> Iterator[respx.Router]:
    with respx.mock(assert_all_called=False) as router:
        router.post(TOKEN).respond(200, json={"access_token": "t1", "expires_in": 300})
        yield router


def test_an_accepted_invoice_returns_its_hub_id(idp: respx.Router) -> None:
    route = idp.post(HUB).respond(202, json={"id": "hub-42"})
    result = hub(httpx.Client()).send(b"<Invoice/>")
    assert (result.outcome, result.hub_invoice_id) == (HubOutcome.ACCEPTED, "hub-42")
    request = route.calls.last.request
    assert request.headers["Authorization"] == "Bearer t1"
    assert request.headers["Content-Type"] == "application/xml"


def test_the_service_token_is_reused_until_it_expires(idp: respx.Router) -> None:
    idp.post(HUB).respond(202, json={"id": "x"})
    client = hub(httpx.Client())
    client.send(b"<Invoice/>")
    client.send(b"<Invoice/>")
    assert idp.routes[0].call_count == 1


def test_a_rejected_token_is_renewed_once(idp: respx.Router) -> None:
    idp.post(HUB).mock(side_effect=[httpx.Response(401), httpx.Response(202, json={"id": "x"})])
    assert hub(httpx.Client()).send(b"<Invoice/>").outcome is HubOutcome.ACCEPTED
    assert idp.routes[0].call_count == 2


def test_an_invoice_already_in_the_hub_is_a_duplicate(idp: respx.Router) -> None:
    idp.post(HUB).respond(409, json={"detail": "duplicate"})
    assert hub(httpx.Client()).send(b"<Invoice/>").outcome is HubOutcome.DUPLICATE


def test_a_refusal_carries_the_hub_errors(idp: respx.Router) -> None:
    body = {
        "invoiceId": "hub-7",
        "errors": [{"code": "UNKNOWN_ORDER", "field": "order", "message": "No such order"}],
    }
    idp.post(HUB).respond(
        422, content=json.dumps(body), headers={"Content-Type": "application/problem+json"}
    )
    result = hub(httpx.Client()).send(b"<Invoice/>")
    assert result.outcome is HubOutcome.REFUSED
    assert result.hub_invoice_id == "hub-7"
    assert result.errors == ("UNKNOWN_ORDER: No such order",)


def test_a_refusal_without_details_keeps_the_text(idp: respx.Router) -> None:
    idp.post(HUB).respond(400, text="Bad XML")
    assert hub(httpx.Client()).send(b"<Invoice/>").errors == ("Bad XML",)


@pytest.mark.parametrize("status", [500, 503, 429])
def test_a_server_error_is_retried_later(idp: respx.Router, status: int) -> None:
    idp.post(HUB).respond(status)
    with pytest.raises(HubUnavailableError):
        hub(httpx.Client()).send(b"<Invoice/>")


def test_an_unreachable_hub_is_retried_later(idp: respx.Router) -> None:
    idp.post(HUB).mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(HubUnavailableError, match="cannot be reached"):
        hub(httpx.Client()).send(b"<Invoice/>")


def test_no_service_token_means_retry_later() -> None:
    with respx.mock() as router:
        router.post(TOKEN).respond(401)
        with pytest.raises(HubUnavailableError, match="No service token"):
            hub(httpx.Client()).send(b"<Invoice/>")
    with respx.mock() as router:
        router.post(TOKEN).mock(side_effect=httpx.ConnectTimeout("slow"))
        with pytest.raises(HubUnavailableError, match="identity provider"):
            hub(httpx.Client()).send(b"<Invoice/>")
