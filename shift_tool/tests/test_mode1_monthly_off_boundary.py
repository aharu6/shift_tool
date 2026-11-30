from types import SimpleNamespace

import pandas as pd
import pytest
from ortools.sat.python import cp_model

from optimizer.mode1.constraint_diagnostics import TrackedCpModel
from optimizer.mode1.primary_shift.work_constraints import WorkConstraints
from optimizer.method.half_day import parse_half_day


def _make_constraint(*, hopes=None, fixed_days=(), off_limit=1):
    constraint = WorkConstraints.__new__(WorkConstraints)
    constraint.year = 2026
    constraint.month = 12
    constraint.days = 34
    constraint.staff = pd.DataFrame({"休職": [False]}, index=["A"])
    constraint.hope_list = pd.DataFrame(
        [{day: (hopes or {}).get(day, 7) for day in range(1, 35)}],
        index=["A"],
    )
    constraint.hope_day_column_map = {day: day for day in range(1, 35)}
    constraint.debug_enabled = False
    constraint._fixed_off_days = {("A", day) for day in fixed_days}
    constraint._offrequest_excluded_days = set()
    constraint.prev_month_oncall_staff_ids = set()
    constraint.get_eligible_sections = {"A": [1]}
    constraint.offrequest_day = off_limit
    constraint.model = TrackedCpModel()
    off_vars = {
        day: constraint.model.NewBoolVar(f"off_{day}")
        for day in range(1, 35)
    }
    constraint._get_dayoff_var = lambda staff, day: off_vars[day]
    constraint._get_had_oncall_yesterday_var = (
        lambda staff, day: constraint.model.NewConstant(0)
    )
    constraint.optimizer = SimpleNamespace()
    return constraint, off_vars


def test_january_fixed_days_are_not_diagnosed_against_december_limit():
    constraint, _ = _make_constraint(fixed_days=(1, 32, 33, 34))
    assert constraint.log_offrequest_conflicts() == {}
    assert constraint._fixed_counted_off_days("A") == [1]


def test_january_leave_does_not_exempt_december_off_limit():
    constraint, off = _make_constraint(hopes={32: 3})
    constraint.apply_offrequest_constraints()
    constraint.model.Add(off[1] == 1)
    constraint.model.Add(off[2] == 1)

    assert cp_model.CpSolver().Solve(constraint.model) == cp_model.INFEASIBLE


def test_january_off_days_do_not_consume_december_off_limit():
    constraint, off = _make_constraint()
    constraint.apply_offrequest_constraints()
    for day, var in off.items():
        constraint.model.Add(var == int(day in {1, 32, 33, 34}))

    assert cp_model.CpSolver().Solve(constraint.model) == cp_model.OPTIMAL


def test_december_full_month_leave_keeps_exemption():
    """月全体が育休のスタッフは指定休の上限の対象外（#155）。"""
    constraint, off = _make_constraint(
        hopes={day: 3 for day in range(1, 32)}
    )
    constraint.apply_offrequest_constraints()
    constraint.model.Add(off[1] == 1)
    constraint.model.Add(off[2] == 1)

    assert cp_model.CpSolver().Solve(constraint.model) == cp_model.OPTIMAL


def test_december_single_leave_day_counts_remaining_days():
    """育休が1日だけなら、残りの日は通常どおり集計される（#155）。"""
    constraint, off = _make_constraint(hopes={1: 3})
    constraint.apply_offrequest_constraints()
    constraint.model.Add(off[2] == 1)
    constraint.model.Add(off[3] == 1)

    assert cp_model.CpSolver().Solve(constraint.model) == cp_model.INFEASIBLE


def test_december_return_from_leave_applies_cap_after_return():
    """月途中で育休から復帰したスタッフは、復帰後の日に上限がかかる（#155）。"""
    constraint, off = _make_constraint(
        hopes={day: 3 for day in range(1, 21)}
    )
    constraint.apply_offrequest_constraints()
    constraint.model.Add(off[25] == 1)
    constraint.model.Add(off[26] == 1)

    assert cp_model.CpSolver().Solve(constraint.model) == cp_model.INFEASIBLE


def test_december_offs_during_leave_do_not_consume_limit():
    """育休期間中の非出勤は上限を消費しない（#155）。"""
    constraint, off = _make_constraint(
        hopes={day: 3 for day in range(1, 21)}
    )
    constraint.apply_offrequest_constraints()
    constraint.model.Add(off[10] == 1)
    constraint.model.Add(off[25] == 1)

    assert cp_model.CpSolver().Solve(constraint.model) == cp_model.OPTIMAL


def test_return_from_leave_diagnostic_counts_only_non_leave_days():
    """診断も育休の日を除いて集計する（#155）。"""
    hopes = {day: 3 for day in range(1, 21)}
    constraint, _ = _make_constraint(hopes=hopes, fixed_days=(25, 26))
    with pytest.raises(ValueError, match="指定休超過"):
        constraint.log_offrequest_conflicts()

    constraint, _ = _make_constraint(hopes=hopes, fixed_days=(10,))
    assert constraint.log_offrequest_conflicts() == {}


def test_december_mid_month_leave_applies_cap_before_leave():
    """月途中から育休のスタッフは、休業までの期間に通常の上限がかかる（#155）。"""
    constraint, off = _make_constraint(hopes={31: 3})
    constraint.apply_offrequest_constraints()
    constraint.model.Add(off[1] == 1)
    constraint.model.Add(off[2] == 1)

    assert cp_model.CpSolver().Solve(constraint.model) == cp_model.INFEASIBLE


def test_december_mid_month_leave_within_limit_is_feasible():
    """月途中から育休でも、休業までの非出勤が上限内なら解ける（#155）。"""
    constraint, off = _make_constraint(hopes={21: 3})
    constraint.apply_offrequest_constraints()
    constraint.model.Add(off[1] == 1)

    assert cp_model.CpSolver().Solve(constraint.model) == cp_model.OPTIMAL


def test_mid_month_leave_diagnostic_counts_only_workable_period():
    """診断も休業までの期間だけを数える（#155）。"""
    constraint, _ = _make_constraint(hopes={3: 3}, fixed_days=(1, 2))
    with pytest.raises(ValueError, match="指定休超過"):
        constraint.log_offrequest_conflicts()

    constraint, _ = _make_constraint(hopes={3: 3}, fixed_days=(5,))
    assert constraint.log_offrequest_conflicts() == {}


def test_december_fixed_days_still_trigger_diagnostic():
    constraint, _ = _make_constraint(fixed_days=(1, 2, 32))
    with pytest.raises(ValueError, match="指定休超過"):
        constraint.log_offrequest_conflicts()


def test_january_schedule_counts_first_three_days_toward_january_limit():
    constraint, off = _make_constraint()
    constraint.year, constraint.month, constraint.days = 2027, 1, 31
    constraint.apply_offrequest_constraints()
    constraint.model.Add(off[1] == 1)
    constraint.model.Add(off[3] == 1)

    assert cp_model.CpSolver().Solve(constraint.model) == cp_model.INFEASIBLE


@pytest.mark.parametrize(("year", "month", "days", "expected"), [
    (2026, 2, 28, 28),
    (2028, 2, 29, 29),
    (2026, 11, 30, 30),
    (2026, 12, 34, 31),
])
def test_current_month_days_respects_calendar_and_schedule_length(year, month, days, expected):
    constraint, _ = _make_constraint()
    constraint.year, constraint.month, constraint.days = year, month, days

    assert list(constraint._current_month_days()) == list(range(1, expected + 1))


@pytest.mark.parametrize(("marks", "whole_days", "limit", "expected"), [
    ({1: "AM指", 2: "PM指"}, (), 1, cp_model.OPTIMAL),
    ({1: "AM指", 2: "PM指"}, (3,), 1, cp_model.INFEASIBLE),
    ({1: "AM指PM有"}, (), 0.5, cp_model.OPTIMAL),
    ({1: "AM指PM有"}, (), 0, None),
    ({1: "AM指PM指"}, (), 0.5, None),
    ({1: "AM有", 2: "PM夏"}, (), 0, cp_model.OPTIMAL),
    ({32: "AM指"}, (), 0, cp_model.OPTIMAL),
])
def test_half_day_designated_leave_counts_in_half_units(marks, whole_days, limit, expected):
    constraint, off = _make_constraint(off_limit=limit)
    constraint.optimizer.get_half_day_hope = (
        lambda staff, day: parse_half_day(marks.get(day, ""))
    )
    if expected is None:
        with pytest.raises(ValueError, match="指定休超過"):
            constraint.apply_offrequest_constraints()
        return
    constraint.apply_offrequest_constraints()
    for day, var in off.items():
        constraint.model.Add(var == int(day in whole_days))
    assert cp_model.CpSolver().Solve(constraint.model) == expected


@pytest.mark.parametrize(("base", "limit", "expected_work"), [
    (1, 1, 1),
    (2, 1, 0),
    (2, 0, 1),
])
def test_optional_half_day_uses_period_need_and_monthly_cap(base, limit, expected_work):
    constraint, off = _make_constraint(off_limit=limit)
    extra = constraint.model.NewBoolVar("extra")
    constraint.optimizer.get_half_day_hope = (
        lambda staff, day: parse_half_day("AM出") if day == 1 else None
    )
    constraint.optimizer.optional_half_work = {("A", 1): ("PM", extra)}
    constraint.optimizer.get_oncall_pair = lambda staff, other, day: None
    constraint.period_candidates = {
        1: ({"AM": [], "PM": [base, extra]}, {"A"}, 2)
    }
    constraint.apply_offrequest_constraints()
    constraint.apply_optional_half_day_constraints()
    for var in off.values():
        constraint.model.Add(var == 0)
    solver = cp_model.CpSolver()
    assert solver.Solve(constraint.model) == cp_model.OPTIMAL
    assert solver.Value(extra) == expected_work


@pytest.mark.parametrize("value", ["-1", "1.25", "nan", "inf", "abc"])
def test_monthly_off_input_rejects_invalid_values(value):
    from optimizer.mode1.mode1 import Mode1Optimizer

    with pytest.raises(ValueError, match="0.5日単位"):
        Mode1Optimizer._parse_offrequest_day(value)


def test_monthly_off_input_accepts_half_days():
    from optimizer.mode1.mode1 import Mode1Optimizer

    assert Mode1Optimizer._parse_offrequest_day("9.5") == 9.5
