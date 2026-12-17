"""Dates as printed on French and English invoices."""

from __future__ import annotations

import re
import unicodedata
from datetime import date

from invoice_extractor.domain.numbers import NumberFormat


class UnreadableDateError(ValueError):
    """The text is not a date, or the day and the month cannot be told apart."""


_MONTHS = {
    "janvier": 1, "janv": 1, "january": 1, "jan": 1,
    "fevrier": 2, "fevr": 2, "fev": 2, "february": 2, "feb": 2,
    "mars": 3, "march": 3, "mar": 3,
    "avril": 4, "avr": 4, "april": 4, "apr": 4,
    "mai": 5, "may": 5,
    "juin": 6, "june": 6, "jun": 6,
    "juillet": 7, "juil": 7, "july": 7, "jul": 7,
    "aout": 8, "august": 8, "aug": 8,
    "septembre": 9, "sept": 9, "september": 9, "sep": 9,
    "octobre": 10, "oct": 10, "october": 10,
    "novembre": 11, "nov": 11, "november": 11,
    "decembre": 12, "dec": 12, "december": 12,
}  # fmt: skip

_ISO = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
_NUMERIC = re.compile(r"\b(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4}|\d{2})\b")
_DAY_MONTH_YEAR = re.compile(r"(\d{1,2})(?:er|st|nd|rd|th)?\s+([a-z]+)\.?\s+(\d{4})")
_MONTH_DAY_YEAR = re.compile(r"([a-z]+)\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})")


def parse_date(text: str, number_format: NumberFormat | None = None) -> date:
    """Reads a printed date. 03/04/2026 is 3 April in French and 4 March in English: without the
    document's convention, such a date is refused rather than guessed."""
    cleaned = _plain(text)
    try:
        if m := _ISO.search(cleaned):
            return date(int(m[1]), int(m[2]), int(m[3]))
        if m := _NUMERIC.search(cleaned):
            return _numeric(int(m[1]), int(m[2]), _year(m[3]), number_format, text)
        if m := _DAY_MONTH_YEAR.search(cleaned):
            return date(int(m[3]), _month(m[2], text), int(m[1]))
        if m := _MONTH_DAY_YEAR.search(cleaned):
            return date(int(m[3]), _month(m[1], text), int(m[2]))
    except ValueError as e:
        if isinstance(e, UnreadableDateError):
            raise
        raise UnreadableDateError(f"not a date: {text!r}") from e
    raise UnreadableDateError(f"not a date: {text!r}")


def _numeric(first: int, second: int, year: int, fmt: NumberFormat | None, text: str) -> date:
    if first > 12 or fmt is NumberFormat.FR:
        return date(year, second, first)
    if second > 12 or fmt is NumberFormat.EN:
        return date(year, first, second)
    if first == second:
        return date(year, first, second)
    raise UnreadableDateError(f"day and month cannot be told apart: {text!r}")


def _year(text: str) -> int:
    return 2000 + int(text) if len(text) == 2 else int(text)


def _month(name: str, text: str) -> int:
    month = _MONTHS.get(name)
    if month is None:
        raise UnreadableDateError(f"unknown month in {text!r}")
    return month


def _plain(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in decomposed if not unicodedata.combining(c)).replace("\u00a0", " ")
