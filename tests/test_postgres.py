"""The queue on PostgreSQL, as in production. Runs when EXTRACTOR_TEST_POSTGRES_URL is set (CI).

The tables of that database are dropped: point it at a throwaway database only."""

import os
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import Engine, text

from invoice_extractor.llm.costs import Usage
from invoice_extractor.persistence.database import engine_for, migrate
from invoice_extractor.persistence.repository import Repository
from invoice_extractor.persistence.tables import Status
from invoice_extractor.reading.document import FileKind, IncomingDocument

URL = os.environ.get("EXTRACTOR_TEST_POSTGRES_URL")
pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(not URL, reason="EXTRACTOR_TEST_POSTGRES_URL is not set"),
]
NOW = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)


@pytest.fixture
def engine() -> Iterator[Engine]:
    assert URL is not None
    engine = engine_for(URL)
    _drop(engine)
    migrate(engine)
    yield engine
    _drop(engine)
    engine.dispose()


def _drop(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.execute(text("drop table if exists document, daily_spend, alembic_version"))


def document(number: int) -> IncomingDocument:
    content = f"%PDF-1.7 {number}".encode()
    return IncomingDocument(
        content, FileKind.PDF, f"{number:064x}", pages=1, text="", embedded_xml=None
    )


def test_two_workers_never_take_the_same_document(engine: Engine) -> None:
    repository = Repository(engine)
    for number in range(40):
        repository.add(document(number), f"{number}.pdf", "alice", NOW)
    taken: list[str] = []
    lock = threading.Lock()

    def work() -> None:
        while (row := repository.claim(Status.QUEUED, Status.PROCESSING, NOW)) is not None:
            with lock:
                taken.append(row.id)

    workers = [threading.Thread(target=work) for _ in range(4)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    assert len(taken) == 40
    assert len(set(taken)) == 40


def test_times_and_amounts_come_back_as_stored(engine: Engine) -> None:
    repository = Repository(engine)
    row, _ = repository.add(document(1), "1.pdf", "alice", NOW)
    usage = Usage("claude-haiku-5-5", 3000, 800, Decimal("0.0071"), 2.5)
    later = NOW + timedelta(seconds=3)
    repository.save_extraction(
        row.id,
        status=Status.READY,
        method="llm",
        invoice=None,
        issues=(),
        usages=(usage,),
        now=later,
    )
    stored = repository.get(row.id)
    assert stored.updated_at == later
    assert stored.cost_usd == Decimal("0.0071")
    assert repository.spent_on(later.date()) == Decimal("0.0071")
