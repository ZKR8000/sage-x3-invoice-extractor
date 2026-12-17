import threading
from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal

import httpx
from pydantic import SecretStr

from invoice_extractor.config import Settings
from invoice_extractor.llm.costs import Usage
from invoice_extractor.llm.readers import ReaderUnavailableError
from invoice_extractor.persistence.repository import issues_of
from invoice_extractor.persistence.tables import Status
from invoice_extractor.reading.document import inspect
from invoice_extractor.wiring import Components
from invoice_extractor.worker import backoff
from tests.conftest import DATASET, Clock, FakeReader, invoice, recorded

Make = Callable[..., Components]


def upload(components: Components, name: str, clock: Clock) -> str:
    document = inspect((DATASET / name).read_bytes())
    components.storage.save(document.sha256, document.content)
    row, _ = components.repository.add(document, name, "alice", clock())
    return row.id


def status_of(components: Components, document_id: str) -> Status:
    return components.repository.get(document_id).status


def test_backoff_doubles_up_to_half_an_hour() -> None:
    assert [backoff(n).total_seconds() for n in (1, 2, 3)] == [30, 60, 120]
    assert backoff(20) == timedelta(minutes=30)


def test_reads_a_queued_document(components: Components, clock: Clock) -> None:
    good = upload(components, "fr-standard.pdf", clock)
    review = upload(components, "missing-order.pdf", clock)
    reject = upload(components, "quote.pdf", clock)
    while components.worker.run_once():
        pass
    assert status_of(components, good) is Status.READY
    assert status_of(components, review) is Status.NEEDS_REVIEW
    assert status_of(components, reject) is Status.REJECTED
    row = components.repository.get(good)
    assert row.method == "llm"
    assert row.invoice_json is not None


def test_counts_what_the_model_cost(make: Make, settings: Settings, clock: Clock) -> None:
    reader = FakeReader({"claude-haiku-5-5": recorded("fr-standard.pdf")})
    components = make(settings, clock=clock, reader=reader)
    document_id = upload(components, "fr-standard.pdf", clock)
    components.worker.run_once()
    assert components.repository.get(document_id).cost_usd == Decimal("0.01")
    assert components.repository.spent_on(clock().date()) == Decimal("0.01")


def test_waits_for_tomorrow_when_the_daily_budget_is_spent(
    make: Make, settings: Settings, clock: Clock
) -> None:
    reader = FakeReader({"claude-haiku-5-5": recorded("fr-standard.pdf")})
    components = make(
        settings.model_copy(update={"daily_budget_usd": Decimal(0)}), clock=clock, reader=reader
    )
    document_id = upload(components, "fr-standard.pdf", clock)
    components.worker.run_once()
    row = components.repository.get(document_id)
    assert (row.status, row.attempts, reader.calls) == (Status.QUEUED, 0, [])
    assert row.next_attempt_at.date() == clock().date() + timedelta(days=1)
    assert not components.worker.run_once()


def test_retries_when_the_model_is_unavailable_then_gives_up(
    make: Make, settings: Settings, clock: Clock
) -> None:
    reader = FakeReader({"claude-haiku-5-5": ReaderUnavailableError("overloaded")})
    components = make(settings.model_copy(update={"max_attempts": 2}), clock=clock, reader=reader)
    document_id = upload(components, "fr-standard.pdf", clock)
    components.worker.run_once()
    row = components.repository.get(document_id)
    assert (row.status, row.attempts, row.last_error) == (Status.QUEUED, 1, "overloaded")
    assert not components.worker.run_once(), "not due before the delay"
    clock.advance(timedelta(seconds=31))
    components.worker.run_once()
    assert status_of(components, document_id) is Status.FAILED


def test_a_document_left_half_done_by_a_crash_is_taken_again(
    components: Components, clock: Clock
) -> None:
    document_id = upload(components, "fr-standard.pdf", clock)
    assert components.repository.claim(Status.QUEUED, Status.PROCESSING, clock()) is not None
    assert components.repository.claim(Status.QUEUED, Status.PROCESSING, clock()) is None
    clock.advance(timedelta(minutes=11))
    assert components.repository.claim(Status.QUEUED, Status.PROCESSING, clock()).id == document_id  # type: ignore[union-attr]


def test_a_stored_file_that_became_unreadable_is_rejected(
    components: Components, clock: Clock
) -> None:
    document_id = upload(components, "fr-standard.pdf", clock)
    sha256 = components.repository.get(document_id).sha256
    (components.settings.storage_dir / sha256).write_bytes(b"%PDF-1.7 broken")
    components.worker.run_once()
    row = components.repository.get(document_id)
    assert (row.status, row.last_error) == (Status.REJECTED, "CORRUPTED_PDF")


def test_forgets_documents_after_the_retention_period(components: Components, clock: Clock) -> None:
    document_id = upload(components, "fr-standard.pdf", clock)
    sha256 = components.repository.get(document_id).sha256
    components.worker.run_once()
    clock.advance(timedelta(days=91))
    components.worker.run_once()
    assert components.repository.search(None, 10) == []
    assert not (components.settings.storage_dir / sha256).exists()


def test_keeps_going_after_an_unexpected_error(components: Components) -> None:
    stop = threading.Event()

    def broken() -> bool:
        stop.set()
        raise RuntimeError("bug")

    worker = components.worker
    worker.run_once = broken  # type: ignore[method-assign]
    worker.run_forever(stop, poll_seconds=0)
    assert stop.is_set()


# ----------------------------------------------------------------------------- export to the hub


class FakeHub:
    def __init__(self, *answers: httpx.Response) -> None:
        self.answers = list(answers)
        self.invoices: list[bytes] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/token":
            return httpx.Response(200, json={"access_token": "t", "expires_in": 300})
        self.invoices.append(request.content)
        return self.answers.pop(0)


def with_hub(make: Make, settings: Settings, clock: Clock, hub: FakeHub) -> Components:
    configured = settings.model_copy(
        update={
            "hub_invoices_url": "http://hub.test/api/v1/invoices",
            "hub_token_url": "http://hub.test/token",
            "hub_client_secret": SecretStr("s"),
        }
    )
    return make(configured, clock=clock, http=httpx.Client(transport=httpx.MockTransport(hub)))


def ready(components: Components, clock: Clock) -> str:
    document_id = upload(components, "fr-standard.pdf", clock)
    components.worker.run_once()
    assert status_of(components, document_id) is Status.READY
    return document_id


def test_sends_a_ready_invoice_to_the_hub(make: Make, settings: Settings, clock: Clock) -> None:
    hub = FakeHub(httpx.Response(202, json={"id": "hub-1"}))
    components = with_hub(make, settings, clock, hub)
    document_id = ready(components, clock)
    components.worker.run_once()
    row = components.repository.get(document_id)
    assert (row.status, row.hub_invoice_id, row.exported_at) == (Status.EXPORTED, "hub-1", clock())
    assert b"FA-2026-0042" in hub.invoices[0]


def test_an_invoice_already_in_the_hub_is_done(
    make: Make, settings: Settings, clock: Clock
) -> None:
    components = with_hub(make, settings, clock, FakeHub(httpx.Response(409)))
    document_id = ready(components, clock)
    components.worker.run_once()
    row = components.repository.get(document_id)
    assert (row.status, row.last_error) == (Status.EXPORTED, "Already in the hub")


def test_an_invoice_the_hub_refuses_goes_back_to_a_person(
    make: Make, settings: Settings, clock: Clock
) -> None:
    refusal = {"errors": [{"code": "UNKNOWN_ORDER", "message": "No such order"}]}
    components = with_hub(make, settings, clock, FakeHub(httpx.Response(422, json=refusal)))
    document_id = ready(components, clock)
    components.worker.run_once()
    row = components.repository.get(document_id)
    assert row.status is Status.NEEDS_REVIEW
    assert [(i.code, i.message) for i in issues_of(row)] == [
        ("REFUSED_BY_HUB", "UNKNOWN_ORDER: No such order")
    ]


def test_an_unavailable_hub_is_tried_again_later(
    make: Make, settings: Settings, clock: Clock
) -> None:
    components = with_hub(
        make, settings, clock, FakeHub(httpx.Response(503), httpx.Response(202, json={"id": "h"}))
    )
    document_id = ready(components, clock)
    components.worker.run_once()
    assert (
        status_of(components, document_id),
        components.repository.get(document_id).attempts,
    ) == (Status.READY, 1)
    clock.advance(timedelta(minutes=1))
    components.worker.run_once()
    assert status_of(components, document_id) is Status.EXPORTED


def test_an_invoice_the_hub_could_not_read_is_not_sent(
    make: Make, settings: Settings, clock: Clock
) -> None:
    hub = FakeHub()
    components = with_hub(make, settings, clock, hub)
    document_id = upload(components, "fr-standard.pdf", clock)
    usage = Usage("m", 0, 0, Decimal(0), 0)
    components.repository.save_extraction(
        document_id, status=Status.READY, method="llm", invoice=invoice(order_numbers=()),
        issues=(), usages=(usage,), now=clock(),
    )  # fmt: skip
    other = upload(components, "en-layout.pdf", clock)
    components.repository.save_extraction(
        other, status=Status.READY, method="llm", invoice=None, issues=(), usages=(), now=clock()
    )
    components.worker.run_once()
    components.worker.run_once()
    assert hub.invoices == []
    for document in (document_id, other):
        row = components.repository.get(document)
        assert row.status is Status.NEEDS_REVIEW
        assert "INCOMPLETE_FOR_HUB" in [i.code for i in issues_of(row)]


def test_without_a_hub_ready_invoices_wait(components: Components, clock: Clock) -> None:
    ready(components, clock)
    assert not components.worker.run_once()
