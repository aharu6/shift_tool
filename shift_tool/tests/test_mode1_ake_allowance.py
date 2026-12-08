"""明け許容（#301）のテスト。

「○可」「有可」「指可」「夏可」は、基本は休み希望だが、前日に当直が
入ることだけは許容する希望。当日は朝9時で帰るため勤務はなく、
シフト表では通常の明け（○）として表示され、mode2でも配置されない
（休み扱い）。

実装はペナルティ方式：前日の当直をブロックしない代わりに重い
ペナルティを課し、普段は希望どおりの休み（前日も当直なし）になり、
本当に必要な場合にだけ前日当直＋翌日明けになる。前日当直が入った
日は明けとなり、休暇（有・指・夏）は消費されない。
"""

from types import SimpleNamespace

import pandas as pd
import pytest
from ortools.sat.python import cp_model

from config.hope_mapping import HOPE_MAPPING
from create_calender import _full_day_display_hope
from optimizer.mode1.night_shift.oncall_constraints import OncallConstraints
from optimizer.mode1.primary_shift.work_constraints import WorkConstraints


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("○可", [16, 17]),
        ("有可", [4, 17]),
        ("指可", [14, 17]),
        ("夏可", [15, 17]),
    ],
)
def test_ake_hope_mapping(text, expected):
    """「〜可」の希望が休みコード＋明け許容（17）に変換されること。"""
    assert HOPE_MAPPING[text] == expected


@pytest.mark.parametrize(
    ("hope", "expected"),
    [
        ([14, 17], True),   # 指可は終日休み希望として扱う
        ([16, 17], True),   # ○可も同様
        ([4, 17], True),    # 有可も同様
        ([17], False),      # 許容だけでは休みにならない
        ([14], True),
        ([1, 8], False),
    ],
)
def test_is_full_day_off_hope_ignores_ake_code(hope, expected):
    """終日休み判定では明け許容コード（17）を無視すること。

    明け許容の日は通常の休み希望と同じく終日休み（勤務なし）。
    """
    assert WorkConstraints._is_full_day_off_hope(hope) is expected


@pytest.mark.parametrize(
    ("hope", "expected"),
    [
        ([14, 17], True),   # 指可
        ([16, 17], True),   # ○可
        ([4, 17], True),    # 有可
        ([15, 17], True),   # 夏可
        ([14], False),      # 通常の指定休は明け許容ではない
        ([17], False),      # 17単独は使わない
        (7, False),         # 希望なし
        (14, False),        # 単一コードの指定休
    ],
)
def test_is_ake_allowance_hope(hope, expected):
    """明け許容の判定が、休みコード＋17の組み合わせだけに効くこと。"""
    constraint = OncallConstraints.__new__(OncallConstraints)
    assert constraint._is_ake_allowance_hope(hope) is expected


def _oncall_constraint(next_day_hope):
    """add_daily_oncall を単体で試すための最小の制約オブジェクト。

    スタッフ4名（A〜D）。Aの2日目に next_day_hope を入れる。
    ペア変数は全ペア・全日分を用意する。
    """
    constraint = OncallConstraints.__new__(OncallConstraints)
    constraint.model = cp_model.CpModel()
    constraint.days = 2
    constraint.debug_enabled = False
    constraint.staff = pd.DataFrame(
        {
            "当直": [True, True, True, True],
            "休職": [False, False, False, False],
            "Sex": ["F", "F", "F", "F"],
            "同期変数": [1, 2, 3, 4],
            "主任以上": [False, False, False, False],
        },
        index=["A", "B", "C", "D"],
    )
    constraint.hope_list = pd.DataFrame(
        7, index=["A", "B", "C", "D"], columns=[1, 2], dtype=object
    )
    constraint.hope_list.loc["A", 2] = next_day_hope
    constraint.hope_day_column_map = {1: 1, 2: 2}
    pairs = {}
    for day in (1, 2):
        for s1 in constraint.staff.index:
            for s2 in constraint.staff.index:
                if s1 < s2:
                    pairs[(s1, s2, day)] = constraint.model.NewBoolVar(
                        f"pair_{s1}_{s2}_{day}"
                    )
    terms = {}
    constraint.optimizer = SimpleNamespace(
        get_oncall_pair=lambda s1, s2, day: pairs.get(
            (min(s1, s2), max(s1, s2), day)
        ),
        register_objective_term=lambda name, expr: terms.__setitem__(
            name, expr
        ),
    )
    return constraint, pairs, terms


def test_ake_penalty_registered_for_previous_day_oncall():
    """翌日が明け許容の日は、前日の当直にペナルティ項が付くこと。"""
    constraint, _, terms = _oncall_constraint([14, 17])
    constraint.add_daily_oncall()
    assert "ake_allowance_A_2" in terms


def test_no_ake_penalty_for_normal_leave():
    """通常の休み希望では明け許容ペナルティは付かないこと。"""
    constraint, _, terms = _oncall_constraint([14])
    constraint.add_daily_oncall()
    assert not any(name.startswith("ake_allowance") for name in terms)


def test_ake_penalty_avoids_previous_day_oncall_when_possible():
    """ペナルティがあるため、他にペアが組める日は前日当直を避けること。"""
    constraint, pairs, terms = _oncall_constraint([14, 17])
    constraint.add_daily_oncall()
    constraint.model.Minimize(sum(terms.values()))
    solver = cp_model.CpSolver()
    assert solver.Solve(constraint.model) == cp_model.OPTIMAL
    # 1日目はAを含まないペア（C・D）が選ばれ、ペナルティは発生しない
    assert solver.Value(pairs[("A", "B", 1)]) == 0
    assert solver.Value(pairs[("A", "C", 1)]) == 0
    assert solver.Value(pairs[("A", "D", 1)]) == 0
    assert solver.Value(terms["ake_allowance_A_2"]) == 0


@pytest.mark.parametrize(
    ("hope", "expected"),
    [
        ("有可", "有"),
        ("指可", "指"),
        ("夏可", "夏"),
        ("○可", "○"),
    ],
)
def test_full_day_display_strips_ake_suffix(hope, expected):
    """休みとして確定した日の表示は「可」を外し、休みの種類だけにすること。

    前日に当直が入った日は、表示側の既存処理で明け（○）が優先される。
    """
    assert _full_day_display_hope(hope, "非出勤") == expected


@pytest.mark.parametrize(
    ("next_day_hope", "expected"),
    [
        ([14, 17], False),  # 指可は前日の当直をブロックしない
        ([16, 17], False),  # ○可も同様
        ([4, 17], False),   # 有可も同様
        ([14], True),       # 通常の指定休はブロックする
        ([4], True),        # 通常の有給もブロックする
        (7, False),         # 希望なしはブロックしない
    ],
)
def test_next_day_hope_blocks_oncall(next_day_hope, expected):
    """翌日希望による当直ブロック判定で、明け許容だけが外れること。"""
    constraint = OncallConstraints.__new__(OncallConstraints)
    constraint.days = 3
    constraint.debug_enabled = False
    constraint.hope_list = pd.DataFrame(
        7, index=["A"], columns=range(1, 4), dtype=object
    )
    constraint.hope_list.loc["A", 2] = next_day_hope
    constraint.hope_day_column_map = {day: day for day in range(1, 4)}
    assert constraint._next_day_hope_blocks_oncall("A", 1) is expected
