import json
import logging
import sys
from pathlib import Path

import pytest
from sqlalchemy import inspect as schema

from invoice_extractor.__main__ import main
from invoice_extractor.observability import JsonFormatter, configure_logging
from invoice_extractor.persistence.database import engine_for, migrate
from invoice_extractor.persistence.storage import FileStorage


def test_logs_are_one_json_object_per_line() -> None:
    record = logging.LogRecord(
        "invoice_extractor.worker",
        logging.WARNING,
        __file__,
        1,
        "Document %s: %s",
        ("d1", "retry"),
        None,
    )
    line = json.loads(JsonFormatter().format(record))
    assert (line["level"], line["logger"], line["message"]) == (
        "WARNING",
        "invoice_extractor.worker",
        "Document d1: retry",
    )
    record.exc_info = _failure()
    assert "ValueError: invalid literal" in json.loads(JsonFormatter().format(record))["error"]


def test_configures_the_root_logger() -> None:
    root = logging.getLogger()
    saved = root.handlers[:], root.level
    try:
        configure_logging("DEBUG")
        assert isinstance(root.handlers[0].formatter, JsonFormatter)
        assert root.level == logging.DEBUG
    finally:
        root.handlers[:] = saved[0]
        root.setLevel(saved[1])


def test_migrations_create_the_schema_and_can_run_again(tmp_path: Path) -> None:
    engine = engine_for(f"sqlite:///{tmp_path / 'nested' / 'x.db'}")
    try:
        migrate(engine)
        migrate(engine)
        assert set(schema(engine).get_table_names()) == {
            "alembic_version",
            "daily_spend",
            "document",
        }
    finally:
        engine.dispose()


def test_the_migrate_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EXTRACTOR_DATABASE_URL", f"sqlite:///{tmp_path / 'cli.db'}")
    monkeypatch.setattr(sys, "argv", ["invoice_extractor", "migrate"])
    root = logging.getLogger()
    saved = root.handlers[:]
    try:
        main()
    finally:
        root.handlers[:] = saved
    assert (tmp_path / "cli.db").exists()


def test_files_are_named_by_their_hash_only(tmp_path: Path) -> None:
    storage = FileStorage(tmp_path)
    sha256 = "a" * 64
    storage.save(sha256, b"x")
    storage.save(sha256, b"x")
    assert storage.read(sha256) == b"x"
    storage.delete(sha256)
    storage.delete(sha256)
    for bad in ("../etc/passwd", "A" * 64, "a" * 63):
        with pytest.raises(ValueError, match="SHA-256"):
            storage.read(bad)


def _failure() -> tuple:  # type: ignore[type-arg]
    try:
        int("boom")
    except ValueError:
        return sys.exc_info()
    raise AssertionError
