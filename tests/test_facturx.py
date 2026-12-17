from datetime import date
from decimal import Decimal

import pytest
from evaluation.cases import CASES
from evaluation.generate import cii

from invoice_extractor.domain.model import DocumentKind, Source
from invoice_extractor.reading.facturx import UnreadableFacturXError, parse

SPEC = next(case.spec for case in CASES if case.id == "facturx")


def test_reads_every_field_from_the_cii_xml() -> None:
    invoice = parse(cii(SPEC))
    assert invoice.kind is DocumentKind.INVOICE
    assert invoice.source is Source.FACTURX
    assert invoice.invoice_number == SPEC.number
    assert invoice.issue_date == SPEC.issue_date
    assert invoice.due_date == SPEC.due_date
    assert invoice.currency == "EUR"
    assert invoice.supplier.siren == SPEC.supplier.siren
    assert invoice.buyer.siren == SPEC.buyer.siren
    assert invoice.order_numbers == SPEC.order_numbers
    assert [line.order_line for line in invoice.lines] == [i.order_line for i in SPEC.items]
    assert invoice.total_incl_vat == Decimal("234.00")


def test_a_credit_note_type_code() -> None:
    xml = cii(SPEC).replace(b"<ram:TypeCode>380<", b"<ram:TypeCode>381<")
    assert parse(xml).kind is DocumentKind.CREDIT_NOTE


@pytest.mark.parametrize("code", [b"384", b"389", b"751", b""])
def test_a_document_type_the_hub_does_not_handle_is_not_read_as_an_invoice(code: bytes) -> None:
    xml = cii(SPEC).replace(b"<ram:TypeCode>380<", b"<ram:TypeCode>" + code + b"<")
    with pytest.raises(UnreadableFacturXError, match="type code"):
        parse(xml)


def test_a_price_for_a_basis_quantity_is_divided() -> None:
    xml = cii(SPEC).replace(
        b"<ram:ChargeAmount>0.035</ram:ChargeAmount>",
        b'<ram:ChargeAmount>35</ram:ChargeAmount><ram:BasisQuantity unitCode="C62">1000'
        b"</ram:BasisQuantity>",
    )
    assert parse(xml).lines[1].unit_price == Decimal("0.035")


def test_a_date_not_in_format_102_makes_the_xml_unreadable() -> None:
    assert parse(cii(SPEC)).issue_date == date(2026, 11, 20)
    xml = cii(SPEC).replace(b'format="102">20261120<', b'format="102">2026-11-20<')
    with pytest.raises(UnreadableFacturXError, match="format 102"):
        parse(xml)


@pytest.mark.parametrize(
    "xml",
    [
        cii(SPEC)[:-120],
        b"<invoice/>",
        b'<!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><x>&e;</x>',
    ],
)
def test_refuses_what_is_not_a_readable_cii_invoice(xml: bytes) -> None:
    with pytest.raises(UnreadableFacturXError):
        parse(xml)
