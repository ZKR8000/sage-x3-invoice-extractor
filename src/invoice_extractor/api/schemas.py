"""Shapes of the API's answers and requests."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from invoice_extractor.domain.model import ExtractedInvoice, Issue
from invoice_extractor.persistence.repository import invoice_of, issues_of
from invoice_extractor.persistence.tables import DocumentRow, Status


class DocumentSummary(BaseModel):
    id: str
    file_name: str
    status: Status
    method: str | None
    invoice_number: str | None
    supplier: str | None
    issues: int
    cost_usd: str
    uploaded_by: str
    created_at: datetime

    @classmethod
    def of(cls, row: DocumentRow) -> DocumentSummary:
        invoice = invoice_of(row)
        return cls(
            id=row.id,
            file_name=row.file_name,
            status=row.status,
            method=row.method,
            invoice_number=invoice.invoice_number if invoice else None,
            supplier=invoice.supplier.name if invoice else None,
            issues=len(issues_of(row)),
            cost_usd=str(row.cost_usd),
            uploaded_by=row.uploaded_by,
            created_at=row.created_at,
        )


class DocumentDetail(BaseModel):
    id: str
    version: int
    file_name: str
    media_type: str
    pages: int
    is_scan: bool
    has_facturx: bool
    status: Status
    method: str | None
    invoice: ExtractedInvoice | None
    issues: list[Issue]
    model_calls: list[dict[str, Any]]
    cost_usd: str
    attempts: int
    next_attempt_at: datetime
    last_error: str | None
    uploaded_by: str
    created_at: datetime
    reviewed_by: str | None
    reviewed_at: datetime | None
    review_comment: str | None
    hub_invoice_id: str | None
    exported_at: datetime | None

    @classmethod
    def of(cls, row: DocumentRow) -> DocumentDetail:
        return cls(
            id=row.id,
            version=row.version,
            file_name=row.file_name,
            media_type=row.media_type,
            pages=row.pages,
            is_scan=row.is_scan,
            has_facturx=row.has_facturx,
            status=row.status,
            method=row.method,
            invoice=invoice_of(row),
            issues=list(issues_of(row)),
            model_calls=json.loads(row.usages_json),
            cost_usd=str(row.cost_usd),
            attempts=row.attempts,
            next_attempt_at=row.next_attempt_at,
            last_error=row.last_error,
            uploaded_by=row.uploaded_by,
            created_at=row.created_at,
            reviewed_by=row.reviewed_by,
            reviewed_at=row.reviewed_at,
            review_comment=row.review_comment,
            hub_invoice_id=row.hub_invoice_id,
            exported_at=row.exported_at,
        )


class UploadAnswer(BaseModel):
    id: str
    status: Status
    duplicate: bool


class Correction(BaseModel):
    version: int
    invoice: ExtractedInvoice


class Approval(BaseModel):
    version: int
    comment: str | None = Field(default=None, max_length=2000)


class Rejection(BaseModel):
    version: int
    reason: str = Field(min_length=3, max_length=2000)
