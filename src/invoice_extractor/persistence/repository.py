"""Documents in the database, and the work queue built on them.

The queue is the document table itself: a worker claims a document by moving it from one status
to the next in a conditional UPDATE, so two workers never process the same document, on SQLite as
on PostgreSQL.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import Engine, delete, select, update
from sqlalchemy.orm import Session, sessionmaker

from invoice_extractor.domain.model import ExtractedInvoice, Issue
from invoice_extractor.llm.costs import Usage
from invoice_extractor.persistence.tables import DailySpendRow, DocumentRow, Status
from invoice_extractor.reading.document import IncomingDocument

_STALE_CLAIM = timedelta(minutes=10)


class DocumentNotFoundError(Exception):
    pass


class Repository:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._sessions = sessionmaker(engine, expire_on_commit=False)

    def close(self) -> None:
        self._engine.dispose()

    @contextmanager
    def session(self) -> Iterator[Session]:
        with self._sessions.begin() as session:
            yield session

    def add(
        self, document: IncomingDocument, file_name: str, user: str, now: datetime
    ) -> tuple[DocumentRow, bool]:
        """Stores a new document, or returns the one with the same content (second value True)."""
        with self.session() as session:
            existing = session.scalar(
                select(DocumentRow).where(DocumentRow.sha256 == document.sha256)
            )
            if existing is not None:
                return existing, True
            row = DocumentRow(
                id=str(uuid.uuid4()),
                sha256=document.sha256,
                file_name=file_name[:255],
                media_type=document.kind.value,
                size_bytes=len(document.content),
                pages=document.pages,
                is_scan=document.is_scan,
                has_facturx=document.embedded_xml is not None,
                uploaded_by=user[:200],
                status=Status.QUEUED,
                attempts=0,
                next_attempt_at=now,
                issues_json="[]",
                usages_json="[]",
                cost_usd=Decimal(0),
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            return row, False

    def get(self, document_id: str) -> DocumentRow:
        with self.session() as session:
            row = session.get(DocumentRow, document_id)
            if row is None:
                raise DocumentNotFoundError(document_id)
            return row

    def search(self, status: Status | None, limit: int) -> list[DocumentRow]:
        with self.session() as session:
            query = select(DocumentRow).order_by(DocumentRow.created_at.desc()).limit(limit)
            if status is not None:
                query = query.where(DocumentRow.status == status)
            return list(session.scalars(query))

    def claim(self, waiting: Status, working: Status, now: datetime) -> DocumentRow | None:
        """Takes the oldest document due in ``waiting`` (or stuck in ``working`` after a crash)."""
        with self.session() as session:
            candidates = session.scalars(
                select(DocumentRow.id)
                .where(
                    ((DocumentRow.status == waiting) & (DocumentRow.next_attempt_at <= now))
                    | (
                        (DocumentRow.status == working)
                        & (DocumentRow.claimed_at < now - _STALE_CLAIM)
                    )
                )
                .order_by(DocumentRow.next_attempt_at)
                .limit(5)
            ).all()
            for candidate in candidates:
                claimed = session.execute(
                    update(DocumentRow)
                    .where(DocumentRow.id == candidate)
                    .where(
                        (DocumentRow.status == waiting)
                        | (
                            (DocumentRow.status == working)
                            & (DocumentRow.claimed_at < now - _STALE_CLAIM)
                        )
                    )
                    .values(
                        status=working,
                        claimed_at=now,
                        updated_at=now,
                        version=DocumentRow.version + 1,
                    )
                    .execution_options(synchronize_session=False)
                )
                if claimed.rowcount == 1:  # type: ignore[attr-defined]
                    return session.get(DocumentRow, candidate)
        return None

    def save_extraction(
        self,
        document_id: str,
        *,
        status: Status,
        method: str,
        invoice: ExtractedInvoice | None,
        issues: tuple[Issue, ...],
        usages: tuple[Usage, ...],
        now: datetime,
    ) -> None:
        cost = sum((u.cost_usd for u in usages), Decimal(0))
        with self.session() as session:
            row = _row(session, document_id)
            row.status = status
            row.method = method
            row.invoice_json = invoice.model_dump_json() if invoice else None
            row.issues_json = issues_json(issues)
            row.usages_json = json.dumps(
                [{**asdict(u), "cost_usd": str(u.cost_usd)} for u in usages]
            )
            row.cost_usd = row.cost_usd + cost
            row.last_error = None
            row.claimed_at = None
            row.updated_at = now
            if cost:
                spend = session.get(DailySpendRow, now.date())
                if spend is None:
                    session.add(DailySpendRow(day=now.date(), cost_usd=cost))
                else:
                    spend.cost_usd = spend.cost_usd + cost

    def retry_later(
        self,
        document_id: str,
        *,
        waiting: Status,
        error: str,
        delay: timedelta,
        max_attempts: int,
        now: datetime,
    ) -> Status:
        with self.session() as session:
            row = _row(session, document_id)
            row.attempts += 1
            row.last_error = error[:1000]
            row.claimed_at = None
            row.updated_at = now
            row.status = Status.FAILED if row.attempts >= max_attempts else waiting
            row.next_attempt_at = now + delay
            return row.status

    def postpone(
        self, document_id: str, waiting: Status, until: datetime, reason: str, now: datetime
    ) -> None:
        """Puts the document back without counting an attempt (budget reached)."""
        with self.session() as session:
            row = _row(session, document_id)
            row.status = waiting
            row.next_attempt_at = until
            row.last_error = reason
            row.claimed_at = None
            row.updated_at = now

    def save_review(
        self,
        document_id: str,
        *,
        expected_version: int,
        invoice: ExtractedInvoice,
        issues: tuple[Issue, ...],
        status: Status,
        user: str,
        comment: str | None,
        now: datetime,
    ) -> DocumentRow:
        with self.session() as session:
            row = _row(session, document_id)
            if row.version != expected_version:
                raise ConcurrentChangeError(document_id)
            row.invoice_json = invoice.model_dump_json()
            row.issues_json = issues_json(issues)
            row.status = status
            row.reviewed_by = user[:200]
            row.reviewed_at = now
            row.review_comment = comment[:2000] if comment else None
            row.updated_at = now
            if status is Status.READY:
                row.next_attempt_at = now
                row.attempts = 0
            return row

    def set_status(self, document_id: str, status: Status, now: datetime, **values: object) -> None:
        with self.session() as session:
            row = _row(session, document_id)
            row.status = status
            row.claimed_at = None
            row.updated_at = now
            for name, value in values.items():
                setattr(row, name, value)

    def spent_on(self, day: date) -> Decimal:
        with self.session() as session:
            spend = session.get(DailySpendRow, day)
            return spend.cost_usd if spend else Decimal(0)

    def expired(self, before: datetime) -> list[tuple[str, str]]:
        with self.session() as session:
            rows = session.execute(
                select(DocumentRow.id, DocumentRow.sha256).where(DocumentRow.created_at < before)
            ).all()
            return [(r.id, r.sha256) for r in rows]

    def delete(self, document_id: str) -> None:
        with self.session() as session:
            session.execute(delete(DocumentRow).where(DocumentRow.id == document_id))


class ConcurrentChangeError(Exception):
    """Someone else changed the document since it was read."""


def issues_json(issues: tuple[Issue, ...]) -> str:
    return json.dumps([issue.model_dump(mode="json") for issue in issues])


def issues_of(row: DocumentRow) -> tuple[Issue, ...]:
    return tuple(Issue.model_validate(item) for item in json.loads(row.issues_json))


def invoice_of(row: DocumentRow) -> ExtractedInvoice | None:
    return ExtractedInvoice.model_validate_json(row.invoice_json) if row.invoice_json else None


def _row(session: Session, document_id: str) -> DocumentRow:
    row = session.get(DocumentRow, document_id)
    if row is None:
        raise DocumentNotFoundError(document_id)
    return row
