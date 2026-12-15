"""mode1 日曜・祝日の主任1名まで（#351）のテスト。

日曜・祝日（年末年始含む）は、主任以上=True のスタッフのうち
その日に出勤希望（出・AM出・PM出）も当直希望（◎）も出して
いない人は、合わせて1名までしか出勤・当直に入れない。
希望を出した主任と外来の主任はカウントから除く。
"""
import datetime
import sys
from pathlib import Path

import pandas as pd
from ortools.sat.python import cp_model

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from optimizer.mode1.primary_shift.work_constraints import WorkConstraints


class _StubOptimizer:
    """出勤変数と当直ペア変数だけを持つテスト用スタブ。"""

    def __init__(self, work_vars, oncall_pairs=None):
        self._work_vars = work_vars
        self._oncall_pairs = oncall_pairs or {}

    def get_primary_work_var(self, staff, day):
        return self._work_vars.get((staff, day))

    def get_oncall_pair(self, staff, other, day):
        pair = self._oncall_pairs.get((staff, other, day))
        if pair is None:
            pair = self._oncall_pairs.get((other, staff, day))
        return pair


def _build_constraint(
    managers,
    hopes=None,
    outpatient=(),
    oncall_pair_days=(),
    holiday_dates=(),
):
    """WorkConstraints を __new__ で組み立て、主任上限だけを適用する。

    managers: {名前: 主任以上かどうか}
    hopes: {名前: {日: 希望値}}（希望値はHOPE_MAPPING後の数値）
    対象は 2026 年 12 月（日曜は 6・13・20・27 日）。
    """
    model = cp_model.CpModel()
    days = 31
    work_vars = {
        (staff, day): model.NewBoolVar(f"work_{staff}_{day}")
        for staff in managers
        for day in range(1, days + 1)
    }
    constraint = WorkConstraints.__new__(WorkConstraints)
    constraint.model = model
    constraint.staff = pd.DataFrame(
        {
            "Floor": [8] * len(managers),
            "主任以上": list(managers.values()),
        },
        index=list(managers.keys()),
    )
    constraint.days = days
    constraint.year = 2026
    constraint.month = 12
    constraint.holiday_dates = set(holiday_dates)
    constraint.debug_enabled = False
    constraint.eligible_sections = {
        staff: ([16] if staff in outpatient else [8]) for staff in managers
    }
    hope_frame = pd.DataFrame(
        index=list(managers.keys()), columns=range(1, days + 1)
    )
    for staff, by_day in (hopes or {}).items():
        for day, value in by_day.items():
            hope_frame.loc[staff, day] = value
    constraint.hope_list = hope_frame
    constraint.hope_day_column_map = constraint._build_hope_day_column_map()
    oncall_pairs = {
        (staff, other, day): model.NewBoolVar(
            f"oncall_{staff}_{other}_{day}"
        )
        for staff, other, day in oncall_pair_days
    }
    constraint.optimizer = _StubOptimizer(work_vars, oncall_pairs)
    constraint._work_day_vars = {}
    constraint._oncall_day_vars = {}
    constraint.add_sunday_holiday_manager_limit()
    return model, work_vars, oncall_pairs


def _solve(model):
    solver = cp_model.CpSolver()
    return solver, solver.Solve(model)


def test_two_managers_cannot_both_work_on_sunday():
    """希望のない主任2名は日曜に両方出勤できない。"""
    model, work_vars, _ = _build_constraint({"A": True, "B": True, "C": False})
    model.Add(work_vars[("A", 6)] == 1)  # 12月6日（日）
    model.Add(work_vars[("B", 6)] == 1)
    _, status = _solve(model)
    assert status == cp_model.INFEASIBLE


def test_one_manager_can_work_on_sunday():
    """希望のない主任1名だけなら日曜出勤できる。"""
    model, work_vars, _ = _build_constraint({"A": True, "B": True})
    model.Add(work_vars[("A", 6)] == 1)
    model.Add(work_vars[("B", 6)] == 0)
    _, status = _solve(model)
    assert status == cp_model.OPTIMAL


def test_manager_with_work_request_is_not_counted():
    """出勤希望を出した主任はカウントから除く。"""
    model, work_vars, _ = _build_constraint(
        {"A": True, "B": True}, hopes={"A": {6: 1}}  # Aは「出」希望
    )
    model.Add(work_vars[("A", 6)] == 1)
    model.Add(work_vars[("B", 6)] == 1)
    _, status = _solve(model)
    assert status == cp_model.OPTIMAL


def test_manager_with_oncall_request_is_not_counted():
    """当直希望を出した主任はカウントから除く。"""
    model, work_vars, _ = _build_constraint(
        {"A": True, "B": True}, hopes={"A": {6: 8}}  # Aは「◎」希望
    )
    model.Add(work_vars[("A", 6)] == 1)
    model.Add(work_vars[("B", 6)] == 1)
    _, status = _solve(model)
    assert status == cp_model.OPTIMAL


def test_oncall_assignment_counts_toward_limit():
    """希望なしで当直に入った主任も数に入れる。"""
    model, work_vars, oncall_pairs = _build_constraint(
        {"A": True, "B": True, "C": False},
        oncall_pair_days={("A", "C", 6)},
    )
    # Aは出勤なし・当直のみ、Bは出勤 → 主任2名で解なし
    model.Add(work_vars[("A", 6)] == 0)
    model.Add(work_vars[("B", 6)] == 1)
    model.Add(oncall_pairs[("A", "C", 6)] == 1)
    _, status = _solve(model)
    assert status == cp_model.INFEASIBLE


def test_outpatient_manager_is_not_counted():
    """外来の主任は対象外。"""
    model, work_vars, _ = _build_constraint(
        {"A": True, "B": True}, outpatient={"A"}
    )
    model.Add(work_vars[("A", 6)] == 1)
    model.Add(work_vars[("B", 6)] == 1)
    _, status = _solve(model)
    assert status == cp_model.OPTIMAL


def test_weekday_is_not_limited():
    """平日は制限しない。"""
    model, work_vars, _ = _build_constraint({"A": True, "B": True})
    model.Add(work_vars[("A", 7)] == 1)  # 12月7日（月）
    model.Add(work_vars[("B", 7)] == 1)
    _, status = _solve(model)
    assert status == cp_model.OPTIMAL


def test_holiday_is_limited():
    """祝日も制限する。"""
    model, work_vars, _ = _build_constraint(
        {"A": True, "B": True},
        holiday_dates={datetime.date(2026, 12, 23)},
    )
    model.Add(work_vars[("A", 23)] == 1)
    model.Add(work_vars[("B", 23)] == 1)
    _, status = _solve(model)
    assert status == cp_model.INFEASIBLE
