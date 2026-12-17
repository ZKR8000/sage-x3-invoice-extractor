from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from invoice_extractor.api.app import create_app
from invoice_extractor.config import Settings
from invoice_extractor.domain.model import DocumentKind, ExtractedInvoice, Line, Party, Source
from invoice_extractor.llm.costs import Usage
from invoice_extractor.llm.readers import Reading, ReplayReader
from invoice_extractor.llm.schema import RawExtraction
from invoice_extractor.reading.document import IncomingDocument, inspect
from invoice_extractor.wiring import Components, build

ROOT = Path(__file__).parent.parent
DATASET = ROOT / "evaluation" / "dataset"
RECORDINGS = ROOT / "evaluation" / "recordings"
TODAY = date(2026, 12, 17)


class Clock:
    """A clock the test moves by hand."""

    def __init__(self) -> None:
        self.now = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, delta: timedelta) -> None:
        self.now += delta


def document(name: str) -> IncomingDocument:
    return inspect((DATASET / name).read_bytes())


def recorded(name: str) -> RawExtraction:
    """The recorded reading of a dataset file (the one shared by both models)."""
    content = inspect((DATASET / name).read_bytes())
    data = json.loads((RECORDINGS / f"{content.sha256}.json").read_text(encoding="utf-8"))
    return RawExtraction.model_validate(data["raw"])


class FakeReader:
    """Returns prepared readings by model and records the calls."""

    def __init__(self, readings: dict[str, RawExtraction | Exception]) -> None:
        self.readings = readings
        self.calls: list[str] = []

    def read(self, document: IncomingDocument, model: str) -> Reading:
        self.calls.append(model)
        answer = self.readings[model]
        if isinstance(answer, Exception):
            raise answer
        cost = Decimal("0.001") if model == "primary" else Decimal("0.01")
        return Reading(raw=answer, usage=Usage(model, 1000, 200, cost, 0.5))


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        storage_dir=tmp_path / "files",
        recordings_dir=RECORDINGS,
        auth="disabled",
        review_password=SecretStr("s3cret-review"),
        secret_key=SecretStr("test-secret"),
        daily_budget_usd=Decimal(1),
    )


@pytest.fixture
def make() -> Iterator[Callable[..., Components]]:
    """Builds the application like ``wiring.build`` and closes it after the test."""
    built: list[Components] = []

    def make(settings: Settings, **options: Any) -> Components:
        built.append(build(settings, **options))
        return built[-1]

    yield make
    for components in built:
        components.close()


@pytest.fixture
def components(make: Callable[..., Components], settings: Settings, clock: Clock) -> Components:
    return make(settings, clock=clock, reader=ReplayReader(RECORDINGS))


@pytest.fixture
def client(components: Components) -> Iterator[TestClient]:
    with TestClient(create_app(components)) as test_client:
        yield test_client


def invoice(**changes: object) -> ExtractedInvoice:
    """A correct invoice (the base case of the evaluation set), with the given changes."""
    base = ExtractedInvoice(
        kind=DocumentKind.INVOICE,
        source=Source.LLM,
        invoice_number="FA-2026-0042",
        issue_date=date(2026, 11, 20),
        due_date=date(2026, 12, 20),
        currency="EUR",
        supplier=Party(name="Cartonnages du Centre SA", siren="123456782"),
        buyer=Party(name="Logistique Démo SAS", siren="987654324"),
        order_numbers=("CF26000123",),
        lines=(
            Line(
                line_number=1,
                item_code="EMB-0001",
                description="Carton double cannelure 60x40x40",
                quantity=Decimal(100),
                unit_price=Decimal("1.25"),
                net_amount=Decimal("125.00"),
                vat_rate=Decimal(20),
                order_line=1000,
            ),
            Line(
                line_number=2,
                item_code="ETQ-0003",
                description="Étiquette thermique 100x150",
                quantity=Decimal(2000),
                unit_price=Decimal("0.035"),
                net_amount=Decimal("70.00"),
                vat_rate=Decimal(20),
                order_line=2000,
            ),
        ),
        total_excl_vat=Decimal("195.00"),
        total_vat=Decimal("39.00"),
        total_incl_vat=Decimal("234.00"),
    )
    return base.model_copy(update=changes)


def line(index: int, **changes: object) -> Line:
    return invoice().lines[index].model_copy(update=changes)
