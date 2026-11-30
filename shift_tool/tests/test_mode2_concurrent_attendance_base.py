"""mode1で非出勤の日には兼務を配置しない基底制約のテスト（#96・#40・#100）。

前提（2026-11-30 決定）: 兼務業務の出勤有無は「希望の有無」と「mode1での
出勤・非出勤」を前提とし、mode1の出勤・非出勤を正とする。
"""

from types import SimpleNamespace

import pandas as pd
from ortools.sat.python import cp_model

from optimizer.mode2.concurrent_shift.concurrent_constraints import (
    ConcurrentConstraints,
)

SECTIONS = (1, 2, 8, 15)


def _constraint():
    """A は全日出勤、B は2日目が mode1 で非出勤、という最小構成。"""
    constraint = ConcurrentConstraints.__new__(ConcurrentConstraints)
    constraint.model = cp_model.CpModel()
    constraint.staff = pd.DataFrame(index=["A", "B"])
    constraint.days = 3
    constraint.optimizer = SimpleNamespace(
        get_attendance_status=lambda staff, day: not (staff == "B" and day == 2),
        concurrent_sections=SECTIONS,
    )
    constraint.concurrent_shifts = {
        (staff, day, section): constraint.model.NewBoolVar(
            f"{staff}_{day}_{section}"
        )
        for staff in constraint.staff.index
        for day in range(1, 4)
        for section in SECTIONS
    }
    return constraint


def test_concurrent_assignment_is_blocked_on_non_attendance_day():
    """非出勤日（B・2日目）には、どの兼務業務も配置できない。"""
    constraint = _constraint()
    constraint.add_concurrent_attendance_base()
    constraint.model.Add(constraint.concurrent_shifts[("B", 2, 1)] == 1)

    assert cp_model.CpSolver().Solve(constraint.model) == cp_model.INFEASIBLE


def test_concurrent_assignment_is_allowed_on_attendance_days():
    """出勤日であれば兼務を配置できる（B の出勤日・A の全日）。"""
    constraint = _constraint()
    constraint.add_concurrent_attendance_base()
    constraint.model.Add(constraint.concurrent_shifts[("B", 1, 1)] == 1)
    constraint.model.Add(constraint.concurrent_shifts[("A", 2, 8)] == 1)

    assert cp_model.CpSolver().Solve(constraint.model) == cp_model.OPTIMAL
