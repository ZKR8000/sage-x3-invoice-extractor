"""Amounts and quantities as printed on French and English invoices, turned into exact decimals.

The model reports numbers as they are printed; this module, not the model, decides what they mean.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from enum import StrEnum


class NumberFormat(StrEnum):
    """Conventions of the document. French: 1 234,56. English: 1,234.56."""

    FR = "fr"
    EN = "en"


class UnreadableNumberError(ValueError):
    """The text is not a number, or could mean two different numbers."""


_SPACES = re.compile(r"[\s\u00a0\u202f\u2009']")
_CURRENCY = re.compile(r"(?i)(eur|usd|gbp|chf|€|\$|£|%)")
_GROUPED = r"[1-9]\d{{0,2}}(?:{sep}\d{{3}})+"


def parse_decimal(text: str, number_format: NumberFormat | None = None) -> Decimal:
    """Reads a printed number.

    A separator followed by exactly three digits could separate thousands or decimals ("1,234");
    the document's number format decides, and without it the number is refused rather than
    guessed.
    """
    raw = _SPACES.sub("", _CURRENCY.sub("", text)).strip()
    negative = False
    if raw.startswith("(") and raw.endswith(")"):
        negative, raw = True, raw[1:-1]
    if raw.startswith("-") or raw.startswith("\u2212"):
        negative, raw = True, raw[1:]
    elif raw.endswith("-"):
        negative, raw = True, raw[:-1]
    if raw.startswith("+"):
        raw = raw[1:]
    if not raw or not re.fullmatch(r"[\d.,]+", raw):
        raise UnreadableNumberError(f"not a number: {text!r}")

    normalized = _normalize(raw, number_format, text)
    try:
        value = Decimal(normalized)
    except InvalidOperation as e:
        raise UnreadableNumberError(f"not a number: {text!r}") from e
    return -value if negative else value


def _normalize(raw: str, number_format: NumberFormat | None, original: str) -> str:
    has_comma, has_dot = "," in raw, "." in raw
    if has_comma and has_dot:
        decimal_separator = "," if raw.rfind(",") > raw.rfind(".") else "."
        group_separator = "." if decimal_separator == "," else ","
        integer, _, fraction = raw.rpartition(decimal_separator)
        if not re.fullmatch(_GROUPED.format(sep=re.escape(group_separator)), integer) and not (
            integer.isdigit()
        ):
            raise UnreadableNumberError(f"inconsistent separators: {original!r}")
        if not fraction.isdigit():
            raise UnreadableNumberError(f"inconsistent separators: {original!r}")
        return integer.replace(group_separator, "") + "." + fraction
    if not has_comma and not has_dot:
        return raw
    separator = "," if has_comma else "."
    if raw.count(separator) > 1:
        if re.fullmatch(_GROUPED.format(sep=re.escape(separator)), raw):
            return raw.replace(separator, "")
        raise UnreadableNumberError(f"not a number: {original!r}")
    integer, fraction = raw.split(separator)
    if not integer:
        integer = "0"
    could_be_thousands = len(fraction) == 3 and re.fullmatch(r"[1-9]\d{0,2}", integer)
    if not could_be_thousands:
        return integer + "." + fraction
    if number_format is None:
        raise UnreadableNumberError(f"ambiguous without the document's number format: {original!r}")
    thousands_separator = "," if number_format is NumberFormat.EN else "."
    if separator == thousands_separator:
        return integer + fraction
    return integer + "." + fraction
