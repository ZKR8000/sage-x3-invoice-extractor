"""Builds the application from its settings."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import anthropic
import httpx

from invoice_extractor.api.security import OpenAccess, TokenVerifier
from invoice_extractor.config import Settings
from invoice_extractor.export.hub import HubClient
from invoice_extractor.extraction import Extractor
from invoice_extractor.llm.readers import ClaudeReader, InvoiceReader, ReplayReader
from invoice_extractor.persistence.database import engine_for, migrate
from invoice_extractor.persistence.repository import Repository
from invoice_extractor.persistence.storage import FileStorage
from invoice_extractor.reading.document import Limits
from invoice_extractor.review import ReviewService
from invoice_extractor.worker import Worker

log = logging.getLogger(__name__)


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Components:
    settings: Settings
    repository: Repository
    storage: FileStorage
    worker: Worker
    review: ReviewService
    verifier: TokenVerifier | OpenAccess
    limits: Limits
    clock: Callable[[], datetime]

    def close(self) -> None:
        self.repository.close()


def build(
    settings: Settings,
    *,
    clock: Callable[[], datetime] = utc_now,
    reader: InvoiceReader | None = None,
    http: httpx.Client | None = None,
) -> Components:
    engine = engine_for(settings.database_url)
    migrate(engine)
    repository = Repository(engine)
    storage = FileStorage(settings.storage_dir)
    limits = Limits(max_bytes=settings.max_file_mb * 1024 * 1024, max_pages=settings.max_pages)
    extractor = Extractor(
        reader or _reader(settings),
        primary_model=settings.primary_model,
        strong_model=settings.strong_model,
        today=lambda: clock().date(),
    )
    hub = None
    if settings.hub_invoices_url and settings.hub_token_url and settings.hub_client_secret:
        hub = HubClient(
            http or httpx.Client(timeout=15),
            invoices_url=settings.hub_invoices_url,
            token_url=settings.hub_token_url,
            client_id=settings.hub_client_id,
            client_secret=settings.hub_client_secret.get_secret_value(),
        )
    worker = Worker(
        repository=repository,
        storage=storage,
        extractor=extractor,
        hub=hub,
        limits=limits,
        daily_budget_usd=settings.daily_budget_usd,
        max_attempts=settings.max_attempts,
        retention=timedelta(days=settings.retention_days),
        clock=clock,
    )
    verifier: TokenVerifier | OpenAccess
    if settings.auth == "disabled":
        log.warning("Authentication is disabled: for a local demo only")
        verifier = OpenAccess()
    else:
        verifier = TokenVerifier(settings.oidc_issuer, settings.oidc_jwks_url)
    return Components(
        settings=settings,
        repository=repository,
        storage=storage,
        worker=worker,
        review=ReviewService(repository, clock),
        verifier=verifier,
        limits=limits,
        clock=clock,
    )


def _reader(settings: Settings) -> InvoiceReader:
    if settings.reader == "claude" and settings.anthropic_api_key is not None:
        client = anthropic.Anthropic(
            api_key=settings.anthropic_api_key.get_secret_value(), max_retries=2, timeout=120
        )
        return ClaudeReader(client, settings.prices())
    log.warning(
        "Offline mode: documents are answered from recordings in %s", settings.recordings_dir
    )
    return ReplayReader(settings.recordings_dir)
