"""Two independent readings of a scan must agree. A scan has no text layer to check the reading
against, so a second model reads it and every field that matters is compared."""

from __future__ import annotations

from invoice_extractor.domain.model import ExtractedInvoice, Issue


def disagreements(first: ExtractedInvoice, second: ExtractedInvoice) -> list[Issue]:
    issues = []
    header = {
        "invoice_number": (first.invoice_number, second.invoice_number),
        "issue_date": (first.issue_date, second.issue_date),
        "supplier.siren": (first.supplier.siren, second.supplier.siren),
        "buyer.siren": (first.buyer.siren, second.buyer.siren),
        "order_numbers": (first.order_numbers, second.order_numbers),
        "total_excl_vat": (first.total_excl_vat, second.total_excl_vat),
        "total_vat": (first.total_vat, second.total_vat),
        "total_incl_vat": (first.total_incl_vat, second.total_incl_vat),
        "lines": (len(first.lines), len(second.lines)),
    }
    for field, (a, b) in header.items():
        if a != b:
            issues.append(_issue(field, a, b))
    for a_line, b_line in zip(first.lines, second.lines, strict=False):
        for name in ("quantity", "unit_price", "net_amount", "vat_rate", "order_line"):
            a, b = getattr(a_line, name), getattr(b_line, name)
            if a != b:
                issues.append(_issue(f"lines[{a_line.line_number}].{name}", a, b))
    return issues


def _issue(field: str, first: object, second: object) -> Issue:
    return Issue(
        code="READINGS_DISAGREE",
        field=field,
        message=f"{field}: the two readings differ ({first} / {second})",
    )
