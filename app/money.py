"""
Money handling for Zambian Kwacha (ZMW).

Amounts are always whole numbers of ngwee (1 Kwacha = 100 ngwee), never floats.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

CURRENCY = "ZMW"  # ISO 4217 code for the Zambian Kwacha
NGWEE_PER_KWACHA = 100
BASIS_POINTS = 10_000  # 1 bp = 0.01%, so 250 bp = 2.5%
TWO_PLACES = Decimal("0.01")


class MoneyError(ValueError):
    """Raised for invalid amounts or currencies."""


@dataclass(frozen=True, order=True)
class Money:
    """
    An amount of money in ngwee. Immutable (frozen) so it can never change by accident.
    """

    ngwee: int
    currency: str = CURRENCY

    def __post_init__(self) -> None:
        # bool is a subclass of int in Python, so it has to be blocked on purpose
        if not isinstance(self.ngwee, int) or isinstance(self.ngwee, bool):
            raise MoneyError("Money must be a whole number of ngwee (int), never a float")
        if self.currency != CURRENCY:
            raise MoneyError(f"Only {CURRENCY} is supported, got {self.currency!r}")

    # -------------------------------
    # Creating money
    # -------------------------------
    @classmethod
    def from_kwacha(cls, amount: str | int | Decimal) -> Money:
        """Converts a Kwacha amount like "150.50" into Money(15050)."""
        if isinstance(amount, float):
            raise MoneyError("Pass Kwacha as a string or Decimal, not a float (floats round)")
        try:
            value = Decimal(str(amount))
        except InvalidOperation:
            raise MoneyError(f"Not a valid amount: {amount!r}") from None
        if not value.is_finite():
            raise MoneyError(f"Not a valid amount: {amount!r}")

        ngwee = value * NGWEE_PER_KWACHA
        if ngwee != ngwee.to_integral_value():
            raise MoneyError("Kwacha amounts can have at most 2 decimal places (ngwee)")
        return cls(int(ngwee))

    @classmethod
    def zero(cls) -> Money:
        return cls(0)

    # -------------------------------
    # Arithmetic
    # -------------------------------
    def __add__(self, other: Money) -> Money:
        self._check_same_currency(other)
        return Money(self.ngwee + other.ngwee, self.currency)

    def __sub__(self, other: Money) -> Money:
        self._check_same_currency(other)
        return Money(self.ngwee - other.ngwee, self.currency)

    def __neg__(self) -> Money:
        return Money(-self.ngwee, self.currency)

    def is_positive(self) -> bool:
        return self.ngwee > 0

    def percentage(self, basis_points: int) -> Money:
        """
        Calculates a percentage of this amount, rounded half up to the nearest ngwee.
        Integer maths only (no floats, no Decimal rounding surprises).
        """
        if self.ngwee < 0 or basis_points < 0:
            raise MoneyError("Percentages are only calculated on positive amounts")
        # Adding half the divisor before dividing rounds .5 up
        return Money((self.ngwee * basis_points + BASIS_POINTS // 2) // BASIS_POINTS)

    def split_fee(self, basis_points: int) -> tuple[Money, Money]:
        """Splits a payment into (fee, net). fee + net always equals the original amount."""
        fee = self.percentage(basis_points)
        return fee, self - fee

    # -------------------------------
    # Display
    # -------------------------------
    def to_kwacha(self) -> Decimal:
        """Kwacha with exactly 2 decimals: Decimal("150.50"), never Decimal("150.5")."""
        return (Decimal(self.ngwee) / NGWEE_PER_KWACHA).quantize(TWO_PLACES)

    def format(self) -> str:
        """Human-readable amount, e.g. K1,234.50 or -K5.00"""
        sign = "-" if self.ngwee < 0 else ""
        kwacha, ngwee = divmod(abs(self.ngwee), NGWEE_PER_KWACHA)
        return f"{sign}K{kwacha:,}.{ngwee:02d}"

    def __str__(self) -> str:
        return self.format()

    def _check_same_currency(self, other: Money) -> None:
        if not isinstance(other, Money):
            raise MoneyError(f"Can't combine Money with {type(other).__name__}")
        if other.currency != self.currency:
            raise MoneyError("Can't mix currencies")
