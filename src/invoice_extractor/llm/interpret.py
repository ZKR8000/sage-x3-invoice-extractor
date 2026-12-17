"""Turns the model's transcription into an invoice, and checks it against the document.

The model transcribes; this module decides what the text means (numbers, dates, identifiers) and
whether the transcription can be trusted (each value must be found in the document's text).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from invoice_extractor.domain.dates import UnreadableDateError, parse_date
from invoice_extractor.domain.model import (
    DocumentKind,
    ExtractedInvoice,
    Issue,
    Line,
    Party,
    Source,
)
from invoice_extractor.domain.numbers import NumberFormat, UnreadableNumberError, parse_decimal
from invoice_extractor.domain.siren import siren_from
from invoice_extractor.llm.schema import Printed, RawExtraction
from invoice_extractor.reading.document import IncomingDocument, normalize_for_match

_CURRENCY_SYMBOLS = {
    "€": "EUR",
    "EURO": "EUR",
    "EUROS": "EUR",
    "£": "GBP",
    "US$": "USD",
    "CHF": "CHF",
}


@dataclass(frozen=True)
class Interpretation:
    invoice: ExtractedInvoice
    issues: tuple[Issue, ...]


def interpret(raw: RawExtraction, document: IncomingDocument) -> Interpretation:
    reader = _Reader(NumberFormat(raw.number_format))
    lines = tuple(
        Line(
            line_number=index,
            item_code=raw_line.item_code.strip() or None,
            description=raw_line.description.strip() or None,
            quantity=reader.decimal(f"lines[{index}].quantity", raw_line.quantity),
            unit_price=reader.decimal(f"lines[{index}].unit_price", raw_line.unit_price),
            net_amount=reader.decimal(f"lines[{index}].net_amount", raw_line.net_amount),
            vat_rate=reader.decimal(f"lines[{index}].vat_rate", raw_line.vat_rate),
            order_line=_order_line(raw_line.order_line_reference),
        )
        for index, raw_line in enumerate(raw.lines, start=1)
    )
    invoice = ExtractedInvoice(
        kind=DocumentKind(raw.document_kind),
        source=Source.LLM,
        invoice_number=raw.invoice_number.value.strip() or None,
        issue_date=reader.date("issue_date", raw.issue_date.value),
        due_date=reader.date("due_date", raw.due_date.value),
        currency=reader.currency(raw.currency.value),
        supplier=Party(
            name=raw.supplier_name.value.strip() or None,
            siren=siren_from(raw.supplier_identifier.value),
        ),
        buyer=Party(
            name=raw.buyer_name.value.strip() or None,
            siren=siren_from(raw.buyer_identifier.value),
        ),
        order_numbers=tuple(
            dict.fromkeys(o.value.strip() for o in raw.order_numbers if o.value.strip())
        ),
        lines=lines,
        total_excl_vat=reader.decimal("total_excl_vat", raw.total_excl_vat.value),
        total_vat=reader.decimal("total_vat", raw.total_vat.value),
        total_incl_vat=reader.decimal("total_incl_vat", raw.total_incl_vat.value),
        document_allowance=reader.decimal("document_allowance", raw.document_allowance.value),
    )
    issues = list(reader.issues)
    if raw.contains_instructions_to_ai:
        issues.append(
            Issue(
                code="INSTRUCTIONS_IN_DOCUMENT",
                message="The document contains text addressed to an AI: check it by hand",
            )
        )
    if not document.is_scan:
        issues += _unsupported_values(raw, document.text)
    return Interpretation(invoice=invoice, issues=tuple(issues))


class _Reader:
    """Parses printed values, collecting what cannot be read instead of failing."""

    def __init__(self, number_format: NumberFormat) -> None:
        self.number_format = number_format
        self.issues: list[Issue] = []

    def decimal(self, field: str, text: str) -> Decimal | None:
        if not text.strip():
            return None
        try:
            return parse_decimal(text, self.number_format)
        except UnreadableNumberError as e:
            self.issues.append(Issue(code="UNREADABLE_NUMBER", field=field, message=str(e)))
            return None

    def date(self, field: str, text: str) -> date | None:
        if not text.strip():
            return None
        try:
            return parse_date(text, self.number_format)
        except UnreadableDateError as e:
            self.issues.append(Issue(code="UNREADABLE_DATE", field=field, message=str(e)))
            return None

    def currency(self, text: str) -> str | None:
        value = text.strip().upper()
        if not value:
            return None
        if re.fullmatch(r"[A-Z]{3}", value):
            return value
        if value in _CURRENCY_SYMBOLS:
            return _CURRENCY_SYMBOLS[value]
        self.issues.append(
            Issue(code="UNREADABLE_CURRENCY", field="currency", message=f"Currency {text!r}")
        )
        return None


def _order_line(text: str) -> int | None:
    digits = text.strip()
    return int(digits) if digits.isdigit() else None


def _unsupported_values(raw: RawExtraction, text: str) -> list[Issue]:
    """Values the model reported that cannot be found in the document's text layer.

    Each header value must appear in its quote, and the quote in the document. Each line amount
    must appear in the document. A value that is not there was invented or misread.
    """
    document = normalize_for_match(text)
    issues = []
    fields: dict[str, Printed] = {
        "invoice_number": raw.invoice_number,
        "issue_date": raw.issue_date,
        "due_date": raw.due_date,
        "supplier_identifier": raw.supplier_identifier,
        "buyer_identifier": raw.buyer_identifier,
        "total_excl_vat": raw.total_excl_vat,
        "total_vat": raw.total_vat,
        "total_incl_vat": raw.total_incl_vat,
        "document_allowance": raw.document_allowance,
    }
    fields.update({f"order_numbers[{i}]": o for i, o in enumerate(raw.order_numbers, start=1)})
    for field, printed in fields.items():
        value, quote = normalize_for_match(printed.value), normalize_for_match(printed.quote)
        if value and (value not in quote or quote not in document):
            issues.append(
                Issue(
                    code="NOT_FOUND_IN_DOCUMENT",
                    field=field,
                    message=f"{field}: {printed.value!r} is not printed in the document",
                )
            )
    for index, line in enumerate(raw.lines, start=1):
        for name in ("quantity", "unit_price", "net_amount"):
            value = normalize_for_match(getattr(line, name))
            if value and value not in document:
                issues.append(
                    Issue(
                        code="NOT_FOUND_IN_DOCUMENT",
                        field=f"lines[{index}].{name}",
                        message=f"Line {index}: {name} {getattr(line, name)!r} is not printed "
                        "in the document",
                    )
                )
    return issues
