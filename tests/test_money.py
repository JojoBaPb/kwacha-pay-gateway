from decimal import Decimal

import pytest

from app.money import Money, MoneyError

# -------------------------------
# Creating money
# -------------------------------


def test_kwacha_strings_become_ngwee():
    assert Money.from_kwacha("150.50") == Money(15050)
    assert Money.from_kwacha("0.01") == Money(1)
    assert Money.from_kwacha(20) == Money(2000)
    assert Money.from_kwacha(Decimal("1234.5")) == Money(123450)


def test_floats_are_refused():
    # 0.1 + 0.2 is 0.30000000000000004 in floating point. Money must never touch floats.
    with pytest.raises(MoneyError):
        Money.from_kwacha(0.1)
    with pytest.raises(MoneyError):
        Money(10.0)


def test_booleans_are_refused():
    with pytest.raises(MoneyError):
        Money(True)


def test_more_than_two_decimals_is_refused():
    with pytest.raises(MoneyError):
        Money.from_kwacha("1.005")


@pytest.mark.parametrize("bad", ["abc", "", "NaN", "Infinity"])
def test_garbage_is_refused(bad):
    with pytest.raises(MoneyError):
        Money.from_kwacha(bad)


def test_only_kwacha_is_supported():
    with pytest.raises(MoneyError):
        Money(100, "USD")


# -------------------------------
# Arithmetic
# -------------------------------


def test_adding_and_subtracting():
    assert Money(150) + Money(50) == Money(200)
    assert Money(150) - Money(200) == Money(-50)
    assert -Money(5) == Money(-5)


def test_money_cannot_be_mixed_with_plain_numbers():
    with pytest.raises(MoneyError):
        Money(100) + 5


@pytest.mark.parametrize(
    ("ngwee", "basis_points", "expected_fee"),
    [
        (10_000, 250, 250),  # K100.00 at 2.5% = K2.50
        (100, 250, 3),  # K1.00 at 2.5% = 2.5 ngwee -> rounds half up to 3
        (99, 250, 2),  # 2.475 ngwee -> 2
        (1, 250, 0),  # tiny amounts can have zero fee
        (12_345, 0, 0),  # free plan
        (12_345, 10_000, 12_345),  # 100%
    ],
)
def test_fee_rounding(ngwee, basis_points, expected_fee):
    assert Money(ngwee).percentage(basis_points) == Money(expected_fee)


def test_fee_plus_net_always_equals_the_payment():
    # The ledger depends on this: not a single ngwee may appear or disappear.
    for ngwee in range(0, 5_000, 7):
        for basis_points in (0, 1, 99, 150, 250, 333, 10_000):
            amount = Money(ngwee)
            fee, net = amount.split_fee(basis_points)
            assert fee + net == amount
            assert fee.ngwee >= 0 and net.ngwee >= 0


# -------------------------------
# Display
# -------------------------------


@pytest.mark.parametrize(
    ("ngwee", "text"),
    [
        (0, "K0.00"),
        (5, "K0.05"),
        (15050, "K150.50"),
        (123456789, "K1,234,567.89"),
        (-500, "-K5.00"),
    ],
)
def test_formatting(ngwee, text):
    assert Money(ngwee).format() == text


def test_to_kwacha():
    assert Money(15050).to_kwacha() == Decimal("150.50")


def test_to_kwacha_always_has_two_decimals():
    # Providers want "150.50", not "150.5" (found while testing the MTN adapter)
    assert str(Money(15050).to_kwacha()) == "150.50"
    assert str(Money(100).to_kwacha()) == "1.00"
