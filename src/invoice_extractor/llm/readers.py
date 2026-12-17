"""Ways to get a reading of a document. Production calls Claude; tests and the offline demo
replay recorded answers."""

from __future__ import annotations

import base64
import json
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Protocol

import anthropic
from anthropic.types import (
    DocumentBlockParam,
    ImageBlockParam,
    MessageParam,
    OutputConfigParam,
)
from pydantic import ValidationError

from invoice_extractor.llm.costs import Price, Usage
from invoice_extractor.llm.prompt import SYSTEM_PROMPT, USER_INSTRUCTION
from invoice_extractor.llm.schema import SCHEMA, RawExtraction
from invoice_extractor.reading.document import FileKind, IncomingDocument


class ReaderUnavailableError(Exception):
    """The reader could not answer now (rate limit, overload, outage, timeout). Retry later."""


class ReadingFailedError(Exception):
    """The reader answered but the answer cannot be used (refusal, truncated or invalid output).
    Retrying the same request will not help: the document goes to a person."""


@dataclass(frozen=True)
class Reading:
    raw: RawExtraction
    usage: Usage


class InvoiceReader(Protocol):
    def read(self, document: IncomingDocument, model: str) -> Reading: ...


class ClaudeReader:
    """Reads a document with the Claude API, using structured outputs so that the answer always
    follows the schema."""

    def __init__(
        self,
        client: anthropic.Anthropic,
        prices: dict[str, Price],
        max_output_tokens: int = 16_000,
    ) -> None:
        self._client = client
        self._prices = prices
        self._max_output_tokens = max_output_tokens

    def read(self, document: IncomingDocument, model: str) -> Reading:
        started = time.monotonic()
        request: MessageParam = {
            "role": "user",
            "content": [_content_block(document), {"type": "text", "text": USER_INSTRUCTION}],
        }
        output: OutputConfigParam = {"format": {"type": "json_schema", "schema": SCHEMA}}
        try:
            message = self._client.messages.create(
                model=model,
                max_tokens=self._max_output_tokens,
                system=SYSTEM_PROMPT,
                messages=[request],
                output_config=output,
            )
        except (
            anthropic.RateLimitError,
            anthropic.InternalServerError,
            anthropic.APIConnectionError,
            anthropic.APITimeoutError,
        ) as e:
            raise ReaderUnavailableError(f"Claude is unavailable: {type(e).__name__}") from e
        except anthropic.APIStatusError as e:
            if e.status_code in (408, 409, 429) or e.status_code >= 500:
                raise ReaderUnavailableError(f"Claude answered {e.status_code}") from e
            raise ReadingFailedError(f"Claude refused the request ({e.status_code})") from e

        if message.stop_reason == "refusal":
            raise ReadingFailedError("Claude declined to read the document")
        if message.stop_reason == "max_tokens":
            raise ReadingFailedError("The answer was cut off: the document is too long")
        text = "".join(block.text for block in message.content if block.type == "text")
        try:
            raw = RawExtraction.model_validate_json(text)
        except ValidationError as e:
            raise ReadingFailedError("The answer does not follow the schema") from e
        price = self._prices.get(model, Price(Decimal(0), Decimal(0)))
        usage = Usage(
            model=model,
            input_tokens=message.usage.input_tokens,
            output_tokens=message.usage.output_tokens,
            cost_usd=price.of(message.usage.input_tokens, message.usage.output_tokens),
            seconds=round(time.monotonic() - started, 3),
        )
        return Reading(raw=raw, usage=usage)


def _content_block(document: IncomingDocument) -> DocumentBlockParam | ImageBlockParam:
    data = base64.standard_b64encode(document.content).decode("ascii")
    if document.kind is FileKind.PDF:
        return {
            "type": "document",
            "source": {"type": "base64", "media_type": "application/pdf", "data": data},
        }
    image: ImageBlockParam = {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": "image/png" if document.kind is FileKind.PNG else "image/jpeg",
            "data": data,
        },
    }
    return image


class ReplayReader:
    """Answers from recordings named after the file's SHA-256, so that tests and the demo run
    without an API key. A recording is ``{"model": ..., "usage": {...}, "raw": {...}}``; a file
    ``<sha256>.<model>.json`` takes precedence over ``<sha256>.json``."""

    def __init__(self, directory: Path) -> None:
        self._directory = directory

    def read(self, document: IncomingDocument, model: str) -> Reading:
        for name in (f"{document.sha256}.{model}.json", f"{document.sha256}.json"):
            path = self._directory / name
            if path.is_file():
                recording = json.loads(path.read_text(encoding="utf-8"))
                usage = recording.get("usage", {})
                return Reading(
                    raw=RawExtraction.model_validate(recording["raw"]),
                    usage=Usage(
                        model=model,
                        input_tokens=int(usage.get("input_tokens", 0)),
                        output_tokens=int(usage.get("output_tokens", 0)),
                        cost_usd=Decimal(str(usage.get("cost_usd", "0"))),
                        seconds=float(usage.get("seconds", 0)),
                    ),
                )
        raise ReadingFailedError("No recorded reading for this document (offline mode)")
