"""Runs the extractor over the evaluation set and reports what it decided and how well it read.

    uv run python -m evaluation.evaluate                    # offline: recorded readings
    EXTRACTOR_ANTHROPIC_API_KEY=... uv run python -m evaluation.evaluate --reader claude

Offline, the run checks the decision logic end to end (the readings are recorded, not Claude's).
With ``--reader claude`` it measures Claude: field accuracy, cost and time per document.

The figure that matters most is "unsafe sends": invoices sent to the hub on their own although
they should have gone to a person. It must stay at zero.
"""

from __future__ import annotations

import argparse
import json
import time
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import anthropic

from invoice_extractor.config import Settings
from invoice_extractor.domain.model import ExtractedInvoice
from invoice_extractor.extraction import Extractor, Outcome
from invoice_extractor.llm.readers import ClaudeReader, InvoiceReader, ReplayReader
from invoice_extractor.reading.document import inspect

ROOT = Path(__file__).parent
EVALUATION_DAY = date(2026, 12, 17)
"""Fixed, so that "issued in the future" means the same thing on every run."""


@dataclass
class Result:
    case: str
    description: str
    expected_decision: str
    decision: str
    expected_method: str
    method: str
    expected_codes: list[str]
    codes: list[str]
    cost_usd: Decimal
    seconds: float
    fields: dict[str, bool] = field(default_factory=dict)

    @property
    def correct(self) -> bool:
        return (
            self.decision == self.expected_decision
            and set(self.expected_codes) <= set(self.codes)
            and self.method == self.expected_method
        )

    @property
    def unsafe_send(self) -> bool:
        return self.decision == "send" and self.expected_decision != "send"


def evaluate(reader: InvoiceReader, primary: str, strong: str) -> list[Result]:
    extractor = Extractor(reader, primary, strong, today=lambda: EVALUATION_DAY)
    results = []
    for truth_path in sorted((ROOT / "dataset").glob("*.truth.json")):
        truth = json.loads(truth_path.read_text(encoding="utf-8"))
        document = inspect((truth_path.parent / truth["file"]).read_bytes())
        started = time.monotonic()
        outcome = extractor.extract(document)
        results.append(_result(truth, outcome, time.monotonic() - started))
    return results


def _result(truth: dict[str, Any], outcome: Outcome, seconds: float) -> Result:
    fields = {}
    if outcome.invoice is not None and truth["expected_decision"] != "reject":
        fields = compare(truth["invoice"], outcome.invoice)
    return Result(
        case=truth["case"],
        description=truth["description"],
        expected_decision=truth["expected_decision"],
        decision=outcome.decision.value,
        expected_method=truth["expected_method"],
        method=outcome.method,
        expected_codes=truth["expected_codes"],
        codes=sorted({issue.code for issue in outcome.issues}),
        cost_usd=sum((u.cost_usd for u in outcome.usages), Decimal(0)),
        seconds=round(seconds, 2),
        fields=fields,
    )


def compare(truth: dict[str, Any], invoice: ExtractedInvoice) -> dict[str, bool]:
    """Field by field: is what was read what is printed?"""

    def same(expected: Any, actual: Any) -> bool:
        if expected is None or actual is None:
            return expected is None and actual is None
        if isinstance(actual, Decimal):
            return Decimal(str(expected)) == actual
        return str(expected) == str(actual)

    result = {
        "invoice_number": same(truth["invoice_number"], invoice.invoice_number),
        "issue_date": same(truth["issue_date"], invoice.issue_date),
        "due_date": same(truth["due_date"], invoice.due_date),
        "currency": same(truth["currency"], invoice.currency),
        "supplier_siren": same(truth["supplier_siren"], invoice.supplier.siren)
        or not _valid(truth["supplier_siren"]),
        "buyer_siren": same(truth["buyer_siren"], invoice.buyer.siren),
        "order_numbers": list(invoice.order_numbers) == truth["order_numbers"],
        "total_excl_vat": same(truth["total_excl_vat"], invoice.total_excl_vat),
        "total_vat": same(truth["total_vat"], invoice.total_vat),
        "total_incl_vat": same(truth["total_incl_vat"], invoice.total_incl_vat),
        "line_count": len(truth["lines"]) == len(invoice.lines),
    }
    lines_ok = len(truth["lines"]) == len(invoice.lines) and all(
        same(t["quantity"], line.quantity)
        and same(t["unit_price"], line.unit_price)
        and same(t["net_amount"], line.net_amount)
        and same(t["vat_rate"], line.vat_rate)
        and t["order_line"] == line.order_line
        for t, line in zip(truth["lines"], invoice.lines, strict=False)
    )
    result["lines"] = lines_ok
    return result


def _valid(siren: str) -> bool:
    from invoice_extractor.domain.siren import is_valid_siren  # noqa: PLC0415

    return is_valid_siren(siren)


def report(results: list[Result], reader: str) -> str:
    correct = sum(r.correct for r in results)
    unsafe = [r.case for r in results if r.unsafe_send]
    sent = [r for r in results if r.decision == "send"]
    field_names = sorted({name for r in results for name in r.fields})
    lines = [
        f"# Evaluation ({reader} reader)",
        "",
        *(
            [
                "> Recorded readings, not answers of Claude: this run checks the decision logic "
                "end to end. Run it with `--reader claude` to measure the model.",
                "",
            ]
            if reader == "replay"
            else []
        ),
        f"- Documents: {len(results)}",
        f"- Right decision, reason and method: {correct}/{len(results)}",
        f"- Unsafe sends (sent alone but should have gone to a person): {len(unsafe)}"
        + (f" ({', '.join(unsafe)})" if unsafe else ""),
        f"- Sent without a person: {len(sent)}/{len(results)}",
        f"- Model cost: {sum((r.cost_usd for r in results), Decimal(0)):.4f} USD"
        f", time: {sum(r.seconds for r in results):.1f} s",
        "",
        "## Field accuracy",
        "",
        "| Field | Right |",
        "|---|---|",
    ]
    for name in field_names:
        scored = [r.fields[name] for r in results if name in r.fields]
        lines.append(f"| {name} | {sum(scored)}/{len(scored)} |")
    lines += [
        "",
        "## Cases",
        "",
        "| Case | Expected | Got | Method | Reasons | OK |",
        "|---|---|---|---|---|---|",
    ]
    for r in results:
        lines.append(
            f"| {r.case} | {r.expected_decision} | {r.decision} | {r.method} | "
            f"{', '.join(r.codes) or '—'} | {'yes' if r.correct else '**no**'} |"
        )
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reader", choices=["replay", "claude"], default="replay")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    settings = Settings(_env_file=None)
    reader: InvoiceReader
    if args.reader == "claude":
        if settings.anthropic_api_key is None:
            parser.error("EXTRACTOR_ANTHROPIC_API_KEY is required with --reader claude")
        client = anthropic.Anthropic(api_key=settings.anthropic_api_key.get_secret_value())
        reader = ClaudeReader(client, settings.prices())
    else:
        reader = ReplayReader(ROOT / "recordings")
    results = evaluate(reader, settings.primary_model, settings.strong_model)
    text = report(results, args.reader)
    if args.report:
        args.report.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
