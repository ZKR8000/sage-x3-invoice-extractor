"""French company identifiers. A SIREN is 9 digits with a Luhn check digit; a SIRET starts with
the SIREN, and a French VAT number ends with it."""

from __future__ import annotations

import re

_DIGITS = re.compile(r"\D")


def is_valid_siren(siren: str) -> bool:
    if not re.fullmatch(r"\d{9}", siren):
        return False
    total = 0
    for index, char in enumerate(reversed(siren)):
        digit = int(char)
        if index % 2 == 1:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def siren_from(identifier: str) -> str | None:
    """The SIREN in a printed SIREN, SIRET or French VAT number, if it is valid."""
    text = identifier.strip().upper().replace(" ", "")
    if text.startswith("FR") and len(text) == 13:
        candidate = text[4:]
    else:
        digits = _DIGITS.sub("", text)
        candidate = digits[:9] if len(digits) in (9, 14) else ""
    return candidate if is_valid_siren(candidate) else None
