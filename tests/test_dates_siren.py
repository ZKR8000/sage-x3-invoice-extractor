from datetime import date

import pytest

from invoice_extractor.domain.dates import UnreadableDateError, parse_date
from invoice_extractor.domain.numbers import NumberFormat
from invoice_extractor.domain.siren import is_valid_siren, siren_from


@pytest.mark.parametrize(
    ("text", "number_format", "expected"),
    [
        ("20/11/2026", NumberFormat.FR, date(2026, 11, 20)),
        ("Date : 20/11/2026", NumberFormat.FR, date(2026, 11, 20)),
        ("03/04/2026", NumberFormat.FR, date(2026, 4, 3)),
        ("03/04/2026", NumberFormat.EN, date(2026, 3, 4)),
        ("25/12/26", None, date(2026, 12, 25)),
        ("12/25/2026", None, date(2026, 12, 25)),
        ("05.05.2026", None, date(2026, 5, 5)),
        ("2026-11-20", None, date(2026, 11, 20)),
        ("20 novembre 2026", None, date(2026, 11, 20)),
        ("1er décembre 2026", None, date(2026, 12, 1)),
        ("20 févr. 2026", None, date(2026, 2, 20)),
        ("November 20, 2026", None, date(2026, 11, 20)),
        ("Nov. 3rd 2026", None, date(2026, 11, 3)),
        ("20 August 2026", None, date(2026, 8, 20)),
    ],
)
def test_reads_printed_dates(text: str, number_format: NumberFormat | None, expected: date) -> None:
    assert parse_date(text, number_format) == expected


@pytest.mark.parametrize("text", ["", "demain", "31/02/2026", "20 brumaire 2026", "13/13/2026"])
def test_refuses_what_is_not_a_date(text: str) -> None:
    with pytest.raises(UnreadableDateError):
        parse_date(text, NumberFormat.FR)


def test_does_not_guess_day_and_month() -> None:
    with pytest.raises(UnreadableDateError, match="told apart"):
        parse_date("03/04/2026")


@pytest.mark.parametrize("siren", ["123456782", "987654324", "111111118"])
def test_valid_sirens(siren: str) -> None:
    assert is_valid_siren(siren)


@pytest.mark.parametrize("siren", ["123456789", "12345678", "12345678a", ""])
def test_invalid_sirens(siren: str) -> None:
    assert not is_valid_siren(siren)


@pytest.mark.parametrize(
    ("printed", "expected"),
    [
        ("123 456 782", "123456782"),
        ("123 456 782 00011", "123456782"),
        ("FR 40 123456782", "123456782"),
        ("FR40123456782", "123456782"),
        ("123 456 789", None),
        ("SIRET inconnu", None),
    ],
)
def test_finds_the_siren_in_a_siret_or_a_vat_number(printed: str, expected: str | None) -> None:
    assert siren_from(printed) == expected
