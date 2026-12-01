"""#223 希望の指で構成された4日以上の連続休暇を許容するテスト。

- 対象の制約は add_consecutive_day_off_constraints（4日窓の休みが最大3日）
- 窓内に希望の指（コード14）があれば、その窓は制約の対象外とする
  （有休・夏休など他の希望休と同じ扱い。2026-12-01決定）
- 希望のない4日連続の休みは従来どおり不可
ハーネスは test_year_end_consecutive_off_exemption.py と同じ形を使う。
"""
from types import SimpleNamespace

import pandas as pd
from ortools.sat.python import cp_model

from optimizer.mode1.primary_shift.work_constraints import WorkConstraints
from optimizer.method.baseshiftoptimizer import BaseShiftOptimizer


def _make_constraint(year, month, days, off_days, prev_values, hopes=None):
    """指定した日を休みに固定したスタッフ1名分の連続休暇制約モデルを作る。

    hopes は {日: 希望コード} で、当月の希望だけを指定する
    （前月の日の希望は「なし」として扱う）。
    """
    model = cp_model.CpModel()
    staff = "Name1"
    sections = [0, 4, 17, 28, 29]
    shifts = {
        (staff, day): model.NewBoolVar(f"shift_{staff}_{day}")
        for day in range(1, days + 1)
    }
    constraint = WorkConstraints.__new__(WorkConstraints)
    constraint.model = model
    constraint.staff = pd.DataFrame(index=[staff])
    constraint.days = days
    constraint.primary_sections = sections
    constraint.eligible_sections = {staff: [4]}
    constraint.shifts = shifts
    constraint.year, constraint.month = year, month
    constraint.holiday_dates = set()
    constraint.hope_list = pd.DataFrame(7, index=[staff], columns=range(1, days + 1))
    constraint.hope_day_column_map = {day: day for day in range(1, days + 1)}
    constraint.debug_enabled = False
    constraint._work_day_vars = {}
    constraint._day_off_vars = {}
    constraint._had_oncall_yesterday_vars = {}
    constraint.prev_month_oncall_staff_ids = set()
    constraint.optimizer = SimpleNamespace(
        prev_month_shift=pd.DataFrame({"Name": [staff], **prev_values}),
        prev_month_hope=None,
        prev_month_oncall_staff_ids=set(),
        get_primary_work_var=lambda staff_name, day: shifts.get((staff_name, day)),
        get_oncall_pair=lambda staff_name, other, day: None,
        _normalize_attendance_mark=BaseShiftOptimizer._normalize_attendance_mark,
    )
    constraint._get_weekday = lambda day: 6
    constraint._is_holiday = lambda day: False
    hopes = hopes or {}
    constraint._get_hope_value = (
        lambda staff, day, default=7: hopes.get(day, 7)
    )
    constraint._hope_matches = lambda value, values: value in values
    for day in off_days:
        model.Add(shifts[(staff, day)] == 0)
    return constraint


def _solve(constraint):
    constraint.add_consecutive_day_off_constraints()
    return cp_model.CpSolver().Solve(constraint.model)


def test_hope_shi_run_within_month_is_allowed():
    """当月内で希望の指を含む4日連続の休みは許可される。"""
    constraint = _make_constraint(
        2027, 2, 4, [1, 2, 3, 4],
        {"-1": ["1"], "-2": ["1"], "-3": ["1"], "-4": ["1"]},
        hopes={2: 14},
    )
    assert _solve(constraint) in (cp_model.OPTIMAL, cp_model.FEASIBLE)


def test_plain_four_day_run_is_still_forbidden():
    """希望のない4日連続の休みは従来どおり不可。"""
    constraint = _make_constraint(
        2027, 2, 4, [1, 2, 3, 4],
        {"-1": ["1"], "-2": ["1"], "-3": ["1"], "-4": ["1"]},
    )
    assert _solve(constraint) == cp_model.INFEASIBLE


def test_hope_shi_run_spanning_month_start_is_allowed():
    """前月末の休みと合わせて4日になる窓も、希望の指があれば許可される。"""
    constraint = _make_constraint(
        2027, 2, 3, [1, 2],
        {"-1": ["0"], "-2": ["0"], "-3": ["1"], "-4": ["1"]},
        hopes={1: 14},
    )
    assert _solve(constraint) in (cp_model.OPTIMAL, cp_model.FEASIBLE)
