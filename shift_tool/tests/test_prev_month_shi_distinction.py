"""#157 前月シフト表の「指」を前月希望データで希望休か割当か区別するテスト。

- 前月の完成したシフト表では、希望で取った指定休も割り当ての指定休も
  どちらも「指」と書かれるため、連続休暇制約の前月参照では区別できない
- 前月希望データ（任意入力）がある場合、その日に休み希望（指定休・有給・
  夏休等）を出していなければ「指」は割り当ての指定休として連続休暇に数える
- 前月希望データがない場合は従来どおり「指」を希望休として数えない
"""
from types import SimpleNamespace

import pandas as pd
import pytest
from ortools.sat.python import cp_model

import main
from get_previous_data import GetPreviousData
from optimizer.mode1.primary_shift.work_constraints import WorkConstraints
from optimizer.method.baseshiftoptimizer import BaseShiftOptimizer


def _make_constraint(prev_hope):
    """前月末に「指」と「0」があるスタッフの月初連続休暇を判定するモデルを作る。"""
    model = cp_model.CpModel()
    staff = "Name1"
    sections = [0, 4, 17, 28, 29]
    shifts = {
        (staff, day): model.NewBoolVar(f"shift_{staff}_{day}")
        for day in range(1, 4)
    }
    constraint = WorkConstraints.__new__(WorkConstraints)
    constraint.model = model
    constraint.staff = pd.DataFrame(index=[staff])
    constraint.days = 3
    constraint.primary_sections = sections
    constraint.eligible_sections = {staff: [4]}
    constraint.shifts = shifts
    #1月だと年末年始の制約撤廃（#123）で窓が対象外になり「指」の区別が効かないため2月にする
    constraint.year, constraint.month = 2026, 2
    constraint.holiday_dates = set()
    constraint.hope_list = pd.DataFrame(7, index=[staff], columns=range(1, 4))
    constraint.hope_day_column_map = {day: day for day in range(1, 4)}
    constraint.debug_enabled = False
    constraint._work_day_vars = {}
    constraint._day_off_vars = {}
    constraint._had_oncall_yesterday_vars = {}
    constraint.prev_month_oncall_staff_ids = set()
    constraint.optimizer = SimpleNamespace(
        prev_month_shift=pd.DataFrame(
            {
                "Name": [staff],
                "-1": ["指"],
                "-2": ["0"],
                "-3": ["1"],
                "-4": ["1"],
            }
        ),
        prev_month_hope=prev_hope,
        prev_month_oncall_staff_ids=set(),
        get_primary_work_var=lambda staff_name, day: shifts.get((staff_name, day)),
        _normalize_attendance_mark=BaseShiftOptimizer._normalize_attendance_mark,
    )
    constraint._get_weekday = lambda day: 6
    constraint._is_holiday = lambda day: False
    constraint._get_hope_value = lambda staff, day, default=7: 7
    constraint._hope_matches = lambda value, values: value in values
    #月初2日間を休みに固定する。前月末の休みと合わせて4日連続になるかで判定が変わる
    constraint.model.Add(shifts[(staff, 1)] == 0)
    constraint.model.Add(shifts[(staff, 2)] == 0)
    return constraint


def test_assigned_shi_counts_toward_consecutive_off():
    """前月希望に休み希望がない「指」は割り当てとして数え、4日連続休暇は不可。"""
    staff = "Name1"
    prev_hope = pd.DataFrame(
        {"Name": [staff], "-1": [7], "-2": [7], "-3": [7], "-4": [7]}
    )
    constraint = _make_constraint(prev_hope)
    constraint.add_consecutive_day_off_constraints()
    assert cp_model.CpSolver().Solve(constraint.model) == cp_model.INFEASIBLE


def test_requested_shi_is_exempt_from_consecutive_off():
    """前月希望で指定休（14）を出していた「指」は希望休として数えない。"""
    staff = "Name1"
    prev_hope = pd.DataFrame(
        {"Name": [staff], "-1": [14], "-2": [7], "-3": [7], "-4": [7]}
    )
    constraint = _make_constraint(prev_hope)
    constraint.add_consecutive_day_off_constraints()
    assert cp_model.CpSolver().Solve(constraint.model) in (
        cp_model.OPTIMAL,
        cp_model.FEASIBLE,
    )


def test_without_prev_hope_shi_falls_back_to_exempt():
    """前月希望データがない場合は従来どおり「指」を希望休として数えない。"""
    constraint = _make_constraint(None)
    constraint.add_consecutive_day_off_constraints()
    assert cp_model.CpSolver().Solve(constraint.model) in (
        cp_model.OPTIMAL,
        cp_model.FEASIBLE,
    )


def test_load_previous_month_hope_cancelled_returns_none(monkeypatch):
    """前月希望ファイルを選択しなければNoneを返し、従来判定にフォールバックする。"""
    monkeypatch.setattr(
        main.tkinter.filedialog, "askopenfilename", lambda **_: ""
    )
    assert GetPreviousData._load_previous_month_hope() is None


def test_load_previous_month_hope_reads_relative_day_columns(tmp_path, monkeypatch):
    """前月希望ファイルは末日を-1とする相対日列で読み込まれる。"""
    hope_path = tmp_path / "previous_hope.xlsx"
    pd.DataFrame(
        {
            "blank": [None, None],
            "○月": ["曜日行（読み飛ばされる）", "Name1"],
            30.0: [None, "なし"],
            31.0: [None, "指"],
        }
    ).to_excel(hope_path, index=False)
    monkeypatch.setattr(
        main.tkinter.filedialog, "askopenfilename", lambda **_: str(hope_path)
    )

    loaded = GetPreviousData._load_previous_month_hope()

    assert list(loaded.columns) == ["Name", "-1", "-2"]
    assert loaded.iloc[0]["-1"] == "指"
    assert loaded.iloc[0]["-2"] == "なし"
