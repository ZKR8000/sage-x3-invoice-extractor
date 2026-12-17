"""The invoice as the extractor understands it, whatever the source document."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class DocumentKind(StrEnum):
    INVOICE = "invoice"
    CREDIT_NOTE = "credit_note"
    NOT_AN_INVOICE = "not_an_invoice"
    MULTIPLE_INVOICES = "multiple_invoices"
    UNREADABLE = "unreadable"


class Source(StrEnum):
    """Where the data comes from. Factur-X data is the supplier's own XML, not a reading."""

    FACTURX = "facturx"
    LLM = "llm"


class Severity(StrEnum):
    """A blocking issue stops automatic sending; a rejecting one stops the document altogether."""

    BLOCKING = "blocking"
    REJECTING = "rejecting"


class Issue(BaseModel):
    """Something a person must look at before the invoice can go on."""

    model_config = ConfigDict(frozen=True)

    code: str
    message: str
    field: str | None = None
    severity: Severity = Severity.BLOCKING


class Party(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str | None = None
    siren: str | None = None


class Line(BaseModel):
    model_config = ConfigDict(frozen=True)

    line_number: int
    item_code: str | None = None
    description: str | None = None
    quantity: Decimal | None = None
    unit_price: Decimal | None = None
    net_amount: Decimal | None = None
    vat_rate: Decimal | None = None
    order_line: int | None = None


class ExtractedInvoice(BaseModel):
    """Everything read from one document. A field is None when it could not be read reliably."""

    model_config = ConfigDict(frozen=True)

    kind: DocumentKind
    source: Source
    invoice_number: str | None = None
    issue_date: date | None = None
    due_date: date | None = None
    currency: str | None = None
    supplier: Party = Field(default_factory=Party)
    buyer: Party = Field(default_factory=Party)
    order_numbers: tuple[str, ...] = ()
    lines: tuple[Line, ...] = ()
    total_excl_vat: Decimal | None = None
    total_vat: Decimal | None = None
    total_incl_vat: Decimal | None = None
    document_allowance: Decimal | None = None

    @property
    def order_number(self) -> str | None:
        """The order the invoice refers to, when there is exactly one."""
        return self.order_numbers[0] if len(self.order_numbers) == 1 else None
