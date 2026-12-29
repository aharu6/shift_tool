"""起動画面（#374）の入力検証テスト。"""
import pytest

from launcher import validate_settings


def test_mode1_valid():
    s = validate_settings(1, "2027", "1", "11")
    assert (s.mode, s.year, s.month, s.offrequest_day) == (1, 2027, 1, 11.0)


def test_mode1_half_day():
    assert validate_settings(1, "2027", "2", "10.5").offrequest_day == 10.5


def test_mode2_no_offrequest():
    s = validate_settings(2, "2027", "1", "")
    assert s.offrequest_day is None


def test_mode3_4_no_year_month():
    assert validate_settings(3, "", "", "").mode == 3
    assert validate_settings(4, "", "", "").mode == 4


@pytest.mark.parametrize(
    "args",
    [
        (0, "2027", "1", "11"),
        (1, "abc", "1", "11"),
        (1, "2027", "13", "11"),
        (1, "2027", "1", ""),
        (1, "2027", "1", "10.3"),
        (2, "2027", "0", ""),
    ],
)
def test_invalid(args):
    with pytest.raises(ValueError):
        validate_settings(*args)
