"""From an accepted file to a decision: the whole reading strategy in one place.

1. Factur-X: the supplier's XML is the truth, no model is called.
2. Otherwise the cheaper model reads the document.
3. A scan is read a second time by the stronger model, and both readings must agree.
4. A document with a text layer whose first reading fails a check is read again by the stronger
   model: a misreading is corrected, a real error of the supplier stays and goes to a person.
5. Business checks run on the result, and the decision follows from the issues.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from invoice_extractor.domain import validation
from invoice_extractor.domain.decision import Decision, decide
from invoice_extractor.domain.model import ExtractedInvoice, Issue, Severity
from invoice_extractor.llm.consensus import disagreements
from invoice_extractor.llm.costs import Usage
from invoice_extractor.llm.interpret import Interpretation, interpret
from invoice_extractor.llm.readers import InvoiceReader, ReadingFailedError
from invoice_extractor.reading import facturx
from invoice_extractor.reading.document import IncomingDocument

log = logging.getLogger(__name__)

_INJECTION = re.compile(
    r"(?i)(ignore\s+(all\s+|the\s+|any\s+)?(previous|prior|above)?\s*instructions"
    r"|ignore[zr]?\s+(toutes\s+)?(les\s+)?instructions"
    r"|system\s+prompt|you\s+are\s+(an?\s+)?(ai|assistant|language\s+model)"
    r"|en\s+tant\s+qu['\u2019]\s*(ia|assistant)|<\|[a-z_]+\|>)"
)


class Method:
    FACTURX = "facturx"
    LLM = "llm"
    LLM_ESCALATED = "llm+strong-model"
    LLM_CONSENSUS = "llm+consensus"
    NONE = "none"


@dataclass(frozen=True)
class Outcome:
    invoice: ExtractedInvoice | None
    issues: tuple[Issue, ...]
    decision: Decision
    method: str
    usages: tuple[Usage, ...] = field(default=())


class Extractor:
    def __init__(
        self,
        reader: InvoiceReader,
        primary_model: str,
        strong_model: str,
        today: Callable[[], date],
    ) -> None:
        self._reader = reader
        self._primary = primary_model
        self._strong = strong_model
        self._today = today

    def extract(self, document: IncomingDocument) -> Outcome:
        """Raises ReaderUnavailableError when the model cannot be reached: the caller retries."""
        preliminary: list[Issue] = []
        if document.embedded_xml is not None:
            try:
                invoice = facturx.parse(document.embedded_xml)
            except facturx.UnreadableFacturXError as e:
                preliminary.append(Issue(code="FACTURX_UNREADABLE", message=str(e)))
            else:
                return self._outcome(invoice, [], Method.FACTURX, [])
        if _INJECTION.search(document.text):
            preliminary.append(
                Issue(
                    code="INSTRUCTIONS_IN_DOCUMENT",
                    message="The document contains text addressed to an AI: check it by hand",
                )
            )

        usages: list[Usage] = []
        try:
            first = self._read(document, self._primary, usages)
            if document.is_scan:
                second = self._read(document, self._strong, usages)
                issues = [
                    *preliminary,
                    *second.issues,
                    *disagreements(first.invoice, second.invoice),
                ]
                return self._outcome(second.invoice, issues, Method.LLM_CONSENSUS, usages)
            first_issues = [*first.issues, *validation.check(first.invoice, self._today())]
            if not first_issues or _is_rejected(first_issues):
                return self._outcome(
                    first.invoice, [*preliminary, *first.issues], Method.LLM, usages
                )
            second = self._read(document, self._strong, usages)
            return self._outcome(
                second.invoice, [*preliminary, *second.issues], Method.LLM_ESCALATED, usages
            )
        except ReadingFailedError as e:
            log.warning("Reading failed: %s", e)
            issues = [*preliminary, Issue(code="READING_FAILED", message=str(e))]
            return Outcome(None, tuple(issues), Decision.REVIEW, Method.NONE, tuple(usages))

    def _read(self, document: IncomingDocument, model: str, usages: list[Usage]) -> Interpretation:
        reading = self._reader.read(document, model)
        usages.append(reading.usage)
        return interpret(reading.raw, document)

    def _outcome(
        self,
        invoice: ExtractedInvoice,
        issues: list[Issue],
        method: str,
        usages: list[Usage],
    ) -> Outcome:
        all_issues = _unique([*issues, *validation.check(invoice, self._today())])
        return Outcome(invoice, tuple(all_issues), decide(all_issues), method, tuple(usages))


def _is_rejected(issues: list[Issue]) -> bool:
    return any(issue.severity is Severity.REJECTING for issue in issues)


def _unique(issues: list[Issue]) -> list[Issue]:
    return list(dict.fromkeys(issues))
