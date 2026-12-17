"""Command line: ``python -m invoice_extractor serve|worker|all|migrate``."""

from __future__ import annotations

import argparse
import logging
import signal
import threading

import uvicorn

from invoice_extractor.api.app import create_app
from invoice_extractor.config import Settings
from invoice_extractor.observability import configure_logging
from invoice_extractor.persistence.database import engine_for, migrate
from invoice_extractor.wiring import build

log = logging.getLogger("invoice_extractor")


def main() -> None:
    parser = argparse.ArgumentParser(prog="invoice_extractor")
    parser.add_argument("command", choices=["serve", "worker", "all", "migrate"])
    parser.add_argument("--host", default="0.0.0.0")  # noqa: S104 - inside a container
    parser.add_argument("--port", type=int, default=8090)
    args = parser.parse_args()
    configure_logging()
    settings = Settings()
    if args.command == "migrate":
        engine = engine_for(settings.database_url)
        try:
            migrate(engine)
        finally:
            engine.dispose()
        return
    components = build(settings)
    stop = threading.Event()
    if args.command in ("worker", "all"):
        thread = threading.Thread(
            target=components.worker.run_forever,
            args=(stop, settings.worker_poll_seconds),
            name="worker",
            daemon=True,
        )
        thread.start()
    if args.command == "worker":
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
        signal.signal(signal.SIGINT, lambda *_: stop.set())
        stop.wait()
        return
    try:
        uvicorn.run(create_app(components), host=args.host, port=args.port, log_config=None)
    finally:
        stop.set()


if __name__ == "__main__":
    main()
