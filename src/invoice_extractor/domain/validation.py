"""Business checks of an extracted invoice: what a careful accounts payable clerk would check
before entering it, and what the hub would refuse."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from invoice_extractor.domain.model import DocumentKind, ExtractedInvoice, Issue, Line, Severity
from invoice_extractor.domain.siren import is_valid_siren

CENT = Decimal("0.01")
ALLOWED_VAT_RATES = frozenset(Decimal(r) for r in ("20", "10", "5.5", "2.1", "0"))
_REJECTED_KINDS = {
    DocumentKind.NOT_AN_INVOICE: "The document is not an invoice",
    DocumentKind.MULTIPLE_INVOICES: "The document holds several invoices; send them one by one",
    DocumentKind.UNREADABLE: "The document cannot be read",
}


def check(invoice: ExtractedInvoice, today: date) -> list[Issue]:
    """Every problem found, in a stable order. An empty list means the invoice can go on."""
    if invoice.kind in _REJECTED_KINDS:
        return [
            Issue(
                code=invoice.kind.name,
                message=_REJECTED_KINDS[invoice.kind],
                severity=Severity.REJECTING,
            )
        ]
    issues: list[Issue] = []
    if invoice.kind is DocumentKind.CREDIT_NOTE:
        issues.append(
            Issue(
                code="CREDIT_NOTE",
                message="Credit notes are not handled by the hub yet; enter it by hand",
            )
        )
    issues += _header(invoice, today)
    issues += _lines(invoice.lines)
    issues += _totals(invoice)
    return issues


def _header(invoice: ExtractedInvoice, today: date) -> list[Issue]:
    issues: list[Issue] = []
    if not invoice.invoice_number:
        issues.append(
            Issue(code="MISSING_NUMBER", field="invoice_number", message="No invoice number")
        )
    if invoice.issue_date is None:
        issues.append(Issue(code="MISSING_ISSUE_DATE", field="issue_date", message="No issue date"))
    elif invoice.issue_date > today:
        issues.append(
            Issue(
                code="ISSUE_DATE_IN_FUTURE",
                field="issue_date",
                message=f"Issued on {invoice.issue_date}, in the future",
            )
        )
    if invoice.issue_date and invoice.due_date and invoice.due_date < invoice.issue_date:
        issues.append(
            Issue(code="DUE_BEFORE_ISSUE", field="due_date", message="Due before it was issued")
        )
    if not invoice.currency:
        issues.append(Issue(code="MISSING_CURRENCY", field="currency", message="No currency"))
    for role, party in (("supplier", invoice.supplier), ("buyer", invoice.buyer)):
        if not party.siren or not is_valid_siren(party.siren):
            issues.append(
                Issue(
                    code=f"INVALID_{role.upper()}_SIREN",
                    field=f"{role}.siren",
                    message=f"No valid SIREN for the {role}",
                )
            )
    if not invoice.order_numbers:
        issues.append(
            Issue(
                code="MISSING_ORDER_REFERENCE",
                field="order_numbers",
                message="No purchase order number: the hub could not match it",
            )
        )
    elif len(invoice.order_numbers) > 1:
        issues.append(
            Issue(
                code="SEVERAL_ORDERS",
                field="order_numbers",
                message="The invoice refers to several purchase orders; the hub "
                "matches one order per invoice",
            )
        )
    if invoice.document_allowance:
        issues.append(
            Issue(
                code="DOCUMENT_ALLOWANCE",
                field="document_allowance",
                message="A discount or charge applies to the whole invoice; the hub "
                "does not handle it",
            )
        )
    return issues


def _lines(lines: tuple[Line, ...]) -> list[Issue]:
    if not lines:
        return [Issue(code="NO_LINES", field="lines", message="No invoice line")]
    issues: list[Issue] = []
    for line in lines:
        at = f"lines[{line.line_number}]"
        if line.quantity is None or line.unit_price is None or line.net_amount is None:
            issues.append(
                Issue(
                    code="INCOMPLETE_LINE",
                    field=at,
                    message=f"Line {line.line_number} lacks a quantity, a price or an amount",
                )
            )
            continue
        if line.quantity <= 0:
            issues.append(
                Issue(
                    code="NON_POSITIVE_QUANTITY",
                    field=at,
                    message=f"Line {line.line_number}: quantity {line.quantity}",
                )
            )
        if line.unit_price < 0:
            issues.append(
                Issue(
                    code="NEGATIVE_PRICE",
                    field=at,
                    message=f"Line {line.line_number}: negative price",
                )
            )
        expected = (line.quantity * line.unit_price).quantize(CENT, ROUND_HALF_UP)
        if expected != line.net_amount:
            issues.append(
                Issue(
                    code="LINE_AMOUNT_MISMATCH",
                    field=at,
                    message=f"Line {line.line_number}: {line.quantity} x "
                    f"{line.unit_price} = {expected}, not {line.net_amount}",
                )
            )
        if line.vat_rate is None or line.vat_rate not in ALLOWED_VAT_RATES:
            issues.append(
                Issue(
                    code="UNKNOWN_VAT_RATE",
                    field=at,
                    message=f"Line {line.line_number}: VAT rate {line.vat_rate}",
                )
            )
        if line.order_line is None:
            issues.append(
                Issue(
                    code="MISSING_ORDER_LINE",
                    field=at,
                    message=f"Line {line.line_number}: no order line reference",
                )
            )
    return issues


def _totals(invoice: ExtractedInvoice) -> list[Issue]:
    excl, vat, incl = invoice.total_excl_vat, invoice.total_vat, invoice.total_incl_vat
    if excl is None or vat is None or incl is None:
        return [Issue(code="MISSING_TOTALS", field="totals", message="Totals are missing")]
    issues: list[Issue] = []
    complete = [line for line in invoice.lines if line.net_amount is not None]
    if complete and len(complete) == len(invoice.lines):
        lines_total = sum((line.net_amount for line in complete if line.net_amount), Decimal(0))
        if lines_total != excl:
            issues.append(
                Issue(
                    code="TOTAL_EXCL_VAT_MISMATCH",
                    field="total_excl_vat",
                    message=f"Lines add up to {lines_total}, total says {excl}",
                )
            )
        expected_vat = vat_of(invoice.lines)
        if expected_vat is not None and expected_vat != vat:
            issues.append(
                Issue(
                    code="VAT_MISMATCH",
                    field="total_vat",
                    message=f"VAT by rate adds up to {expected_vat}, total says {vat}",
                )
            )
    if excl + vat != incl:
        issues.append(
            Issue(
                code="TOTAL_INCL_VAT_MISMATCH",
                field="total_incl_vat",
                message=f"{excl} + {vat} ≠ {incl}",
            )
        )
    return issues


def vat_of(lines: tuple[Line, ...]) -> Decimal | None:
    """VAT the way the hub computes it: per rate, on the sum of the lines, rounded half up."""
    bases: dict[Decimal, Decimal] = defaultdict(Decimal)
    for line in lines:
        if line.vat_rate is None or line.net_amount is None:
            return None
        bases[line.vat_rate] += line.net_amount
    return sum(
        ((base * rate / 100).quantize(CENT, ROUND_HALF_UP) for rate, base in bases.items()),
        Decimal(0),
    )
