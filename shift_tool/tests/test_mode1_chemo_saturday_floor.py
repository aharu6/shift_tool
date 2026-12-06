"""mode1 の土曜化療出勤下限（#58 判断2）のテスト。

各土曜日に、化療（セクション9）配置可能者のうち終日出勤できる人が
少なくとも1名は出勤することを保証する制約
（WorkConstraints.add_chemo_saturday_attendance_floor）を検証する。
当直者も「出勤」に数える方式（2026-12-05 本人判断）のため、
ここでは出勤変数が立つかどうかだけを見る。
"""
import sys
from pathlib import Path

import pandas as pd
from ortools.sat.python import cp_model

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from optimizer.mode1.primary_shift.work_constraints import WorkConstraints


class _StubOptimizer:
    """出勤変数と半日希望だけを持つテスト用スタブ。

    half_day_hopes: {(名前, 日): parse_half_day の戻り値相当}。
    指定のない (名前, 日) は半日希望なし（None）を返す。
    """

    def __init__(self, work_vars, half_day_hopes=None):
        self._work_vars = work_vars
        self._half_day_hopes = half_day_hopes or {}

    def get_primary_work_var(self, staff, day):
        return self._work_vars.get((staff, day))

    def get_half_day_hope(self, staff, day):
        return self._half_day_hopes.get((staff, day))


def _build_constraint(staff_floors, hopes, chemo_staff=None, half_day_hopes=None, holiday_dates=()):
    """WorkConstraints を __new__ で組み立て、土曜下限制約だけを適用する。

    staff_floors: {名前: Floor値}
    chemo_staff: 化療（セクション9）に配置可能なスタッフの集合。
        省略時は staff_floors の全員を化療配置可能とする。
    hopes: {名前: {日: 希望値}}（希望値はHOPE_MAPPING後の数値）
    対象は 2026 年 12 月（土曜は 5・12・19・26 日）。
    """
    if chemo_staff is None:
        chemo_staff = set(staff_floors)
    model = cp_model.CpModel()
    days = 31
    work_vars = {}
    for staff in staff_floors:
        for day in range(1, days + 1):
            work_vars[(staff, day)] = model.NewBoolVar(f"work_{staff}_{day}")

    constraint = WorkConstraints.__new__(WorkConstraints)
    constraint.model = model
    constraint.staff = pd.DataFrame(
        {
            "Floor": list(staff_floors.values()),
            "Floor2": [None] * len(staff_floors),
            "Floor3": [None] * len(staff_floors),
        },
        index=list(staff_floors.keys()),
    )
    constraint.days = days
    constraint.year = 2026
    constraint.month = 12
    constraint.holiday_dates = set(holiday_dates)
    constraint.debug_enabled = False
    constraint.eligible_sections = {
        staff: ([9] if staff in chemo_staff else []) for staff in staff_floors
    }
    hope_frame = pd.DataFrame(index=list(staff_floors.keys()), columns=range(1, days + 1))
    for staff, by_day in hopes.items():
        for day, value in by_day.items():
            hope_frame.loc[staff, day] = value
    constraint.hope_list = hope_frame
    constraint.hope_day_column_map = constraint._build_hope_day_column_map()
    constraint.optimizer = _StubOptimizer(work_vars, half_day_hopes)
    constraint.add_chemo_saturday_attendance_floor()
    return model, work_vars


def _solve_with_attendance(model, work_vars, attending, day):
    """指定日に attending のスタッフだけ出勤させて解けるか返す。

    固定制約をモデルへ追加するため、検証ごとにモデルを作り直すこと。
    """
    for (staff, var_day), var in work_vars.items():
        if var_day == day:
            model.Add(var == (1 if staff in attending else 0))
    solver = cp_model.CpSolver()
    return solver.Solve(model)


CHEMO3 = {"化療A": 6, "化療B": 6, "化療C": 6}
SATURDAY = 5  # 2026-12-05 は土曜


def test_saturday_floor_requires_one_attendee():
    model, work_vars = _build_constraint(CHEMO3, {})
    status = _solve_with_attendance(model, work_vars, set(), SATURDAY)
    assert status == cp_model.INFEASIBLE

    model, work_vars = _build_constraint(CHEMO3, {})
    status = _solve_with_attendance(model, work_vars, {"化療A"}, SATURDAY)
    assert status in (cp_model.OPTIMAL, cp_model.FEASIBLE)


def test_saturday_floor_not_applied_on_weekday():
    wednesday = 2  # 2026-12-02 は水曜
    model, work_vars = _build_constraint(CHEMO3, {})
    status = _solve_with_attendance(model, work_vars, set(), wednesday)
    assert status in (cp_model.OPTIMAL, cp_model.FEASIBLE)


def test_no_floor_when_all_have_off_hopes():
    # 全員が指希望の土曜は数えられる人がいないため下限を設けない
    hopes = {staff: {SATURDAY: 14} for staff in CHEMO3}
    model, work_vars = _build_constraint(CHEMO3, hopes)
    status = _solve_with_attendance(model, work_vars, set(), SATURDAY)
    assert status in (cp_model.OPTIMAL, cp_model.FEASIBLE)


def test_off_hope_member_does_not_count():
    # 化療Aは指希望なので、Aだけ出勤しても下限を満たさない
    hopes = {"化療A": {SATURDAY: 14}}
    model, work_vars = _build_constraint(CHEMO3, hopes)
    status = _solve_with_attendance(model, work_vars, {"化療A"}, SATURDAY)
    assert status == cp_model.INFEASIBLE

    model, work_vars = _build_constraint(CHEMO3, hopes)
    status = _solve_with_attendance(model, work_vars, {"化療B"}, SATURDAY)
    assert status in (cp_model.OPTIMAL, cp_model.FEASIBLE)


def test_training_and_conference_hopes_do_not_count():
    # 研修（6）・学会（11）は mode2 で休み扱いのため数えない
    hopes = {"化療A": {SATURDAY: 6}, "化療B": {SATURDAY: 11}}
    model, work_vars = _build_constraint(CHEMO3, hopes)
    status = _solve_with_attendance(
        model, work_vars, {"化療A", "化療B"}, SATURDAY
    )
    assert status == cp_model.INFEASIBLE

    model, work_vars = _build_constraint(CHEMO3, hopes)
    status = _solve_with_attendance(model, work_vars, {"化療C"}, SATURDAY)
    assert status in (cp_model.OPTIMAL, cp_model.FEASIBLE)


def test_half_day_hope_member_does_not_count():
    # 半日希望（AM出PM休相当）がある人は終日出勤にならないため数えない
    half_day_hopes = {
        ("化療A", SATURDAY): ({"AM": True, "PM": False}, {"PM": "指"}),
    }
    model, work_vars = _build_constraint(CHEMO3, {}, half_day_hopes=half_day_hopes)
    status = _solve_with_attendance(model, work_vars, {"化療A"}, SATURDAY)
    assert status == cp_model.INFEASIBLE

    model, work_vars = _build_constraint(CHEMO3, {}, half_day_hopes=half_day_hopes)
    status = _solve_with_attendance(model, work_vars, {"化療B"}, SATURDAY)
    assert status in (cp_model.OPTIMAL, cp_model.FEASIBLE)


def test_non_chemo_staff_does_not_count():
    # 化療に配置できないスタッフの出勤では下限を満たさない
    floors = {"化療A": 6, "化療B": 6, "調剤C": 8}
    model, work_vars = _build_constraint(floors, {}, chemo_staff={"化療A", "化療B"})
    status = _solve_with_attendance(model, work_vars, {"調剤C"}, SATURDAY)
    assert status == cp_model.INFEASIBLE


def test_saturday_floor_skips_holiday_saturday():
    """土曜と重なる祝日は休日体制のため、出勤の下限を設けない（#288）。"""
    import datetime

    holidays = {datetime.date(2026, 12, 5)}  # 12/5（土）を祝日とする
    model, work_vars = _build_constraint(CHEMO3, {}, holiday_dates=holidays)
    status = _solve_with_attendance(model, work_vars, set(), SATURDAY)
    assert status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
