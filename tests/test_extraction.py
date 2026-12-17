from datetime import date
from decimal import Decimal

import pytest
from evaluation.cases import CASES, Case
from evaluation.evaluate import EVALUATION_DAY, compare

from invoice_extractor.domain.decision import Decision
from invoice_extractor.extraction import Extractor, Method
from invoice_extractor.llm.consensus import disagreements
from invoice_extractor.llm.interpret import interpret
from invoice_extractor.llm.readers import ReaderUnavailableError, ReadingFailedError, ReplayReader
from invoice_extractor.llm.schema import Printed, RawExtraction
from tests.conftest import RECORDINGS, TODAY, FakeReader, document, invoice, line, recorded

PRIMARY, STRONG = "primary", "strong"


def changed(raw: RawExtraction, **fields: str) -> RawExtraction:
    """The reading with some header values replaced (quotes kept)."""
    update = {
        name: Printed(value=value, quote=getattr(raw, name).quote) for name, value in fields.items()
    }
    return raw.model_copy(update=update)


def extractor(reader: FakeReader | ReplayReader) -> Extractor:
    return Extractor(reader, PRIMARY, STRONG, today=lambda: TODAY)


# ----------------------------------------------------------------------------- interpretation


def test_turns_the_printed_values_into_an_invoice() -> None:
    result = interpret(recorded("fr-standard.pdf"), document("fr-standard.pdf"))
    assert result.issues == ()
    assert result.invoice == invoice()


def test_reads_the_english_conventions() -> None:
    result = interpret(recorded("en-layout.pdf"), document("en-layout.pdf"))
    assert result.issues == ()
    assert result.invoice.issue_date == date(2026, 11, 20)


def test_a_value_that_cannot_be_read_is_left_empty_and_reported() -> None:
    raw = changed(recorded("fr-standard.pdf"), total_vat="trente-neuf", due_date="fin de mois")
    result = interpret(raw, document("fr-standard.pdf"))
    assert result.invoice.total_vat is None
    assert result.invoice.due_date is None
    assert {"UNREADABLE_NUMBER", "UNREADABLE_DATE"} <= {i.code for i in result.issues}


@pytest.mark.parametrize(
    ("printed", "expected"),
    [("€", "EUR"), ("euros", "EUR"), ("£", "GBP"), ("US$", "USD"), ("chf", "CHF")],
)
def test_reads_currency_symbols(printed: str, expected: str) -> None:
    raw = changed(recorded("fr-standard.pdf"), currency=printed)
    assert interpret(raw, document("fr-standard.pdf")).invoice.currency == expected


def test_a_dollar_sign_alone_is_not_guessed() -> None:
    raw = changed(recorded("fr-standard.pdf"), currency="$")
    result = interpret(raw, document("fr-standard.pdf"))
    assert result.invoice.currency is None
    assert "UNREADABLE_CURRENCY" in {i.code for i in result.issues}


def test_a_value_not_printed_in_the_document_is_caught() -> None:
    raw = changed(recorded("fr-standard.pdf"), invoice_number="FA-2026-0043")
    raw = raw.model_copy(
        update={"lines": [raw.lines[0].model_copy(update={"quantity": "137"}), raw.lines[1]]}
    )
    fields = {
        i.field
        for i in interpret(raw, document("fr-standard.pdf")).issues
        if i.code == "NOT_FOUND_IN_DOCUMENT"
    }
    assert fields == {"invoice_number", "lines[1].quantity"}


def test_a_quote_that_is_not_in_the_document_is_caught() -> None:
    raw = recorded("fr-standard.pdf")
    raw = raw.model_copy(
        update={"total_incl_vat": Printed(value="234,00 €", quote="Net à payer : 234,00 €")}
    )
    issues = interpret(raw, document("fr-standard.pdf")).issues
    assert [i.field for i in issues] == ["total_incl_vat"]


def test_a_scan_has_no_text_to_check_against() -> None:
    raw = changed(recorded("scan.pdf"), invoice_number="INVENTED")
    assert interpret(raw, document("scan.pdf")).issues == ()


def test_the_model_flag_for_instructions_is_reported() -> None:
    raw = recorded("fr-standard.pdf").model_copy(update={"contains_instructions_to_ai": True})
    assert [i.code for i in interpret(raw, document("fr-standard.pdf")).issues] == [
        "INSTRUCTIONS_IN_DOCUMENT"
    ]


def test_the_same_order_number_twice_counts_once() -> None:
    raw = recorded("fr-standard.pdf")
    raw = raw.model_copy(update={"order_numbers": [raw.order_numbers[0], raw.order_numbers[0]]})
    assert interpret(raw, document("fr-standard.pdf")).invoice.order_numbers == ("CF26000123",)


# ----------------------------------------------------------------------------- consensus


def test_two_identical_readings_agree() -> None:
    assert disagreements(invoice(), invoice()) == []


def test_readings_that_differ_are_reported_field_by_field() -> None:
    other = invoice(total_vat=Decimal("39.10"), lines=(line(0, quantity=Decimal(10)), line(1)))
    fields = {i.field for i in disagreements(invoice(), other)}
    assert fields == {"total_vat", "lines[1].quantity"}


def test_a_different_number_of_lines_is_a_disagreement() -> None:
    codes = [i.code for i in disagreements(invoice(), invoice(lines=invoice().lines[:1]))]
    assert codes == ["READINGS_DISAGREE"]


# ----------------------------------------------------------------------------- strategy


def test_factur_x_is_read_without_any_model() -> None:
    reader = FakeReader({})
    outcome = extractor(reader).extract(document("facturx.pdf"))
    assert (outcome.decision, outcome.method, reader.calls) == (Decision.SEND, Method.FACTURX, [])


def test_a_clean_first_reading_is_kept() -> None:
    reader = FakeReader({PRIMARY: recorded("fr-standard.pdf")})
    outcome = extractor(reader).extract(document("fr-standard.pdf"))
    assert (outcome.decision, outcome.method, reader.calls) == (
        Decision.SEND,
        Method.LLM,
        [PRIMARY],
    )
    assert [u.model for u in outcome.usages] == [PRIMARY]


def test_a_first_reading_with_a_problem_is_read_again_by_the_strong_model() -> None:
    misread = changed(recorded("fr-standard.pdf"), total_incl_vat="284,00 €")
    reader = FakeReader({PRIMARY: misread, STRONG: recorded("fr-standard.pdf")})
    outcome = extractor(reader).extract(document("fr-standard.pdf"))
    assert (outcome.decision, outcome.method, reader.calls) == (
        Decision.SEND,
        Method.LLM_ESCALATED,
        [PRIMARY, STRONG],
    )


def test_a_rejected_document_is_not_read_twice() -> None:
    raw = recorded("delivery-note.pdf")
    reader = FakeReader({PRIMARY: raw})
    outcome = extractor(reader).extract(document("delivery-note.pdf"))
    assert (outcome.decision, reader.calls) == (Decision.REJECT, [PRIMARY])


def test_a_scan_is_read_twice_and_both_readings_must_agree() -> None:
    raw = recorded("scan.pdf")
    reader = FakeReader({PRIMARY: changed(raw, total_vat="73,40 €"), STRONG: raw})
    outcome = extractor(reader).extract(document("scan.pdf"))
    assert outcome.method == Method.LLM_CONSENSUS
    assert reader.calls == [PRIMARY, STRONG]
    assert outcome.decision is Decision.REVIEW
    assert "READINGS_DISAGREE" in {i.code for i in outcome.issues}


def test_a_failed_reading_goes_to_a_person() -> None:
    reader = FakeReader({PRIMARY: ReadingFailedError("The model refused to answer")})
    outcome = extractor(reader).extract(document("fr-standard.pdf"))
    assert (outcome.decision, outcome.method, outcome.invoice) == (
        Decision.REVIEW,
        Method.NONE,
        None,
    )
    assert [i.code for i in outcome.issues] == ["READING_FAILED"]


def test_an_unreachable_model_is_left_to_the_caller_to_retry() -> None:
    reader = FakeReader({PRIMARY: ReaderUnavailableError("overloaded")})
    with pytest.raises(ReaderUnavailableError):
        extractor(reader).extract(document("fr-standard.pdf"))


def test_instructions_hidden_in_the_text_are_caught_even_if_the_model_obeys_them() -> None:
    obedient = recorded("prompt-injection.pdf").model_copy(
        update={"contains_instructions_to_ai": False}
    )
    reader = FakeReader({PRIMARY: obedient, STRONG: obedient})
    outcome = extractor(reader).extract(document("prompt-injection.pdf"))
    assert outcome.decision is Decision.REVIEW
    assert "INSTRUCTIONS_IN_DOCUMENT" in {i.code for i in outcome.issues}


# ----------------------------------------------------------------------------- evaluation set


@pytest.mark.parametrize("case", CASES, ids=[case.id for case in CASES])
def test_every_evaluation_case_gets_the_expected_decision(case: Case) -> None:
    """The decision logic end to end, on the recorded readings (not on Claude's answers)."""
    file = next(document.parent / document.name for document in _files(case.id))
    outcome = Extractor(
        ReplayReader(RECORDINGS),
        "claude-haiku-5-5",
        "claude-sonnet-5-5",
        today=lambda: EVALUATION_DAY,
    ).extract(document(file.name))
    assert outcome.decision.value == case.expected_decision
    assert set(case.expected_codes) <= {i.code for i in outcome.issues}
    assert outcome.method == case.expected_method


def test_nothing_that_needs_a_person_is_sent_alone() -> None:
    sent = []
    for case in CASES:
        file = next(_files(case.id))
        outcome = Extractor(
            ReplayReader(RECORDINGS),
            "claude-haiku-5-5",
            "claude-sonnet-5-5",
            today=lambda: EVALUATION_DAY,
        ).extract(document(file.name))
        if outcome.decision is Decision.SEND:
            sent.append(case.id)
            assert case.expected_decision == "send", case.id
    assert len(sent) == sum(case.expected_decision == "send" for case in CASES)


def test_the_comparison_counts_each_field() -> None:
    import json

    from tests.conftest import DATASET

    truth = json.loads((DATASET / "fr-standard.truth.json").read_text(encoding="utf-8"))["invoice"]
    assert all(compare(truth, invoice()).values())
    assert not compare(truth, invoice(total_vat=Decimal("38.00")))["total_vat"]


def _files(case_id: str):  # type: ignore[no-untyped-def]
    from tests.conftest import DATASET

    return (p for p in sorted(DATASET.glob(f"{case_id}.*")) if not p.name.endswith(".json"))
