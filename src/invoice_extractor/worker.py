"""Background work: read queued documents, send ready invoices to the hub, forget old files.

Every step survives a crash: a document is claimed by a status change, and one left in a working
status for too long is taken again.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal

from invoice_extractor import observability as metrics
from invoice_extractor.domain.decision import Decision
from invoice_extractor.domain.model import Issue
from invoice_extractor.export.hub import HubClient, HubOutcome, HubUnavailableError
from invoice_extractor.export.ubl import IncompleteInvoiceError, to_ubl
from invoice_extractor.extraction import Extractor
from invoice_extractor.llm.readers import ReaderUnavailableError
from invoice_extractor.persistence.repository import (
    Repository,
    invoice_of,
    issues_json,
    issues_of,
)
from invoice_extractor.persistence.storage import FileStorage
from invoice_extractor.persistence.tables import DocumentRow, Status
from invoice_extractor.reading.document import Limits, RejectedFileError, inspect

log = logging.getLogger(__name__)

_STATUS_OF = {
    Decision.SEND: Status.READY,
    Decision.REVIEW: Status.NEEDS_REVIEW,
    Decision.REJECT: Status.REJECTED,
}
_FIRST_DELAY = timedelta(seconds=30)
_MAX_DELAY = timedelta(minutes=30)
_PURGE_EVERY = timedelta(hours=1)


def backoff(attempt: int) -> timedelta:
    """30 s, 1 min, 2 min… up to 30 min."""
    return min(_FIRST_DELAY * 2 ** max(attempt - 1, 0), _MAX_DELAY)


class Worker:
    def __init__(
        self,
        *,
        repository: Repository,
        storage: FileStorage,
        extractor: Extractor,
        hub: HubClient | None,
        limits: Limits,
        daily_budget_usd: Decimal,
        max_attempts: int,
        retention: timedelta,
        clock: Callable[[], datetime],
    ) -> None:
        self._repository = repository
        self._storage = storage
        self._extractor = extractor
        self._hub = hub
        self._limits = limits
        self._budget = daily_budget_usd
        self._max_attempts = max_attempts
        self._retention = retention
        self._clock = clock
        self._last_purge: datetime | None = None

    def run_once(self) -> bool:
        """Does one unit of work; returns False when there was nothing to do."""
        self._purge_if_due()
        now = self._clock()
        document = self._repository.claim(Status.QUEUED, Status.PROCESSING, now)
        if document is not None:
            self.extract(document)
            return True
        if self._hub is not None:
            document = self._repository.claim(Status.READY, Status.SENDING, now)
            if document is not None:
                self.send(document)
                return True
        return False

    def run_forever(self, stop: threading.Event, poll_seconds: float) -> None:
        while not stop.is_set():
            try:
                busy = self.run_once()
            except Exception:
                log.exception("Unexpected error in the worker")
                busy = False
            if not busy:
                stop.wait(poll_seconds)

    def extract(self, row: DocumentRow) -> None:
        now = self._clock()
        if self._repository.spent_on(now.date()) >= self._budget:
            tomorrow = datetime.combine(now.date() + timedelta(days=1), time(), UTC)
            log.warning("Daily model budget reached; document %s waits until %s", row.id, tomorrow)
            self._repository.postpone(row.id, Status.QUEUED, tomorrow, "Daily budget reached", now)
            return
        try:
            document = inspect(self._storage.read(row.sha256), self._limits)
        except RejectedFileError as e:
            self._repository.set_status(row.id, Status.REJECTED, now, last_error=e.code)
            return
        started = self._clock()
        try:
            outcome = self._extractor.extract(document)
        except ReaderUnavailableError as e:
            status = self._repository.retry_later(
                row.id,
                waiting=Status.QUEUED,
                error=str(e),
                delay=backoff(row.attempts + 1),
                max_attempts=self._max_attempts,
                now=now,
            )
            metrics.RETRIES.labels("extraction").inc()
            log.warning("Document %s not read (%s), now %s", row.id, e, status)
            return
        status = _STATUS_OF[outcome.decision]
        self._repository.save_extraction(
            row.id,
            status=status,
            method=outcome.method,
            invoice=outcome.invoice,
            issues=outcome.issues,
            usages=outcome.usages,
            now=self._clock(),
        )
        metrics.DOCUMENTS.labels(status.value, outcome.method).inc()
        metrics.EXTRACTION_SECONDS.observe((self._clock() - started).total_seconds())
        for usage in outcome.usages:
            metrics.MODEL_COST.labels(usage.model).inc(float(usage.cost_usd))
            metrics.MODEL_TOKENS.labels(usage.model, "input").inc(usage.input_tokens)
            metrics.MODEL_TOKENS.labels(usage.model, "output").inc(usage.output_tokens)
        log.info(
            "Document %s read with %s: %s, %d issue(s)",
            row.id,
            outcome.method,
            status.value,
            len(outcome.issues),
        )

    def send(self, row: DocumentRow) -> None:
        assert self._hub is not None  # noqa: S101 - only claimed when a hub is configured
        now = self._clock()
        invoice = invoice_of(row)
        if invoice is None:
            self._back_to_review(row, "INCOMPLETE_FOR_HUB", "No invoice was read", now)
            return
        try:
            ubl = to_ubl(invoice)
        except IncompleteInvoiceError as e:
            self._back_to_review(row, "INCOMPLETE_FOR_HUB", str(e), now)
            return
        try:
            result = self._hub.send(ubl)
        except HubUnavailableError as e:
            self._repository.retry_later(
                row.id,
                waiting=Status.READY,
                error=str(e),
                delay=backoff(row.attempts + 1),
                max_attempts=self._max_attempts,
                now=now,
            )
            metrics.RETRIES.labels("export").inc()
            return
        metrics.EXPORTS.labels(result.outcome.value).inc()
        if result.outcome is HubOutcome.REFUSED:
            self._back_to_review(row, "REFUSED_BY_HUB", "; ".join(result.errors), now)
            return
        self._repository.set_status(
            row.id,
            Status.EXPORTED,
            now,
            hub_invoice_id=result.hub_invoice_id,
            exported_at=now,
            last_error="Already in the hub" if result.outcome is HubOutcome.DUPLICATE else None,
        )
        log.info("Document %s handed to the hub (%s)", row.id, result.outcome.value)

    def _back_to_review(self, row: DocumentRow, code: str, message: str, now: datetime) -> None:
        issues = (*issues_of(row), Issue(code=code, message=message[:1000]))
        self._repository.set_status(
            row.id, Status.NEEDS_REVIEW, now, issues_json=issues_json(issues)
        )
        log.warning("Document %s back to review: %s", row.id, code)

    def _purge_if_due(self) -> None:
        now = self._clock()
        if self._last_purge and now - self._last_purge < _PURGE_EVERY:
            return
        self._last_purge = now
        for document_id, sha256 in self._repository.expired(now - self._retention):
            self._storage.delete(sha256)
            self._repository.delete(document_id)
            log.info("Document %s deleted after the retention period", document_id)
