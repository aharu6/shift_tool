"""mode2 で研修・学会セクションを置き場に使わないことのテスト。

研修（28）・学会（29）は「全員に可能性がある」として全スタッフの
割り当て可能セクションに登録されている。そのため以前は、必要人数の
決まった配置先に入らなかった出勤者が研修・学会に割り当てられ、
週間予定表の「研修」「学会」行に研修・学会希望でない人が多数
表示されていた。mode2 の専属業務の割り当て先からは 28・29 を
除外し、出勤者は実在の配置先に割り当てる。
"""

from types import SimpleNamespace

import pandas as pd
from ortools.sat.python import cp_model

from optimizer.mode2.primary_shift.weekly_placement_optimizer import (
    WeeklyPlacementOptimizer,
)


def _constraint():
    """調剤（1）のみが実配置先で、28・29も候補に入る2名分の制約を作る。"""
    constraint = WeeklyPlacementOptimizer.__new__(WeeklyPlacementOptimizer)
    constraint.model = cp_model.CpModel()
    constraint.staff = pd.DataFrame(
        {"ポリファーマシーチーム": [False, False]},
        index=["A", "B"],
    )
    constraint.days, constraint.year, constraint.month = 1, 2026, 6
    constraint.holiday_dates = set()
    constraint.primary_sections = (0, 1, 17, 28, 29)
    # 実際の適格セクションには全員分 28（研修）・29（学会）が付く
    constraint.get_eligible_sections = {
        "A": [1, 28, 29],
        "B": [1, 28, 29],
    }
    constraint.mode1_attendance_list = pd.DataFrame(
        "", index=constraint.staff.index, columns=range(1, 2)
    )
    constraint.hope_list = pd.DataFrame(
        7, index=constraint.staff.index, columns=range(1, 2)
    )
    constraint.hope_day_column_map = {1: 1}
    constraint.debug_enabled = False
    constraint.optimizer = SimpleNamespace(
        porifa_tuesday=2,
        _normalize_attendance_mark=lambda value: value,
        get_attendance_status=lambda staff, day: True,
    )
    constraint.shifts = {
        (staff, day, section): constraint.model.NewBoolVar(
            f"{staff}_{day}_{section}"
        )
        for staff in constraint.staff.index
        for day in range(1, 2)
        for section in constraint.primary_sections
        if section not in (0, 17)
    }
    return constraint


def test_attending_staff_are_not_parked_in_training_or_conference():
    """出勤者は研修（28）・学会（29）ではなく実配置先に割り当てられる。"""
    constraint = _constraint()
    constraint.apply_exclusive_assignment()
    solver = cp_model.CpSolver()
    assert solver.Solve(constraint.model) == cp_model.OPTIMAL
    for staff in ("A", "B"):
        assert solver.Value(constraint.shifts[staff, 1, 28]) == 0
        assert solver.Value(constraint.shifts[staff, 1, 29]) == 0
        # ちょうど1つの専属業務（調剤）に割り当てられる
        assert solver.Value(constraint.shifts[staff, 1, 1]) == 1


def test_training_hope_holder_is_assigned_to_training_section():
    """研修希望の日は、mode2 の出勤判定が休みでも研修（28）に割り当てる。

    研修・学会の日は mode2 では休み扱い（出勤判定 False）だが、
    希望者は週間予定表の研修行に表示されなければならない。
    """
    constraint = _constraint()
    constraint.hope_list.loc["B", 1] = 6  # B は研修希望
    # 研修の日は mode2 の出勤判定では休み扱いになる
    constraint.optimizer.get_attendance_status = (
        lambda staff, day: staff == "A"
    )
    constraint.apply_exclusive_assignment()
    solver = cp_model.CpSolver()
    assert solver.Solve(constraint.model) == cp_model.OPTIMAL
    # B は研修に割り当てられ、実配置先には入らない
    assert solver.Value(constraint.shifts["B", 1, 28]) == 1
    assert solver.Value(constraint.shifts["B", 1, 1]) == 0
    assert solver.Value(constraint.shifts["B", 1, 29]) == 0
    # A は通常どおり実配置先に割り当てられる
    assert solver.Value(constraint.shifts["A", 1, 1]) == 1


def test_conference_hope_holder_is_assigned_to_conference_section():
    """学会希望の日は学会（29）に割り当てる。"""
    constraint = _constraint()
    constraint.hope_list.loc["B", 1] = 11  # B は学会希望
    constraint.optimizer.get_attendance_status = (
        lambda staff, day: staff == "A"
    )
    constraint.apply_exclusive_assignment()
    solver = cp_model.CpSolver()
    assert solver.Solve(constraint.model) == cp_model.OPTIMAL
    assert solver.Value(constraint.shifts["B", 1, 29]) == 1
    assert solver.Value(constraint.shifts["B", 1, 1]) == 0
    assert solver.Value(constraint.shifts["B", 1, 28]) == 0
    assert solver.Value(constraint.shifts["A", 1, 1]) == 1
