"""会議の対象メンバーを配置できなかった場合の警告（#334）のテスト。

mode1の会議出席はソフト制約のままなので、mode2では対象メンバーが
非出勤で会議に配置できないことがある。その場合に警告を出す。
休み希望・研修・学会希望がある場合と、役職者会議の外来所属者は
警告しない。
"""
from types import SimpleNamespace

import pandas as pd
import pytest
from ortools.sat.python import cp_model

from optimizer.mode2.concurrent_shift.meeting_constraints import (
    MeetingConstraints,
)


def _manager_meeting_constraint(attending, hope_value=7, floor=1,
                                attendance_mark=""):
    """役職者会議の判定用ハーネス（2026年12月・主任以上1名）。

    attending: 出勤表でその日出勤しているかどうか
    hope_value: その日の希望コード（7=希望なし）
    floor: 主所属フロア（9=外来）
    attendance_mark: 出勤表の印（○なら当直明けとして理由に反映される）
    """
    constraint = MeetingConstraints.__new__(MeetingConstraints)
    constraint.model = cp_model.CpModel()
    constraint.year, constraint.month, constraint.days = 2026, 12, 31
    constraint.staff = pd.DataFrame(
        {"主任以上": [True], "Floor": [floor], "Floor2": [None],
         "Floor3": [None]},
        index=["A"],
    )
    constraint.holiday_dates = set()
    constraint.hope_list = pd.DataFrame(
        7, index=["A"], columns=range(1, 32)
    )
    # 第1月曜（7日）に希望を設定
    constraint.hope_list.loc["A", 7] = hope_value
    constraint.hope_day_column_map = {day: day for day in range(1, 32)}
    constraint.debug_enabled = False
    constraint._meeting_candidates = set()
    shifts = {
        day: constraint.model.NewBoolVar(f"meeting_{day}")
        for day in range(1, 32)
    }
    constraint.optimizer = SimpleNamespace(
        get_attendance_status=lambda staff, day: attending,
        get_period_attendance_status=lambda staff, day, period: attending,
        get_concurrent_assignment_var=lambda staff, day, section: shifts[day],
        _attendance_value=lambda staff, day: attendance_mark,
        _normalize_attendance_mark=lambda value: str(value or "").strip(),
    )
    return constraint


def test_manager_meeting_absence_warning_for_non_attending_member():
    """対象メンバーが非出勤（希望なし）なら警告を記録する。"""
    constraint = _manager_meeting_constraint(attending=False)
    constraint.fixed_manager_meeting()
    warnings = getattr(constraint, "absence_warnings", [])
    # 第1・第3・第5月曜のうち祝日でない日が対象（12月は7・21日）
    assert [w[0] for w in warnings] == [7, 21]
    assert all(w[1] == "A" and w[2] == "役職者会議" for w in warnings)
    assert all(w[3] == "非出勤" for w in warnings)


def test_manager_meeting_absence_reason_is_oncall_next_day():
    """出勤表の印が○なら理由は「当直明け」になる。"""
    constraint = _manager_meeting_constraint(
        attending=False, attendance_mark="○"
    )
    constraint.fixed_manager_meeting()
    warnings = getattr(constraint, "absence_warnings", [])
    assert warnings
    assert all(w[3] == "当直明け" for w in warnings)


def test_manager_meeting_no_warning_when_day_off_requested():
    """休み希望（指）がある日は本人の希望なので警告しない。"""
    constraint = _manager_meeting_constraint(attending=False, hope_value=14)
    constraint.fixed_manager_meeting()
    day7 = [w for w in getattr(constraint, "absence_warnings", []) if w[0] == 7]
    assert day7 == []


def test_manager_meeting_no_warning_for_outpatient():
    """役職者会議では外来所属者は仕様上の対象外なので警告しない。"""
    constraint = _manager_meeting_constraint(attending=False, floor=9)
    constraint.fixed_manager_meeting()
    assert getattr(constraint, "absence_warnings", []) == []


def test_manager_meeting_no_warning_when_attending():
    """出勤している場合は非出勤の警告は出ず、ペナルティだけ記録する。"""
    constraint = _manager_meeting_constraint(attending=True)
    penalties = constraint.fixed_manager_meeting()
    assert penalties
    assert getattr(constraint, "absence_warnings", []) == []
    assert len(constraint.placement_penalties) == len(penalties)


def test_report_meeting_warnings_prints_both_kinds(capsys):
    """解の確定後、非出勤と未配置の両方の警告を表示する。"""
    constraint = _manager_meeting_constraint(attending=True)
    penalties = constraint.fixed_manager_meeting()
    # 非出勤の警告を1件手で足し、ペナルティは「配置されなかった」側にする
    constraint.absence_warnings = [(7, "B", "役職者会議", "当直明け")]
    solver = cp_model.CpSolver()
    # ペナルティ変数を全て1（未配置）に固定して解く
    for var, _label, _staff, _day in constraint.placement_penalties:
        constraint.model.Add(var == 1)
    assert solver.Solve(constraint.model) in (
        cp_model.OPTIMAL, cp_model.FEASIBLE
    )
    constraint.report_meeting_warnings(solver)
    out = capsys.readouterr().out
    assert "B は役職者会議の対象ですが、出勤表で当直明けのため配置できません" in out
    assert "A は役職者会議に配置されませんでした" in out


def test_report_meeting_warnings_silent_when_nothing_wrong(capsys):
    """配置できている場合は何も表示しない。"""
    constraint = _manager_meeting_constraint(attending=True)
    constraint.fixed_manager_meeting()
    solver = cp_model.CpSolver()
    for var, _label, _staff, _day in constraint.placement_penalties:
        constraint.model.Add(var == 0)
    assert solver.Solve(constraint.model) in (
        cp_model.OPTIMAL, cp_model.FEASIBLE
    )
    constraint.report_meeting_warnings(solver)
    assert capsys.readouterr().out == ""
