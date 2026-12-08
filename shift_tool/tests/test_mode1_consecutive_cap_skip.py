"""指定休の上限到達時に連勤制約をスキップするテスト（#314）。

2026年10月の実データで起きた組み合わせの再現:
- 希望の指だけで指定休の上限に達している
- 希望の無い日が7日以上続き、全部出勤すると連勤上限6日を超える
- 連勤を切るために休むと、その休みが指定休として数えられ上限を超える

この場合、その窓口の連勤制約をスキップして解けることと、
上限に余裕がある場合や、上限に数えられない休みで連勤を切れる
場合は従来どおり連勤制約が効くことを確認する。
"""

from types import SimpleNamespace

import pandas as pd
from ortools.sat.python import cp_model

from optimizer.method.baseshiftoptimizer import BaseShiftOptimizer
from optimizer.mode1.primary_shift.work_constraints import WorkConstraints

# 希望コード: 14=指、11=学会、7=なし
DAYS = 9


def _solve(cap, hopes, *, can_oncall=False):
    """9日間の小さいモデルを作り、全日出勤（指の日は休み）で解けるか返す。

    hopes: 日→希望コードの辞書（無い日は「なし」）
    cap: 指定休の上限（日数）
    """
    staff = "A"
    constraint = WorkConstraints.__new__(WorkConstraints)
    constraint.model = cp_model.CpModel()
    constraint.year, constraint.month, constraint.days = 2026, 10, DAYS
    constraint.staff = pd.DataFrame(
        {"休職": [False], "当直": [can_oncall]}, index=[staff]
    )
    constraint.eligible_sections = {staff: [1]}
    constraint.prev_month_oncall_staff_ids = set()
    constraint.offrequest_day = cap
    constraint._offrequest_excluded_days = set()
    codes = [hopes.get(day, 7) for day in range(1, DAYS + 1)]
    constraint.hope_list = pd.DataFrame(
        [codes], index=[staff], columns=range(1, DAYS + 1)
    )
    constraint.hope_day_column_map = {day: day for day in range(1, DAYS + 1)}
    constraint.debug_enabled = False
    constraint._work_day_vars = {}
    constraint._day_off_vars = {}
    constraint._had_oncall_yesterday_vars = {}
    # 指の2日間は休みが確定しているものとして扱う
    constraint._fixed_off_days = {
        (staff, day) for day, code in hopes.items() if code == 14
    }
    work = {
        day: constraint.model.NewBoolVar(f"work_{day}")
        for day in range(1, DAYS + 1)
    }
    constraint.optimizer = SimpleNamespace(
        prev_month_shift=pd.DataFrame(
            {"Name": [staff], **{str(-d): ["指"] for d in range(1, 8)}}
        ),
        prev_month_oncall_staff_ids=set(),
        _normalize_attendance_mark=BaseShiftOptimizer._normalize_attendance_mark,
    )
    constraint._get_work_day_var = lambda staff_name, day: work[day]
    constraint._get_had_oncall_yesterday_var = lambda staff_name, day: (
        constraint.model.NewConstant(0)
    )
    for day in range(1, DAYS + 1):
        constraint.model.Add(work[day] == (0 if hopes.get(day) == 14 else 1))
    constraint.add_consecutive_work_constraints()
    return cp_model.CpSolver().Solve(constraint.model)


def test_cap_full_skips_consecutive_constraint(capsys):
    """上限到達＋切れない連勤なら、スキップして解けること。"""
    status = _solve(2, {1: 14, 2: 14})
    assert status == cp_model.OPTIMAL
    assert "指定休の上限に余裕がなく" in capsys.readouterr().out


def test_cap_not_full_keeps_consecutive_constraint():
    """上限に余裕があれば、従来どおり7連勤は解なしになること。"""
    status = _solve(3, {1: 14, 2: 14})
    assert status == cp_model.INFEASIBLE


def test_non_counted_hope_keeps_consecutive_constraint():
    """学会の日があれば上限に数えず連勤を切れるので、スキップしないこと。"""
    status = _solve(2, {1: 14, 2: 14, 5: 11})
    assert status == cp_model.INFEASIBLE


def test_oncall_staff_keeps_consecutive_constraint():
    """当直ができるスタッフは当直明けで切れるため、スキップ対象外。"""
    status = _solve(2, {1: 14, 2: 14}, can_oncall=True)
    assert status == cp_model.INFEASIBLE
