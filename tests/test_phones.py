import pytest

from app.phones import PhoneNumberError, parse_msisdn


@pytest.mark.parametrize(
    "typed",
    [
        "+260961234567",
        "260961234567",
        "0961234567",
        "961234567",
        "+260 96 123 4567",
        "096-123-4567",
    ],
)
def test_every_common_way_of_typing_a_number_gives_the_same_result(typed):
    assert parse_msisdn(typed).digits == "260961234567"


def test_formats():
    number = parse_msisdn("0961234567")
    assert number.e164 == "+260961234567"
    assert number.national == "0961234567"
    assert number.masked() == "+26096****567"


@pytest.mark.parametrize(
    ("typed", "operator"),
    [
        ("0961234567", "mtn"),
        ("0761234567", "mtn"),
        ("0971234567", "airtel"),
        ("0771234567", "airtel"),
        ("0571234567", "airtel"),
        ("0951234567", "zamtel"),
        ("0751234567", "zamtel"),
        ("0981234567", "beeline"),
    ],
)
def test_operator_hints(typed, operator):
    assert parse_msisdn(typed).operator_hint == operator


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "abc",
        "0961234",  # too short
        "09612345678",  # too long
        "0211234567",  # Lusaka landline, not mobile
        "0561234567",  # reserved prefix, not in use yet
        "+27821234567",  # South African number
    ],
)
def test_invalid_numbers_are_refused(bad):
    with pytest.raises(PhoneNumberError):
        parse_msisdn(bad)


def test_masked_numbers_hide_the_middle_digits():
    assert "1234" not in parse_msisdn("0961234567").masked()
