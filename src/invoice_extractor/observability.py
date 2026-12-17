"""JSON logs without invoice content, and Prometheus metrics."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime

from prometheus_client import Counter, Histogram

DOCUMENTS = Counter(
    "extractor_documents_total", "Documents read, by outcome and method", ["outcome", "method"]
)
MODEL_COST = Counter("extractor_model_cost_usd_total", "Spend on model calls", ["model"])
MODEL_TOKENS = Counter("extractor_model_tokens_total", "Tokens", ["model", "direction"])
EXTRACTION_SECONDS = Histogram(
    "extractor_extraction_seconds", "Time to read one document", buckets=(1, 2, 5, 10, 20, 40, 80)
)
EXPORTS = Counter("extractor_hub_exports_total", "Invoices handed to the hub", ["outcome"])
RETRIES = Counter("extractor_retries_total", "Work postponed after an outage", ["stage"])


class JsonFormatter(logging.Formatter):
    """One JSON object per line. Messages carry document ids and codes, never invoice data."""

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            entry["error"] = self.formatException(record.exc_info)
        return json.dumps(entry, ensure_ascii=False)


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=level, handlers=[handler], force=True)
