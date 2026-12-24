"""
Zambian mobile numbers (MSISDNs).

Format: +260 followed by a 9-digit national number, e.g. +260 96 1234567.
Prefixes come from ZICTA's numbering plan (ITU Operational Bulletin 1309, Dec 2024).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

COUNTRY_CODE = "260"

# Prefix -> operator. Reserved prefixes (55, 56, 58, 78) aren't in use yet, so they're
# left out on purpose. Update this table when ZICTA assigns new ranges.
OPERATOR_PREFIXES = {
    "95": "zamtel",
    "75": "zamtel",
    "96": "mtn",
    "76": "mtn",
    "97": "airtel",
    "77": "airtel",
    "57": "airtel",  # Assigned 23 Dec 2024
    "98": "beeline",
}

_SEPARATORS = re.compile(r"[\s\-().]")


class PhoneNumberError(ValueError):
    """Raised for numbers that aren't valid Zambian mobile numbers."""


@dataclass(frozen=True)
class Msisdn:
    """A Zambian mobile number, stored as digits only: 260XXXXXXXXX."""

    digits: str

    @property
    def e164(self) -> str:
        """International format: +260961234567"""
        return f"+{self.digits}"

    @property
    def national(self) -> str:
        """Local format: 0961234567"""
        return f"0{self.digits[3:]}"

    @property
    def prefix(self) -> str:
        return self.digits[3:5]

    @property
    def operator_hint(self) -> str:
        """
        Operator the prefix was assigned to. Only a hint: with number portability a
        customer can keep their number when they switch networks.
        """
        return OPERATOR_PREFIXES[self.prefix]

    def masked(self) -> str:
        """Safe for logs and dashboards: +26096****567"""
        return f"+{self.digits[:5]}****{self.digits[-3:]}"

    def __str__(self) -> str:
        return self.e164


def parse_msisdn(text: str) -> Msisdn:
    """
    Accepts the ways people actually type numbers and returns one standard form.
    "+260 96 123 4567", "260961234567", "0961234567" and "961234567" are all the same number.
    """
    if not isinstance(text, str):
        raise PhoneNumberError("Phone number must be text")

    # 1. Remove spaces, dashes, brackets and dots
    cleaned = _SEPARATORS.sub("", text)

    # 2. Strip the country code or the leading 0
    if cleaned.startswith("+"):
        cleaned = cleaned[1:]
    if cleaned.startswith(COUNTRY_CODE) and len(cleaned) == 12:
        national = cleaned[3:]
    elif cleaned.startswith("0") and len(cleaned) == 10:
        national = cleaned[1:]
    else:
        national = cleaned

    # 3. Validate what's left
    if not national.isdigit() or len(national) != 9:
        raise PhoneNumberError(f"Not a Zambian mobile number: {text!r}")
    if national[:2] not in OPERATOR_PREFIXES:
        raise PhoneNumberError(f"Unknown mobile prefix 0{national[:2]} in {text!r}")

    return Msisdn(COUNTRY_CODE + national)
