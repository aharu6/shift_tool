"""複合希望を要素ごとに分解する判定のテスト（#111）。

方針（2026-11-30 決定）: 複合希望は1日単位に丸めず要素ごとに判定する。
- 出◎ → 出勤かつ当直
- 出× → 出勤（当直不可）
- AM出・PM指 → AMは出勤、PMは休み
- AM有PM指・AM指PM有 → 終日休み
- 当直不可＋午後の出勤希望（×PM出 / PM出×）も要素ごとに扱う
"""

import pytest

from optimizer.method.base_constraint import BaseConstraint
from optimizer.method.half_day import parse_half_day
from optimizer.mode1.shift_optimizer import ShiftOptimizer

normalize = ShiftOptimizer._normalize_mode1_hope


@pytest.mark.parametrize(
    "text, expected",
    [
        # 決定済みの基本ケース
        ("出◎", [1, 8]),
        ("出×", [1, 2]),
        ("出当×", [1, 2]),
        ("AM出PM指", 9),
        ("AM有PM指", [4, 14]),
        ("AM指PM有", [14, 4]),
        # 「出勤◎」も出◎と同じく出勤＋当直として扱う
        ("出勤◎", [1, 8]),
        # 当直不可の×は先頭でも末尾でもよい（#37の「当直不可＋午後の出勤希望」）
        ("×PM出", [10, 2]),
        ("PM出×", [10, 2]),
        ("×AM出", [9, 2]),
        ("AM出×", [9, 2]),
        # 半日希望＋当直希望は、半日のコードに当直(8)を足す
        ("AM出◎", [9, 8]),
        ("PM出◎", [10, 8]),
        ("AM出PM出◎", [1, 8]),
        ("AM指◎", [10, 8]),
    ],
)
def test_composite_hope_is_decomposed_into_elements(text, expected):
    assert normalize(text) == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        # ×の位置や末尾◎に左右されず、時間帯の状態が取れること
        ("×PM出", ({"AM": False, "PM": True}, {})),
        ("PM出×", ({"AM": False, "PM": True}, {})),
        ("AM出◎", ({"AM": True, "PM": False}, {})),
        ("AM出PM指", ({"AM": True, "PM": False}, {"PM": "指"})),
        ("AM有PM指", ({"AM": False, "PM": False}, {"AM": "有", "PM": "指"})),
    ],
)
def test_parse_half_day_reads_elements(text, expected):
    assert parse_half_day(text) == expected


def test_normalized_composites_match_each_element():
    """分解後の値は、要素ごとの _hope_matches 判定にそのまま使えること。"""
    # _hope_matches は self を使わないため、None を渡して直接呼ぶ
    def matches(value, targets):
        return BaseConstraint._hope_matches(None, value, targets)

    value = normalize("出◎")
    assert matches(value, {1}) and matches(value, {8})

    value = normalize("×PM出")
    assert matches(value, {10}) and matches(value, {2})
    assert not matches(value, {8})

    value = normalize("AM有PM指")
    assert matches(value, {4}) and matches(value, {14})
