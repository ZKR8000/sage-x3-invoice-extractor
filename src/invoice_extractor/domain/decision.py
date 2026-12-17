"""What happens to a document after it was read and checked."""

from __future__ import annotations

from enum import StrEnum

from invoice_extractor.domain.model import Issue, Severity


class Decision(StrEnum):
    SEND = "send"
    REVIEW = "review"
    REJECT = "reject"


def decide(issues: list[Issue]) -> Decision:
    """Nothing goes to the hub on its own unless every check passed. When in doubt, a person
    decides: a wrong invoice entered automatically costs more than a minute of review."""
    if any(issue.severity is Severity.REJECTING for issue in issues):
        return Decision.REJECT
    if issues:
        return Decision.REVIEW
    return Decision.SEND
