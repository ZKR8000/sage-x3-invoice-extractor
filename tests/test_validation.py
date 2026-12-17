from datetime import date
from decimal import Decimal

import pytest

from invoice_extractor.domain.decision import Decision, decide
from invoice_extractor.domain.model import DocumentKind, Issue, Party, Severity
from invoice_extractor.domain.validation import check, vat_of
from tests.conftest import TODAY, invoice, line


def codes(**changes: object) -> list[str]:
    return [issue.code for issue in check(invoice(**changes), TODAY)]


def test_a_correct_invoice_passes_every_check() -> None:
    assert check(invoice(), TODAY) == []
    assert decide([]) is Decision.SEND


@pytest.mark.parametrize(
    ("kind", "code"),
    [
        (DocumentKind.NOT_AN_INVOICE, "NOT_AN_INVOICE"),
        (DocumentKind.MULTIPLE_INVOICES, "MULTIPLE_INVOICES"),
        (DocumentKind.UNREADABLE, "UNREADABLE"),
    ],
)
def test_what_is_not_one_invoice_is_rejected(kind: DocumentKind, code: str) -> None:
    issues = check(invoice(kind=kind), TODAY)
    assert [i.code for i in issues] == [code]
    assert issues[0].severity is Severity.REJECTING
    assert decide(issues) is Decision.REJECT


def test_a_credit_note_goes_to_a_person() -> None:
    assert codes(kind=DocumentKind.CREDIT_NOTE) == ["CREDIT_NOTE"]


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"invoice_number": None}, "MISSING_NUMBER"),
        ({"issue_date": None}, "MISSING_ISSUE_DATE"),
        ({"issue_date": date(2026, 12, 18)}, "ISSUE_DATE_IN_FUTURE"),
        ({"due_date": date(2026, 11, 1)}, "DUE_BEFORE_ISSUE"),
        ({"currency": None}, "MISSING_CURRENCY"),
        ({"supplier": Party(name="X", siren="123456789")}, "INVALID_SUPPLIER_SIREN"),
        ({"buyer": Party(name="Y", siren="98765432")}, "INVALID_BUYER_SIREN"),
        ({"order_numbers": ()}, "MISSING_ORDER_REFERENCE"),
        ({"order_numbers": ("CF1", "CF2")}, "SEVERAL_ORDERS"),
        ({"lines": ()}, "NO_LINES"),
        ({"total_incl_vat": None}, "MISSING_TOTALS"),
        ({"total_excl_vat": Decimal("196.00")}, "TOTAL_EXCL_VAT_MISMATCH"),
        ({"total_vat": Decimal("38.99")}, "VAT_MISMATCH"),
        ({"total_incl_vat": Decimal("243.00")}, "TOTAL_INCL_VAT_MISMATCH"),
    ],
)
def test_header_and_total_checks(changes: dict[str, object], expected: str) -> None:
    assert expected in codes(**changes)


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"quantity": None}, "INCOMPLETE_LINE"),
        ({"quantity": Decimal(0), "net_amount": Decimal(0)}, "NON_POSITIVE_QUANTITY"),
        ({"unit_price": Decimal("-1.25")}, "NEGATIVE_PRICE"),
        ({"net_amount": Decimal("125.50")}, "LINE_AMOUNT_MISMATCH"),
        ({"vat_rate": Decimal(19)}, "UNKNOWN_VAT_RATE"),
        ({"order_line": None}, "MISSING_ORDER_LINE"),
    ],
)
def test_line_checks(changes: dict[str, object], expected: str) -> None:
    lines = (line(0, **changes), line(1))
    issues = check(invoice(lines=lines), TODAY)
    assert expected in [i.code for i in issues]
    assert any(i.field and i.field.startswith("lines[1]") for i in issues if i.code == expected)


def test_a_line_amount_rounded_to_the_cent_is_accepted() -> None:
    rounded = line(0, quantity=Decimal(3), unit_price=Decimal("0.333"), net_amount=Decimal("1.00"))
    assert "LINE_AMOUNT_MISMATCH" not in [i.code for i in check(invoice(lines=(rounded,)), TODAY)]


def test_a_document_allowance_is_shown_to_a_person() -> None:
    discounted = invoice(
        document_allowance=Decimal("-15.00"),
        total_excl_vat=Decimal("180.00"),
        total_vat=Decimal("36.00"),
        total_incl_vat=Decimal("216.00"),
    )
    assert "DOCUMENT_ALLOWANCE" in [i.code for i in check(discounted, TODAY)]


def test_vat_is_rounded_per_rate_then_added() -> None:
    lines = (
        line(0, net_amount=Decimal("10.05"), vat_rate=Decimal("5.5")),
        line(1, net_amount=Decimal("10.05"), vat_rate=Decimal("20")),
    )
    assert vat_of(lines) == Decimal("0.55") + Decimal("2.01")
    assert vat_of((line(0, vat_rate=None),)) is None


def test_any_issue_means_a_person_decides() -> None:
    assert decide([Issue(code="X", message="x")]) is Decision.REVIEW
