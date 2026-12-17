"""What a person can do with a document: correct the reading, approve it, reject it, retry it.

A person who corrects a reading takes responsibility for it, so the reading issues (value not
found, disagreement between readings, instructions in the document) are cleared; the business
checks run again on the corrected invoice and must all pass before it can be approved.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime

from invoice_extractor.domain import validation
from invoice_extractor.domain.model import DocumentKind, ExtractedInvoice, Issue, Source
from invoice_extractor.export.ubl import IncompleteInvoiceError, to_ubl
from invoice_extractor.persistence.repository import Repository, invoice_of, issues_of
from invoice_extractor.persistence.tables import DocumentRow, Status


class ReviewRefusedError(Exception):
    """The action is not possible in the document's current state."""


class ReviewService:
    def __init__(self, repository: Repository, clock: Callable[[], datetime]) -> None:
        self._repository = repository
        self._clock = clock

    def correct(
        self, document_id: str, version: int, invoice: ExtractedInvoice, user: str
    ) -> DocumentRow:
        row = self._expect(document_id, Status.NEEDS_REVIEW)
        issues = tuple(self._checks(invoice))
        return self._repository.save_review(
            document_id,
            expected_version=version,
            invoice=invoice,
            issues=issues,
            status=Status.NEEDS_REVIEW,
            user=user,
            comment=row.review_comment,
            now=self._clock(),
        )

    def approve(
        self, document_id: str, version: int, user: str, comment: str | None
    ) -> DocumentRow:
        row = self._expect(document_id, Status.NEEDS_REVIEW)
        invoice = invoice_of(row)
        if invoice is None:
            raise ReviewRefusedError("Nothing was read: enter the invoice before approving it")
        if invoice.kind is not DocumentKind.INVOICE:
            raise ReviewRefusedError(f"A {invoice.kind.value} cannot be sent to the hub")
        problems = self._checks(invoice)
        if problems:
            raise ReviewRefusedError(
                "Correct these first: " + ", ".join(sorted({p.code for p in problems}))
            )
        return self._repository.save_review(
            document_id,
            expected_version=version,
            invoice=invoice,
            issues=(),
            status=Status.READY,
            user=user,
            comment=comment,
            now=self._clock(),
        )

    def reject(self, document_id: str, version: int, user: str, reason: str) -> DocumentRow:
        row = self._repository.get(document_id)
        if row.status not in (Status.NEEDS_REVIEW, Status.READY, Status.FAILED):
            raise ReviewRefusedError(f"A document in status {row.status.value} cannot be rejected")
        invoice = invoice_of(row) or ExtractedInvoice(
            kind=DocumentKind.UNREADABLE, source=_source(row)
        )
        return self._repository.save_review(
            document_id,
            expected_version=version,
            invoice=invoice,
            issues=issues_of(row),
            status=Status.REJECTED,
            user=user,
            comment=reason,
            now=self._clock(),
        )

    def retry(self, document_id: str) -> None:
        self._expect(document_id, Status.FAILED)
        now = self._clock()
        self._repository.set_status(
            document_id, Status.QUEUED, now, attempts=0, next_attempt_at=now
        )

    def _expect(self, document_id: str, status: Status) -> DocumentRow:
        row = self._repository.get(document_id)
        if row.status is not status:
            raise ReviewRefusedError(
                f"The document is {row.status.value}, not {status.value}: reload it"
            )
        return row

    def _checks(self, invoice: ExtractedInvoice) -> list[Issue]:
        issues = validation.check(invoice, self._today())
        if not issues:
            try:
                to_ubl(invoice)
            except IncompleteInvoiceError as e:
                issues.append(Issue(code="INCOMPLETE_FOR_HUB", message=str(e)))
        return issues

    def _today(self) -> date:
        return self._clock().date()


def _source(row: DocumentRow) -> Source:
    return Source.FACTURX if row.has_facturx else Source.LLM
