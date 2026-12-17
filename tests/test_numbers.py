from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from invoice_extractor.domain.numbers import NumberFormat, UnreadableNumberError, parse_decimal

FR, EN = NumberFormat.FR, NumberFormat.EN


@pytest.mark.parametrize(
    ("text", "number_format", "expected"),
    [
        ("1 234,56 €", FR, "1234.56"),
        ("1\u202f234,56", FR, "1234.56"),
        ("1.234,56", FR, "1234.56"),
        ("1,234.56", EN, "1234.56"),
        ("12 500,00", FR, "12500.00"),
        ("0,035", FR, "0.035"),
        ("0.035", EN, "0.035"),
        ("2 000", FR, "2000"),
        ("2,000", EN, "2000"),
        ("2.000", FR, "2000"),
        ("1,5", None, "1.5"),
        ("-3,90 €", FR, "-3.90"),
        ("3,90-", FR, "-3.90"),
        ("(3.90)", EN, "-3.90"),
        ("EUR 1,250.00", EN, "1250.00"),
        ("20 %", FR, "20"),
        ("5,5 %", FR, "5.5"),
        ("1 234 567,89", FR, "1234567.89"),
        ("1,234,567.89", EN, "1234567.89"),
        ("+12", None, "12"),
        (",50", FR, "0.50"),
    ],
)
def test_reads_printed_numbers(
    text: str, number_format: NumberFormat | None, expected: str
) -> None:
    assert parse_decimal(text, number_format) == Decimal(expected)


@pytest.mark.parametrize("text", ["", "abc", "1,2,3", "12,34.56,7", "1.2.3,4", "--", "1,23x"])
def test_refuses_what_is_not_a_number(text: str) -> None:
    with pytest.raises(UnreadableNumberError):
        parse_decimal(text, FR)


def test_refuses_to_guess_a_three_digit_group_without_the_document_convention() -> None:
    with pytest.raises(UnreadableNumberError, match="ambiguous"):
        parse_decimal("1,234")


def test_the_convention_settles_a_three_digit_group() -> None:
    assert parse_decimal("1,234", FR) == Decimal("1.234")
    assert parse_decimal("1,234", EN) == Decimal("1234")


amounts = st.decimals(min_value=0, max_value=10**9, places=2, allow_nan=False, allow_infinity=False)


@given(amounts)
def test_reads_back_any_french_amount(value: Decimal) -> None:
    integer, _, fraction = f"{value:.2f}".partition(".")
    printed = f"{int(integer):,}".replace(",", " ") + "," + fraction
    assert parse_decimal(printed, FR) == value


@given(amounts)
def test_reads_back_any_english_amount(value: Decimal) -> None:
    assert parse_decimal(f"{value:,.2f}", EN) == value
