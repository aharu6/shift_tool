"""主任以上・当直月1回スタッフの当直希望が上限を超えた場合の
a/b/c 選択（#348・#349）のテスト。

対象スタッフの当直希望が同じ期間に2件以上あるとき、実行時に
扱いを選ばせる:
- a: 希望を全部通す（月上限を希望件数にする）
- b: 希望間違いとしてエラーで止める
- c: 希望のうち1回だけ叶える
主任以上と当直月1回=True で扱いを揃える（2026-12-14 決定）。
"""

from types import SimpleNamespace

import pandas as pd
import pytest
from ortools.sat.python import cp_model

from optimizer.mode1.night_shift.oncall_constraints import OncallConstraints


def _make_constraint(requests, *, senior_staff=(), monthly_once_staff=()):
    """検証用の OncallConstraints を最小構成で作る。"""
    staff_names = list(requests)
    staff = pd.DataFrame(
        {
            "当直": True,
            "休職": False,
            "Floor": [index + 1 for index in range(len(staff_names))],
            "主任以上": [name in senior_staff for name in staff_names],
            "当直月1回": [
                name in monthly_once_staff for name in staff_names
            ],
            "Sex": ["M"] * len(staff_names),
        },
        index=staff_names,
    )
    hope_list = pd.DataFrame(
        {
            day: [requests[name].get(day, 7) for name in staff_names]
            for day in range(1, 32)
        },
        index=staff_names,
    )
    constraint = OncallConstraints.__new__(OncallConstraints)
    constraint.days = 31
    constraint.year, constraint.month = 2026, 6
    constraint.staff = staff
    constraint.hope_list = hope_list
    constraint.hope_day_column_map = {day: day for day in range(1, 32)}
    constraint.debug_enabled = False
    constraint.get_eligible_sections = {}
    constraint.prev_month_oncall_staff_ids = set()
    constraint.monthly_oncall_counts = {}
    constraint._excess_oncall_choices = {}
    constraint.optimizer = SimpleNamespace(
        prev_month_oncall_staff_by_day={}
    )
    return constraint


def _answers(*values):
    """input_fn の代わりに使う、順番に答えを返す関数を作る。"""
    iterator = iter(values)
    return lambda prompt="": next(iterator)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"senior_staff": {"A"}},
        {"monthly_once_staff": {"A"}},
    ],
)
def test_resolve_prompts_for_senior_and_monthly_once(kwargs):
    """主任以上でも当直月1回でも、希望2件で選択を求める。"""
    constraint = _make_constraint(
        {"A": {3: 8, 15: 8}, "B": {}}, **kwargs
    )

    choices = constraint._resolve_excess_oncall_requests(
        input_fn=_answers("a")
    )

    assert choices == {"A": "a"}


def test_resolve_no_prompt_when_within_limit():
    """希望が1件なら選択を求めない。"""
    constraint = _make_constraint(
        {"A": {3: 8}, "B": {}}, senior_staff={"A"}
    )

    choices = constraint._resolve_excess_oncall_requests(
        input_fn=_answers()  # 呼ばれたら StopIteration で失敗する
    )

    assert choices == {}


def test_resolve_b_stops_with_error():
    """b を選ぶと希望間違いとしてエラーで止める。"""
    constraint = _make_constraint(
        {"A": {3: 8, 15: 8}, "B": {}}, monthly_once_staff={"A"}
    )

    with pytest.raises(ValueError, match="希望間違い"):
        constraint._resolve_excess_oncall_requests(
            input_fn=_answers("b")
        )


def test_resolve_reprompts_on_invalid_answer():
    """a/b/c 以外の入力では聞き直す。"""
    constraint = _make_constraint(
        {"A": {3: 8, 15: 8}, "B": {}}, senior_staff={"A"}
    )

    choices = constraint._resolve_excess_oncall_requests(
        input_fn=_answers("x", "", "C")
    )

    assert choices == {"A": "c"}


def test_validation_allows_two_requests_with_choice_a():
    """a を選べば事前検証で上限エラーにならない。"""
    constraint = _make_constraint(
        {"A": {3: 8, 15: 8}, "B": {}, "C": {}},
        senior_staff={"A"},
    )
    constraint._excess_oncall_choices = {"A": "a"}
    constraint._validate_monthly_oncall_feasibility = lambda: None

    requests = constraint._validate_oncall_requests()

    assert requests == {3: ["A"], 15: ["A"]}


def test_validation_allows_two_requests_with_choice_c():
    """c を選べば事前検証で上限エラーにならない。"""
    constraint = _make_constraint(
        {"A": {3: 8, 15: 8}, "B": {}, "C": {}},
        monthly_once_staff={"A"},
    )
    constraint._excess_oncall_choices = {"A": "c"}
    constraint._validate_monthly_oncall_feasibility = lambda: None

    requests = constraint._validate_oncall_requests()

    assert requests == {3: ["A"], 15: ["A"]}


def test_validation_rejects_two_requests_without_choice():
    """選択がなければ従来どおり上限エラー（当直月1回も含む）。"""
    constraint = _make_constraint(
        {"A": {3: 8, 15: 8}, "B": {}, "C": {}},
        monthly_once_staff={"A"},
    )

    with pytest.raises(ValueError, match="上限"):
        constraint._validate_oncall_requests()


def _make_pair_model(constraint):
    """全ペア・全日の当直ペア変数を持つモデルを用意する。"""
    constraint.model = cp_model.CpModel()
    names = list(constraint.staff.index)
    pairs = {}
    for index, first in enumerate(names):
        for second in names[index + 1:]:
            for day in range(1, 32):
                pairs[(first, second, day)] = (
                    constraint.model.NewBoolVar(
                        f"{first}_{second}_{day}"
                    )
                )
    constraint.optimizer.get_oncall_pair = (
        lambda first, second, day: pairs.get(
            (first, second, day), pairs.get((second, first, day))
        )
    )
    return pairs


def test_choice_a_raises_monthly_cap_to_request_count():
    """a では月上限が希望件数になり、2回入れる。"""
    constraint = _make_constraint(
        {"A": {3: 8, 15: 8}, "B": {}, "C": {}},
        senior_staff={"A"},
    )
    constraint._excess_oncall_choices = {"A": "a"}
    pairs = _make_pair_model(constraint)
    constraint.add_oncall_constraints()
    constraint._add_hard_oncall_request_constraints()

    solver = cp_model.CpSolver()
    assert solver.Solve(constraint.model) in (
        cp_model.OPTIMAL,
        cp_model.FEASIBLE,
    )
    a_days = [
        day
        for (first, second, day), var in pairs.items()
        if "A" in (first, second) and solver.Value(var)
    ]
    assert sorted(a_days) == [3, 15]


def test_choice_c_assigns_exactly_one_request_day():
    """c では希望日のうちちょうど1日だけ当直に入る。"""
    constraint = _make_constraint(
        {"A": {3: 8, 15: 8}, "B": {}, "C": {}},
        monthly_once_staff={"A"},
    )
    constraint._excess_oncall_choices = {"A": "c"}
    pairs = _make_pair_model(constraint)
    constraint.add_oncall_constraints()
    constraint._add_hard_oncall_request_constraints()

    solver = cp_model.CpSolver()
    assert solver.Solve(constraint.model) in (
        cp_model.OPTIMAL,
        cp_model.FEASIBLE,
    )
    a_days = [
        day
        for (first, second, day), var in pairs.items()
        if "A" in (first, second) and solver.Value(var)
    ]
    assert len(a_days) == 1
    assert a_days[0] in (3, 15)
