"""#123 年末年始は連続休暇4日以上の制約を撤廃するテスト。

- 対象の制約は add_consecutive_day_off_constraints（4日窓の休みが最大3日）
- 年末年始の定義は既存の _is_year_end_holiday_date に合わせる（12/30・12/31・1/1・1/2・1/3）
- 窓の一部でも年末年始にかかれば制約の対象外とする。前月から続く窓
  （1月作成時の12/30〜1/2など）や、年末年始を一部だけ含む窓
  （12/28〜12/31など）も対象外
- 年末年始にかからない窓は従来どおり制約される
"""
from types import SimpleNamespace

import pandas as pd
from ortools.sat.python import cp_model

from optimizer.mode1.primary_shift.work_constraints import WorkConstraints
from optimizer.method.baseshiftoptimizer import BaseShiftOptimizer


def _make_constraint(year, month, days, off_days, prev_values):
    """指定した日を休みに固定したスタッフ1名分の連続休暇制約モデルを作る。"""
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
    constraint._get_hope_value = lambda staff, day, default=7: 7
    constraint._hope_matches = lambda value, values: value in values
    for day in off_days:
        model.Add(shifts[(staff, day)] == 0)
    return constraint


def _solve(constraint):
    constraint.add_consecutive_day_off_constraints()
    return cp_model.CpSolver().Solve(constraint.model)


def test_january_window_spanning_year_end_is_exempt():
    """1月作成時、前月末（12/30・12/31）から続く4日連続休暇は許可される。"""
    constraint = _make_constraint(
        2027, 1, 3, [1, 2],
        {"-1": ["0"], "-2": ["0"], "-3": ["1"], "-4": ["1"]},
    )
    assert _solve(constraint) in (cp_model.OPTIMAL, cp_model.FEASIBLE)


def test_february_window_spanning_month_start_is_not_exempt():
    """年末年始でない月またぎの4日連続休暇は従来どおり不可。"""
    constraint = _make_constraint(
        2027, 2, 3, [1, 2],
        {"-1": ["0"], "-2": ["0"], "-3": ["1"], "-4": ["1"]},
    )
    assert _solve(constraint) == cp_model.INFEASIBLE


def test_december_partial_year_end_window_is_exempt():
    """12/28〜12/31のように年末年始を一部だけ含む窓も対象外。"""
    constraint = _make_constraint(
        2026, 12, 31, [28, 29, 30, 31],
        {"-1": ["1"], "-2": ["1"], "-3": ["1"], "-4": ["1"]},
    )
    assert _solve(constraint) in (cp_model.OPTIMAL, cp_model.FEASIBLE)


def test_december_mid_month_window_is_not_exempt():
    """年末年始にかからない12月中旬の4日連続休暇は従来どおり不可。"""
    constraint = _make_constraint(
        2026, 12, 31, [14, 15, 16, 17],
        {"-1": ["1"], "-2": ["1"], "-3": ["1"], "-4": ["1"]},
    )
    assert _solve(constraint) == cp_model.INFEASIBLE
