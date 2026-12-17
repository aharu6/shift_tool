from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest
from ortools.sat.python import cp_model

from create_calender import CalendarCreator
from optimizer.method.staff_name_matching import normalize_name_index
from optimizer.mode2.concurrent_shift.concurrent_constraints import ConcurrentConstraints
from optimizer.mode2.concurrent_shift.meeting_constraints import MeetingConstraints
from optimizer.mode2.primary_shift.weekly_placement_optimizer import WeeklyPlacementOptimizer
from optimizer.mode2.shift_optimizer import ShiftOptimizer
from optimizer.mode2.mode2 import Mode2Optimizer
from optimizer.method.baseshiftoptimizer import BaseShiftOptimizer


@pytest.mark.parametrize("header_row", [0, 1])
def test_mode2_reads_staff_conditions_with_either_header_row(tmp_path, header_row):
    path = tmp_path / "staff.xlsx"
    written = pd.DataFrame({"Name": ["A", "B"], "Floor": [8, 9]})
    with pd.ExcelWriter(path) as writer:
        written.to_excel(writer, sheet_name="member_list", index=False, startrow=header_row)

    # 読み込み時の型クリーニング（#47）で、str 列の Floor は
    # 数値の 8 / 9 が文字列の "8" / "9" に統一されて返る
    expected = pd.DataFrame({"Name": ["A", "B"], "Floor": ["8", "9"]})
    pd.testing.assert_frame_equal(Mode2Optimizer._read_staff_conditions(path), expected)


@pytest.mark.parametrize("names", [["Staff", "A"], ["Name", "Name"]])
def test_mode2_rejects_missing_or_ambiguous_staff_header(tmp_path, names):
    path = tmp_path / "staff.xlsx"
    pd.DataFrame({"column": names}).to_excel(
        path, sheet_name="member_list", index=False, header=False
    )
    with pytest.raises(ValueError, match="Name 列の見出し"):
        Mode2Optimizer._read_staff_conditions(path)


def _concurrent_constraint(days=26):
    constraint = ConcurrentConstraints.__new__(ConcurrentConstraints)
    constraint.model = cp_model.CpModel()
    constraint.staff = pd.DataFrame(index=["A", "B", "C"])
    constraint.days, constraint.year, constraint.month = days, 2026, 6
    constraint.holiday_dates = {date(2026, 6, 3)}
    constraint.get_eligible_sections = {
        "A": [18, 19, 24, 27],
        "B": [18, 19, 24, 27],
        "C": [],
    }
    constraint.hope_list = pd.DataFrame(7, index=constraint.staff.index, columns=range(1, days + 1))
    constraint.hope_list.loc["B", 1] = 10
    constraint.hope_day_column_map = {day: day for day in range(1, days + 1)}
    constraint.debug_enabled = False
    constraint.optimizer = SimpleNamespace(
        get_attendance_status=lambda staff, day: not (staff == "B" and day == 26),
        get_period_attendance_status=lambda staff, day, period: not (staff == "B" and day == 26),
    )
    constraint.concurrent_shifts = {
        (staff, day, section): constraint.model.NewBoolVar(f"{staff}_{day}_{section}")
        for staff in constraint.staff.index
        for day in range(1, days + 1)
        for section in (1, 2, 8, 15)
    }
    return constraint


def _saturday_chemo_reasons_constraint():
    """土曜化療の停止理由テスト用の constraint（2026-12-05を再現）。

    化療プール P1〜P5 が全員配置できない土曜（5日）を持つ。
    12・19・26日は P1 が候補になるため、停止対象は5日だけ。
    """
    constraint = ConcurrentConstraints.__new__(ConcurrentConstraints)
    constraint.staff = pd.DataFrame(index=["P1", "P2", "P3", "P4", "P5", "X"])
    constraint.days, constraint.year, constraint.month = 31, 2026, 12
    constraint.holiday_dates = set()
    constraint.get_eligible_sections = {
        "P1": [9, 1], "P2": [9, 1], "P3": [9, 1], "P4": [9, 1],
        "P5": [9],  # 調剤室には配置できない
        "X": [1],  # 化療プール外
    }
    constraint.hope_list = pd.DataFrame(
        7, index=constraint.staff.index, columns=range(1, 32)
    )
    constraint.hope_list.loc["P2", 5] = 14  # 指定休の希望
    constraint.hope_list.loc["P3", 5] = 3  # 育の希望
    constraint.hope_day_column_map = {day: day for day in range(1, 32)}
    constraint.debug_enabled = False
    marks = {"P1": "指", "P2": "指", "P3": "育", "P4": "○", "P5": "出", "X": "出"}
    constraint.optimizer = SimpleNamespace(
        get_attendance_status=lambda staff, day: day != 5 or staff == "P5",
        get_period_attendance_status=(
            lambda staff, day, period: day != 5 or staff == "P5"
        ),
        _attendance_value=lambda staff, day: marks[staff],
        _normalize_attendance_mark=BaseShiftOptimizer._normalize_attendance_mark,
    )
    return constraint


def test_saturday_chemo_stop_message_lists_reasons():
    """候補0名の土曜は、プール全員の不可理由を提示して停止する（#58）。"""
    constraint = _saturday_chemo_reasons_constraint()
    with pytest.raises(ValueError) as excinfo:
        constraint.add_mode2_saturday_chemo()
    message = str(excinfo.value)
    assert "2026-12-05" in message
    assert "2026-12-12" not in message
    assert "- P1: 終日出勤ではない、出勤表の記号は「指」" in message
    assert "- P2: 希望が指、終日出勤ではない" in message
    assert "- P3: 希望が育、終日出勤ではない" in message
    assert "- P4: 終日出勤ではない、出勤表の記号は「○」" in message
    assert "- P5: 調剤室に配置できない" in message
    assert "- X:" not in message  # 化療プール外は理由に出さない


def test_mode2_concurrent_days_eligibility_and_objective():
    constraint = _concurrent_constraint()
    penalties = constraint.add_mode2_safety_wg()
    constraint.add_mode2_heart_team()
    constraint.add_mode2_nst()
    penalties += constraint.add_mode2_infection_control()
    constraint.model.Minimize(sum(penalties))
    solver = cp_model.CpSolver()
    assert solver.Solve(constraint.model) == cp_model.OPTIMAL
    shifts = constraint.concurrent_shifts
    assert solver.Value(shifts["A", 26, 8]) == 1
    assert solver.Value(shifts["B", 26, 8]) == 0
    assert solver.Value(shifts["A", 19, 8]) == 0
    assert sum(solver.Value(shifts[name, 2, 1]) for name in ("A", "B", "C")) == 1
    assert sum(solver.Value(shifts[name, 4, 2]) for name in ("A", "B", "C")) == 1
    assert solver.Value(shifts["B", 1, 15]) == 1
    assert solver.Value(shifts["A", 1, 15]) == 0
    for name in ("A", "B", "C"):
        assert solver.Value(shifts[name, 3, 15]) == 0
        assert solver.Value(shifts[name, 3, 2]) == 0


def test_mode2_infection_control_work_request_priority():
    """#48: 出勤希望（コード1）の人も感染管理,ASTの優先候補になる。"""
    constraint = _concurrent_constraint()
    constraint.hope_list.loc["A", 1] = 1
    constraint.hope_list.loc["B", 1] = 7
    penalties = constraint.add_mode2_infection_control()
    constraint.model.Minimize(sum(penalties))
    solver = cp_model.CpSolver()
    assert solver.Solve(constraint.model) == cp_model.OPTIMAL
    shifts = constraint.concurrent_shifts
    assert solver.Value(shifts["A", 1, 15]) == 1
    assert solver.Value(shifts["B", 1, 15]) == 0


def test_mode2_infection_control_fallback_without_request():
    """#48: 希望者がいない日は配置可能スタッフ全員が候補になる。"""
    constraint = _concurrent_constraint()
    constraint.hope_list.loc["B", 1] = 7
    penalties = constraint.add_mode2_infection_control()
    constraint.model.Minimize(sum(penalties))
    solver = cp_model.CpSolver()
    assert solver.Solve(constraint.model) == cp_model.OPTIMAL
    shifts = constraint.concurrent_shifts
    assert sum(solver.Value(shifts[name, 1, 15]) for name in ("A", "B")) == 1
    assert solver.Value(shifts["C", 1, 15]) == 0


def test_initialized_mode2_constraints_use_concurrent_assignment_variables():
    staff = pd.DataFrame(
        {"Floor": [1], "ポリファーマシーチーム": [True]}, index=["A"]
    )
    hope = pd.DataFrame("", index=staff.index, columns=range(1, 31))
    attendance = hope.copy()
    optimizer = ShiftOptimizer(
        year=2026, month=6, holidays=[], staff_list_df=staff,
        hope_list=hope, mode1_attendance_list=attendance,
    )
    optimizer.days = 1
    optimizer.create_variables()
    optimizer._init_constraints()

    optimizer.work_constraitns.apply()
    assert optimizer.meeting_constraints.concurrent_shifts is optimizer.concurrent_shifts
    assert optimizer.concurrent_constraints.concurrent_shifts is optimizer.concurrent_shifts
    assert not optimizer.model.Validate()
    assert cp_model.CpSolver().Solve(optimizer.model) in (cp_model.OPTIMAL, cp_model.FEASIBLE)


@pytest.mark.parametrize(
    ("mark", "hope", "am", "pm"),
    [
        ("AM指", "AM指", False, True),
        ("AM有", "AM有PM出", False, True),
        ("AM指", "AM指\nPM出", False, True),
        ("AM指", "AM指×", False, True),
        ("PM有", "PM有", True, False),
        ("", "AM出勤", True, True),
        ("", "PM出勤", True, True),
        ("PM指", "AM出勤", True, False),
        ("AM指◎", "PM出勤", False, True),
        ("AM出PM出◎", "AM出勤", True, True),
        ("AM指PM有", "AM指PM有", False, False),
    ],
)
def test_mode2_half_day_availability(mark, hope, am, pm):
    optimizer = ShiftOptimizer.__new__(ShiftOptimizer)
    optimizer.year, optimizer.month, optimizer.days = 2026, 6, 30
    optimizer.mode1_attendance_list = pd.DataFrame([[mark]], index=["A"], columns=[1])
    optimizer.hope_input = pd.DataFrame([[hope]], index=["A"], columns=[1])
    optimizer.hope_day_column_map = {1: 1}

    assert optimizer.get_period_attendance_status("A", 1, "AM") is am
    assert optimizer.get_period_attendance_status("A", 1, "PM") is pm
    assert optimizer.get_attendance_status("A", 1) is (am or pm)


@pytest.mark.parametrize(
    ("attendance", "hope"),
    [
        ("", "AM有"), ("指", "AM指"), ("AM指", "PM指"),
        ("AM指", "AM有"), ("AM指", "出"), ("◎", "PM有"),
        ("◎", "AM出"), ("◎", "AM指PM有"), ("◎", "AM指×"),
    ],
)
def test_mode2_rejects_conflicting_half_day_inputs(attendance, hope):
    optimizer = ShiftOptimizer.__new__(ShiftOptimizer)
    optimizer.year, optimizer.month, optimizer.days = 2026, 6, 30
    optimizer.mode1_attendance_list = pd.DataFrame([[attendance]], index=["A"], columns=[1])
    optimizer.hope_input = pd.DataFrame([[hope]], index=["A"], columns=[1])
    optimizer.hope_day_column_map = {1: 1}

    with pytest.raises(ValueError, match="出勤表.*希望表"):
        optimizer.get_period_attendance_status("A", 1, "AM")


def test_mode2_rejects_unrecognized_half_day_mark():
    optimizer = ShiftOptimizer.__new__(ShiftOptimizer)
    optimizer.year, optimizer.month, optimizer.days = 2026, 6, 30
    optimizer.mode1_attendance_list = pd.DataFrame([["AM不明"]], index=["A"], columns=[1])
    optimizer.hope_input = pd.DataFrame([[""]], index=["A"], columns=[1])
    optimizer.hope_day_column_map = {1: 1}
    with pytest.raises(ValueError, match="未対応の半日勤務記号"):
        optimizer.get_period_attendance_status("A", 1, "AM")


def test_half_day_primary_assignment_counts_only_working_period():
    staff = pd.DataFrame(
        {"Floor": [8], "ポリファーマシーチーム": [True]}, index=["A"]
    )
    hope = pd.DataFrame("", index=staff.index, columns=range(1, 31))
    hope.loc["A", 1] = "AM有"
    optimizer = ShiftOptimizer(
        year=2026, month=6, holidays=[], staff_list_df=staff,
        hope_list=hope, mode1_attendance_list=hope.copy(),
    )
    optimizer.days = 1
    optimizer.create_variables()
    optimizer._init_constraints()
    optimizer.work_constraitns.apply()
    optimizer.model.Add(optimizer.shifts["A", 1, 1] == 1)
    optimizer.finalize_objective()
    solver = cp_model.CpSolver()
    assert solver.Solve(optimizer.model) == cp_model.OPTIMAL
    shortages = {
        label: solver.Value(var)
        for _, label, var, _ in optimizer.staffing_shortages
    }
    assert shortages["調剤AM"] == 7
    assert shortages["調剤PM"] == 6


@pytest.mark.parametrize(
    ("day", "mark", "section"),
    [(1, "AM有", 2), (1, "PM有", 6), (12, "AM指", 7),
     (19, "PM指", 7), (26, "PM有", 17)],
)
def test_half_day_blocks_duties_during_leave(day, mark, section):
    staff = pd.DataFrame(
        {"Floor": [1], "ポリファーマシーチーム": [True]}, index=["A"]
    )
    hope = pd.DataFrame("", index=staff.index, columns=range(1, 31))
    hope.loc["A", day] = mark
    optimizer = ShiftOptimizer(
        year=2026, month=6, holidays=[], staff_list_df=staff,
        hope_list=hope, mode1_attendance_list=hope.copy(),
    )
    optimizer.days = day
    optimizer.create_variables()
    optimizer.add_period_availability_constraints()
    optimizer.model.Add(optimizer.concurrent_shifts["A", day, section] == 1)
    assert cp_model.CpSolver().Solve(optimizer.model) == cp_model.INFEASIBLE


def test_second_friday_conference_allows_morning_only_staff():
    staff = pd.DataFrame(
        {"Floor": [8], "ポリファーマシーチーム": [True]}, index=["A"]
    )
    hope = pd.DataFrame("", index=staff.index, columns=range(1, 31))
    hope.loc["A", 12] = "PM有"
    optimizer = ShiftOptimizer(
        year=2026, month=6, holidays=[], staff_list_df=staff,
        hope_list=hope, mode1_attendance_list=hope.copy(),
    )
    optimizer.days = 12
    optimizer.create_variables()
    optimizer.add_period_availability_constraints()
    optimizer.model.Add(optimizer.concurrent_shifts["A", 12, 7] == 1)
    assert cp_model.CpSolver().Solve(optimizer.model) == cp_model.OPTIMAL


def test_tuesday_palliative_primary_requires_full_day():
    staff = pd.DataFrame(
        {"Floor": [8], "緩和回診": [True], "ポリファーマシーチーム": [True]},
        index=["A"],
    )
    hope = pd.DataFrame("", index=staff.index, columns=range(1, 31))
    hope.loc["A", 2] = "AM有"
    optimizer = ShiftOptimizer(
        year=2026, month=6, holidays=[], staff_list_df=staff,
        hope_list=hope, mode1_attendance_list=hope.copy(),
    )
    optimizer.days = 2
    optimizer.create_variables()
    optimizer._init_constraints()
    optimizer.concurrent_constraints.add_mode2_kanwa_staff()
    optimizer.model.Add(optimizer.shifts["A", 2, 10] == 1)
    assert cp_model.CpSolver().Solve(optimizer.model) == cp_model.INFEASIBLE


def _make_monday_audit_optimizer():
    """月曜（2026-06-01）の監査テスト用に、緩和担当Aと同僚B・Cを用意する。"""
    staff = pd.DataFrame(
        {
            "Floor": [8, 8, 8],
            "緩和回診": [True, False, False],
            "ポリファーマシーチーム": [False, True, False],
            "同期変数": [1, 1, 1],
        },
        index=["A", "B", "C"],
    )
    hope = pd.DataFrame("", index=staff.index, columns=range(1, 31))
    optimizer = ShiftOptimizer(
        year=2026, month=6, holidays=[], staff_list_df=staff,
        hope_list=hope, mode1_attendance_list=hope.copy(),
    )
    optimizer.days = 1
    optimizer.create_variables()
    optimizer._init_constraints()
    # apply() が設定する属性を、監査制約を単独で呼ぶために用意する
    optimizer.concurrent_constraints.eligible_sections = (
        optimizer.concurrent_constraints.get_eligible_sections
    )
    optimizer.concurrent_constraints.add_audit_staff()
    # Aは調剤室に配置され、月曜午後の緩和回診を担当する
    optimizer.model.Add(optimizer.shifts["A", 1, 1] == 1)
    optimizer.model.Add(optimizer.concurrent_shifts["A", 1, 5] == 1)
    return optimizer


def test_monday_palliative_staff_not_assigned_morning_audit():
    """月曜の緩和回診担当は午前の監査に入らない（#74）。

    午前は調剤室に配置する決まりのため、午前の監査が入ると
    調剤室が午後表示にずれてしまう。
    """
    optimizer = _make_monday_audit_optimizer()
    optimizer.model.Add(optimizer.concurrent_shifts["A", 1, 13] == 1)
    assert cp_model.CpSolver().Solve(optimizer.model) == cp_model.INFEASIBLE


def test_monday_palliative_staff_not_assigned_afternoon_audit():
    """月曜の緩和回診担当は午後の監査にも入らない（従来からの制約）。"""
    optimizer = _make_monday_audit_optimizer()
    optimizer.model.Add(optimizer.concurrent_shifts["A", 1, 14] == 1)
    assert cp_model.CpSolver().Solve(optimizer.model) == cp_model.INFEASIBLE


def test_monday_audit_can_be_assigned_to_other_staff():
    """緩和担当以外のスタッフは月曜の監査に入れる（#74の対照）。"""
    optimizer = _make_monday_audit_optimizer()
    optimizer.model.Add(optimizer.concurrent_shifts["B", 1, 13] == 1)
    optimizer.model.Add(optimizer.concurrent_shifts["C", 1, 14] == 1)
    assert cp_model.CpSolver().Solve(optimizer.model) == cp_model.OPTIMAL


def _make_porifa_tuesday_optimizer():
    """ポリファ開催火曜（2026-06-02）のテスト用オプティマイザを用意する。"""
    staff = pd.DataFrame(
        {
            "Floor": [8, 8, 8],
            "緩和回診": [False, False, False],
            "ポリファーマシーチーム": [True, True, False],
            "同期変数": [1, 1, 1],
        },
        index=["A", "B", "C"],
    )
    hope = pd.DataFrame("", index=staff.index, columns=range(1, 31))
    optimizer = ShiftOptimizer(
        year=2026, month=6, holidays=[], staff_list_df=staff,
        hope_list=hope, mode1_attendance_list=hope.copy(),
    )
    optimizer.days = 2
    optimizer.porifa_tuesday = 2
    optimizer.create_variables()
    optimizer._init_constraints()
    optimizer.concurrent_constraints.add_porifa_tuesday_concurrent_exclusion()
    return optimizer


def test_porifa_tuesday_member_has_no_concurrent_duties():
    """開催火曜はポリファメンバーに他の兼務業務を付けられない（#238）。"""
    optimizer = _make_porifa_tuesday_optimizer()
    # 心不全回診（兼務セクション1）をメンバーAに付けようとすると不可
    optimizer.model.Add(optimizer.concurrent_shifts["A", 2, 1] == 1)
    assert cp_model.CpSolver().Solve(optimizer.model) == cp_model.INFEASIBLE


def test_porifa_tuesday_member_has_no_audit():
    """開催火曜はポリファメンバーを監査にも付けられない（#238）。"""
    optimizer = _make_porifa_tuesday_optimizer()
    optimizer.model.Add(optimizer.concurrent_shifts["A", 2, 13] == 1)
    assert cp_model.CpSolver().Solve(optimizer.model) == cp_model.INFEASIBLE


def test_porifa_tuesday_non_member_can_have_concurrent_duties():
    """メンバー以外は開催火曜でも兼務業務を付けられる（#238の対照）。"""
    optimizer = _make_porifa_tuesday_optimizer()
    optimizer.model.Add(optimizer.concurrent_shifts["C", 2, 1] == 1)
    assert cp_model.CpSolver().Solve(optimizer.model) == cp_model.OPTIMAL


def _audit_fairness_spread(month):
    """監査回数を A=1・B=1・Z（0年目）=0 に固定したときの公平性スプレッドを返す。"""
    staff = pd.DataFrame(
        {
            "Floor": [8, 8, 8],
            "緩和回診": [False, False, False],
            "ポリファーマシーチーム": [True, False, False],
            "同期変数": [1, 1, 0],
        },
        index=["A", "B", "Z"],
    )
    hope = pd.DataFrame("", index=staff.index, columns=range(1, 32))
    optimizer = ShiftOptimizer(
        year=2026, month=month, holidays=[], staff_list_df=staff,
        hope_list=hope, mode1_attendance_list=hope.copy(),
    )
    optimizer.create_variables()
    optimizer._init_constraints()
    constraints = optimizer.concurrent_constraints
    constraints.eligible_sections = {name: [1] for name in staff.index}
    spread = constraints.add_audit_fairness_penalties()[0]
    for name in staff.index:
        for day in range(1, optimizer.days + 1):
            for section in (13, 14):
                var = optimizer.concurrent_shifts[name, day, section]
                optimizer.model.Add(var == int(name in ("A", "B") and day == 1 and section == 13))
    solver = cp_model.CpSolver()
    assert solver.Solve(optimizer.model) == cp_model.OPTIMAL
    return solver.Value(spread)


def test_audit_fairness_excludes_zero_year_staff_through_july():
    """4〜7月は0年目を監査の公平性算出から除外する（#34）。

    Z（0年目）の回数0が最小値にならないため、A・B同回数ならスプレッドは0。
    """
    assert _audit_fairness_spread(7) == 0


def test_audit_fairness_includes_zero_year_staff_from_august():
    """8月以降は0年目も監査の公平性算出に含める（#34の対照）。

    Zの回数0が最小値になるため、スプレッドは1になる。
    """
    assert _audit_fairness_spread(8) == 1


def test_porifa_requires_afternoon_availability():
    optimizer = ShiftOptimizer.__new__(ShiftOptimizer)
    optimizer.days, optimizer.year, optimizer.month = 30, 2026, 6
    optimizer.staff = pd.DataFrame({"ポリファーマシーチーム": [True]}, index=["A"])
    optimizer.mode1_attendance_list = pd.DataFrame("", index=["A"], columns=range(1, 31))
    optimizer.hope_input = optimizer.mode1_attendance_list.copy()
    optimizer.hope_day_column_map = {day: day for day in range(1, 31)}
    optimizer.holidays = []
    optimizer.mode1_attendance_list.loc["A", [5, 12, 19, 26]] = "PM有"
    optimizer.hope_input.loc["A", [5, 12, 19, 26]] = "PM有"
    with pytest.raises(ValueError, match="金曜日"):
        optimizer._select_porifa_days()


def test_extended_december_manager_meeting_restarts_week_count_in_january():
    constraint = MeetingConstraints.__new__(MeetingConstraints)
    constraint.model = cp_model.CpModel()
    constraint.year, constraint.month, constraint.days = 2028, 12, 34
    constraint.staff = pd.DataFrame(
        {"主任以上": [True], "Floor": [1], "Floor2": [None], "Floor3": [None]},
        index=["A"],
    )
    constraint.holiday_dates = set()
    constraint.hope_list = pd.DataFrame(7, index=["A"], columns=range(1, 35))
    constraint.hope_day_column_map = {day: day for day in range(1, 35)}
    constraint.debug_enabled = False
    shifts = {
        day: constraint.model.NewBoolVar(f"meeting_{day}")
        for day in range(1, 35)
    }
    constraint.optimizer = SimpleNamespace(
        get_attendance_status=lambda staff, day: True,
        get_period_attendance_status=lambda staff, day, period: True,
        get_concurrent_assignment_var=lambda staff, day, section: shifts[day],
    )
    constraint._meeting_candidates = set()

    penalties = constraint.fixed_manager_meeting()

    assert constraint._meeting_candidates == {("A", day, 6) for day in (4, 18, 32)}
    assert len(penalties) == 3


def test_extended_december_meeting_dates_and_porifa_candidates():
    constraint = MeetingConstraints.__new__(MeetingConstraints)
    constraint.model = cp_model.CpModel()
    constraint.year, constraint.month, constraint.days = 2026, 12, 34
    constraint.staff = pd.DataFrame(columns=["主任以上"])
    constraint.holiday_dates = set()
    constraint._get_porifa_staff_ids = lambda day: ["A"]
    constraint._porifa_members_have_no_day_off_request = lambda staff, day: True

    assert set(constraint._collect_available_porifa_weeks(4)) == {1, 2, 3, 4}
    assert constraint.second_friday_conference() == []
    assert constraint.fixed_medical_safety_working_group() == []
    assert constraint.general_meeting() == []
    assert constraint.yakushin() == []


def test_extended_december_monthly_meetings_do_not_count_january_as_december():
    constraint = MeetingConstraints.__new__(MeetingConstraints)
    constraint.model = cp_model.CpModel()
    constraint.year, constraint.month, constraint.days = 2026, 12, 34
    constraint.staff = pd.DataFrame(
        {"主任以上": [True], "Floor": [13], "Floor2": [2], "Floor3": [None]},
        index=["A"],
    )
    constraint.get_eligible_sections = {"A": [25]}
    constraint.hope_list = pd.DataFrame(7, index=["A"], columns=range(1, 35))
    constraint.hope_day_column_map = {day: day for day in range(1, 35)}
    constraint.debug_enabled = False
    constraint._meeting_candidates = set()
    shifts = {
        (day, section): constraint.model.NewBoolVar(f"meeting_{day}_{section}")
        for day in range(1, 35) for section in (7, 9, 17)
    }
    constraint.optimizer = SimpleNamespace(
        get_attendance_status=lambda staff, day: True,
        get_period_attendance_status=lambda staff, day, period: True,
        get_concurrent_assignment_var=lambda staff, day, section: shifts[day, section],
    )

    constraint.second_friday_conference()
    constraint.fixed_medical_safety_working_group()
    constraint.general_meeting()
    constraint.yakushin()

    assert constraint._meeting_candidates == {
        ("A", 3, 9), ("A", 11, 7), ("A", 18, 7), ("A", 25, 17)
    }


def test_heart_team_assignment_is_required_when_candidates_exist():
    constraint = _concurrent_constraint(days=2)
    constraint.add_mode2_heart_team()
    for name in ("A", "B"):
        constraint.model.Add(constraint.concurrent_shifts[name, 2, 1] == 0)
    assert cp_model.CpSolver().Solve(constraint.model) == cp_model.INFEASIBLE


def test_ict_is_soft_and_only_on_eligible_tuesday_afternoon():
    constraint = _concurrent_constraint(days=4)
    constraint.staff["ICT"] = [True, True, False]
    constraint.concurrent_shifts.update({
        (staff, day, 3): constraint.model.NewBoolVar(f"ict_{staff}_{day}")
        for staff in constraint.staff.index for day in range(1, 5)
        if (staff, day, 3) not in constraint.concurrent_shifts
    })
    terms = []
    constraint.optimizer.register_objective_term = lambda name, term: terms.append(term)
    constraint.add_mode2_ict()
    constraint.model.Add(constraint.concurrent_shifts["A", 2, 3] == 0)
    constraint.model.Minimize(sum(terms))
    solver = cp_model.CpSolver()
    assert solver.Solve(constraint.model) == cp_model.OPTIMAL
    assert solver.Value(constraint.concurrent_shifts["B", 2, 3]) == 1
    assert solver.Value(constraint.concurrent_shifts["C", 2, 3]) == 0
    assert solver.Value(constraint.concurrent_shifts["B", 1, 3]) == 0
    assert solver.ObjectiveValue() == 10


def test_ict_candidates_exclude_unavailable_staff():
    constraint = _concurrent_constraint(days=2)
    constraint.staff["ICT"] = [True, True, True]
    constraint.staff["休職"] = [False, False, True]
    constraint.hope_list.loc["B", 2] = 9
    assert constraint._mode2_ict_available_staff(1) == []
    assert constraint._mode2_ict_available_staff(2) == ["A"]


def test_saturday_chemo_uses_dispensing_and_requires_at_least_one():
    constraint = _concurrent_constraint(days=6)
    constraint.get_eligible_sections["A"] = [1, 9]
    constraint.get_eligible_sections["B"] = [1, 9]
    constraint.get_eligible_sections["C"] = [9]
    constraint.shifts = {
        (staff, day, 1): constraint.model.NewBoolVar(f"dispensing_{staff}_{day}")
        for staff in constraint.staff.index for day in range(1, 7)
    }
    constraint.concurrent_shifts.update({
        (staff, day, 11): constraint.model.NewBoolVar(f"chemo_{staff}_{day}")
        for staff in constraint.staff.index for day in range(1, 7)
    })
    terms = []
    constraint.optimizer.register_objective_term = lambda name, term: terms.append(term)
    constraint.add_mode2_saturday_chemo()
    constraint.model.Minimize(sum(terms))
    solver = cp_model.CpSolver()
    assert solver.Solve(constraint.model) == cp_model.OPTIMAL
    for staff in ("A", "B"):
        assert solver.Value(constraint.concurrent_shifts[staff, 6, 11]) == 1
        assert solver.Value(constraint.shifts[staff, 6, 1]) == 1
    assert solver.Value(constraint.concurrent_shifts["C", 6, 11]) == 0
    constraint.model.Add(constraint.concurrent_shifts["A", 6, 11] == 0)
    constraint.model.Add(constraint.concurrent_shifts["B", 6, 11] == 0)
    assert cp_model.CpSolver().Solve(constraint.model) == cp_model.INFEASIBLE


def _saturday_chemo_constraint(eligible):
    """土曜化療テスト用の制約スタブ（2026-06-06が土曜日）。"""
    constraint = _concurrent_constraint(days=6)
    constraint.get_eligible_sections = eligible
    constraint.shifts = {
        (staff, day, 1): constraint.model.NewBoolVar(f"dispensing_{staff}_{day}")
        for staff in constraint.staff.index for day in range(1, 7)
    }
    constraint.concurrent_shifts.update({
        (staff, day, 11): constraint.model.NewBoolVar(f"chemo_{staff}_{day}")
        for staff in constraint.staff.index for day in range(1, 7)
    })
    # 候補0名で停止するときの理由提示（#58）が使う optimizer の窓口
    constraint.optimizer._attendance_value = lambda staff, day: ""
    constraint.optimizer._normalize_attendance_mark = (
        BaseShiftOptimizer._normalize_attendance_mark
    )
    return constraint


def test_saturday_chemo_with_one_candidate():
    constraint = _saturday_chemo_constraint({"A": [1, 9], "B": [], "C": []})
    terms = []
    constraint.optimizer.register_objective_term = lambda name, term: terms.append(term)
    constraint.add_mode2_saturday_chemo()
    constraint.model.Minimize(sum(terms))
    solver = cp_model.CpSolver()
    assert solver.Solve(constraint.model) == cp_model.OPTIMAL
    assert solver.Value(constraint.concurrent_shifts["A", 6, 11]) == 1
    assert solver.ObjectiveValue() == 10000


def test_saturday_chemo_with_no_candidates_raises_clear_error():
    """候補者0名の土曜があると、解なしではなく対象日を示すエラーで止まる（#204）。"""
    constraint = _saturday_chemo_constraint({"A": [], "B": [], "C": []})
    constraint.optimizer.register_objective_term = lambda name, term: None
    with pytest.raises(
        ValueError,
        match=r"土曜化療の配置可能なスタッフがいないため停止します。\n2026-06-06（土）",
    ):
        constraint.add_mode2_saturday_chemo()


@pytest.mark.parametrize("full_day", [True, False])
def test_saturday_chemo_uses_actual_periods_for_half_day_work_request(full_day):
    constraint = _saturday_chemo_constraint({"A": [1, 9], "B": [], "C": []})
    constraint.hope_list.loc["A", 6] = 9
    constraint.optimizer.get_period_attendance_status = (
        lambda staff, day, period: full_day or period == "AM"
    )
    constraint.optimizer.register_objective_term = lambda name, term: None
    if full_day:
        constraint.add_mode2_saturday_chemo()
        assert cp_model.CpSolver().Solve(constraint.model) == cp_model.OPTIMAL
    else:
        # AMのみ出勤では終日候補にならず、候補者0名としてエラーになる
        with pytest.raises(ValueError, match="土曜化療の配置可能なスタッフがいない"):
            constraint.add_mode2_saturday_chemo()


def test_general_meeting_excludes_morning_only_hope():
    constraint = MeetingConstraints.__new__(MeetingConstraints)
    fixture = _concurrent_constraint(days=26)
    constraint.model = fixture.model
    constraint.staff = fixture.staff
    constraint.days, constraint.year, constraint.month = 26, 2026, 6
    constraint.debug_enabled = False
    constraint.hope_list = fixture.hope_list
    constraint.hope_day_column_map = fixture.hope_day_column_map
    constraint.hope_list.loc["A", 26] = 9
    assignments = {
        staff: constraint.model.NewBoolVar(f"meeting_{staff}")
        for staff in constraint.staff.index
    }
    constraint.optimizer = SimpleNamespace(
        get_attendance_status=lambda staff, day: staff != "B",
        get_period_attendance_status=lambda staff, day, period: staff not in {"A", "B"},
        get_concurrent_assignment_var=lambda staff, day, section: assignments[staff],
    )
    constraint.general_meeting()
    solver = cp_model.CpSolver()
    assert solver.Solve(constraint.model) == cp_model.OPTIMAL
    assert [solver.Value(assignments[staff]) for staff in ("A", "B", "C")] == [0, 0, 1]


def test_master_request_rejects_invalid_input_and_accepts_multiple(monkeypatch):
    optimizer = SimpleNamespace(
        days=30,
        staff=pd.DataFrame(index=["A", "B"]),
        get_attendance_status=lambda staff, day: day != 5,
        get_period_attendance_status=lambda staff, day, period: day != 5,
        concurrent_constraints=SimpleNamespace(
            get_eligible_sections={"A": [21], "B": []},
            _get_hope_value=lambda staff, day, default: 7,
            _hope_matches=lambda value, targets: value in targets,
        ),
    )
    responses = iter(["B", "A", "5", "AM", "A", "6", "AM", "A", "7", "PM", ""])
    monkeypatch.setattr("builtins.input", lambda prompt: next(responses))
    assert Mode2Optimizer._read_master_requests(optimizer) == {
        ("A", 6, "AM"), ("A", 7, "PM")
    }


def test_master_request_full_name_with_spaces_matches_staff_file(monkeypatch, capsys):
    staff = normalize_name_index(
        pd.DataFrame({"Name": ["山田　太郎"]}), source_label="staff"
    )
    optimizer = SimpleNamespace(
        days=30,
        staff=staff,
        get_attendance_status=lambda staff, day: True,
        get_period_attendance_status=lambda staff, day, period: True,
        concurrent_constraints=SimpleNamespace(
            get_eligible_sections={"山田太郎": [21]},
            _get_hope_value=lambda staff, day, default: 7,
            _hope_matches=lambda value, targets: value in targets,
        ),
    )
    responses = iter([" 山田 太郎 ", "6", "AM", "山田　太郎", "7", "PM", ""])
    prompts = []

    def read_input(prompt):
        prompts.append(prompt)
        return next(responses)

    monkeypatch.setattr("builtins.input", read_input)
    assert Mode2Optimizer._read_master_requests(optimizer) == {
        ("山田太郎", 6, "AM"), ("山田太郎", 7, "PM")
    }
    assert "フルネーム" in capsys.readouterr().out
    assert "フルネーム" in prompts[0]


def test_master_request_rejects_half_day_leave_period(monkeypatch, capsys):
    optimizer = SimpleNamespace(
        days=30,
        staff=pd.DataFrame(index=["A"]),
        get_attendance_status=lambda staff, day: True,
        get_period_attendance_status=lambda staff, day, period: period == "PM",
        concurrent_constraints=SimpleNamespace(
            get_eligible_sections={"A": [21]},
            _get_hope_value=lambda staff, day, default: 10,
            _hope_matches=lambda value, targets: value in targets,
        ),
    )
    responses = iter(["A", "1", "AM", "A", "1", "PM", ""])
    monkeypatch.setattr("builtins.input", lambda prompt: next(responses))
    assert Mode2Optimizer._read_master_requests(optimizer) == {("A", 1, "PM")}
    assert "指定時間帯は出勤可能ではありません" in capsys.readouterr().out


def test_master_request_allows_extra_work_period(monkeypatch):
    optimizer = SimpleNamespace(
        days=30,
        staff=pd.DataFrame(index=["A"]),
        get_attendance_status=lambda staff, day: True,
        get_period_attendance_status=lambda staff, day, period: True,
        concurrent_constraints=SimpleNamespace(
            get_eligible_sections={"A": [21]},
            _get_hope_value=lambda staff, day, default: 9,
            _hope_matches=lambda value, targets: value in targets,
        ),
    )
    responses = iter(["A", "1", "PM", ""])
    monkeypatch.setattr("builtins.input", lambda prompt: next(responses))
    assert Mode2Optimizer._read_master_requests(optimizer) == {("A", 1, "PM")}


def test_known_simultaneous_duties_are_incompatible():
    optimizer = ShiftOptimizer.__new__(ShiftOptimizer)
    optimizer.model = cp_model.CpModel()
    optimizer.staff = pd.DataFrame(index=["A"])
    optimizer.days, optimizer.year, optimizer.month = 1, 2026, 6
    optimizer.concurrent_shifts = {
        ("A", 1, section): optimizer.model.NewBoolVar(f"duty_{section}")
        for section in (1, 2, 3, 4, 5, 8, 9, 12, 13, 14, 15)
    }
    optimizer.master_shifts = {
        ("A", 1, period): optimizer.model.NewBoolVar(f"master_{period}")
        for period in ("AM", "PM")
    }
    optimizer.jisshu_shifts = {
        ("A", 1, period): optimizer.model.NewBoolVar(f"jisshu_{period}")
        for period in ("AM", "PM")
    }
    optimizer.add_concurrent_time_conflicts()
    optimizer.model.Add(optimizer.concurrent_shifts["A", 1, 4] == 1)
    optimizer.model.Add(optimizer.concurrent_shifts["A", 1, 5] == 1)
    assert cp_model.CpSolver().Solve(optimizer.model) == cp_model.INFEASIBLE


def test_mode2_attendance_reads_extended_december_work_status_values():
    optimizer = ShiftOptimizer.__new__(ShiftOptimizer)
    optimizer.mode1_attendance_list = pd.DataFrame(
        [[*([0] * 31), 1, 0, "◎"]],
        index=["A"],
        columns=range(1, 35),
    )
    optimizer.hope_input = pd.DataFrame(index=["A"])
    optimizer.hope_day_column_map = {}

    assert optimizer.get_attendance_status("A", 32)
    assert not optimizer.get_attendance_status("A", 33)
    assert optimizer.get_attendance_status("A", 34)


def test_saturday_chemo_allows_master_pm_but_not_am():
    def build(period):
        optimizer = ShiftOptimizer.__new__(ShiftOptimizer)
        optimizer.model = cp_model.CpModel()
        optimizer.staff = pd.DataFrame(index=["A"])
        optimizer.days, optimizer.year, optimizer.month = 6, 2026, 6
        optimizer.concurrent_shifts = {
            ("A", day, section): optimizer.model.NewBoolVar(f"duty_{day}_{section}")
            for day in range(1, 7) for section in range(1, 18)
        }
        optimizer.master_shifts = {
            ("A", day, p): optimizer.model.NewBoolVar(f"master_{day}_{p}")
            for day in range(1, 7) for p in ("AM", "PM")
        }
        optimizer.jisshu_shifts = {
            ("A", day, p): optimizer.model.NewBoolVar(f"jisshu_{day}_{p}")
            for day in range(1, 7) for p in ("AM", "PM")
        }
        optimizer.shifts = {
            ("A", day, 3): optimizer.model.NewBoolVar(f"admission_{day}")
            for day in range(1, 7)
        }
        optimizer.add_concurrent_time_conflicts()
        optimizer.model.Add(optimizer.concurrent_shifts["A", 6, 11] == 1)
        optimizer.model.Add(optimizer.master_shifts["A", 6, period] == 1)
        return optimizer.model

    assert cp_model.CpSolver().Solve(build("AM")) == cp_model.INFEASIBLE
    assert cp_model.CpSolver().Solve(build("PM")) == cp_model.OPTIMAL


def test_extended_december_time_conflicts_use_actual_january_weekday():
    def build(master_period):
        optimizer = ShiftOptimizer.__new__(ShiftOptimizer)
        optimizer.model = cp_model.CpModel()
        optimizer.staff = pd.DataFrame(index=["A"])
        optimizer.days, optimizer.year, optimizer.month = 34, 2026, 12
        optimizer.concurrent_shifts = {
            ("A", day, section): optimizer.model.NewBoolVar(f"duty_{day}_{section}")
            for day in range(1, 35) for section in range(1, 18)
        }
        optimizer.master_shifts = {
            ("A", day, period): optimizer.model.NewBoolVar(f"master_{day}_{period}")
            for day in range(1, 35) for period in ("AM", "PM")
        }
        optimizer.jisshu_shifts = {
            ("A", day, period): optimizer.model.NewBoolVar(f"jisshu_{day}_{period}")
            for day in range(1, 35) for period in ("AM", "PM")
        }
        optimizer.shifts = {
            ("A", day, 3): optimizer.model.NewBoolVar(f"admission_{day}")
            for day in range(1, 35)
        }
        optimizer.add_concurrent_time_conflicts()
        optimizer.model.Add(optimizer.concurrent_shifts["A", 33, 11] == 1)
        optimizer.model.Add(optimizer.master_shifts["A", 33, master_period] == 1)
        return optimizer.model

    assert cp_model.CpSolver().Solve(build("AM")) == cp_model.INFEASIBLE
    assert cp_model.CpSolver().Solve(build("PM")) == cp_model.OPTIMAL


def test_extended_december_porifa_selection_stays_within_december():
    optimizer = ShiftOptimizer.__new__(ShiftOptimizer)
    optimizer.days, optimizer.year, optimizer.month = 34, 2026, 12
    optimizer.staff = pd.DataFrame({"ポリファーマシーチーム": [True]}, index=["A"])
    optimizer.mode1_attendance_list = pd.DataFrame(
        "", index=["A"], columns=range(1, 35)
    )
    optimizer.holidays = []
    optimizer.hope_input = pd.DataFrame(index=["A"])
    optimizer.hope_day_column_map = {}

    assert optimizer._select_porifa_days() == (4, 8)

    optimizer.mode1_attendance_list.loc["A", [4, 11, 18]] = "休み"
    assert optimizer._select_porifa_days() == (25, 29)

    optimizer.mode1_attendance_list.loc["A", 25] = "休み"
    with pytest.raises(ValueError, match="候補日が存在しません"):
        optimizer._select_porifa_days()


def test_dispensing_counts_overlapping_pm_duties_once():
    constraint = WeeklyPlacementOptimizer.__new__(WeeklyPlacementOptimizer)
    constraint.model = cp_model.CpModel()
    constraint.staff = pd.DataFrame({"必須メンバー": [False]}, index=["A"])
    constraint.days, constraint.year, constraint.month = 1, 2026, 6
    constraint.holiday_dates = set()
    constraint.hope_list = pd.DataFrame()
    constraint.hope_day_column_map = {}
    constraint.debug_enabled = False
    constraint.eligible_sections = {"A": [1]}
    terms = []
    constraint.optimizer = SimpleNamespace(
        register_objective_term=lambda name, term: terms.append(term),
        get_period_attendance_status=lambda staff, day, period: True,
        master_shifts={
            ("A", 1, period): constraint.model.NewBoolVar(f"master_{period}")
            for period in ("AM", "PM")
        },
    )
    for var in constraint.optimizer.master_shifts.values():
        constraint.model.Add(var == 0)
    constraint.shifts = {
        ("A", 1, section): constraint.model.NewBoolVar(f"primary_{section}")
        for section in (1, 3, 4, 5, 6, 7, 8, 9)
    }
    constraint.concurrent_shifts = {
        ("A", 1, section): constraint.model.NewBoolVar(f"concurrent_{section}")
        for section in (1, 2, 3, 4, 5, 8, 9, 10, 12, 15)
    }
    for (_, _, section), var in constraint.shifts.items():
        constraint.model.Add(var == int(section == 1))
    for (_, _, section), var in constraint.concurrent_shifts.items():
        constraint.model.Add(var == int(section in (4, 5)))
    constraint.add_daily_staffing_targets()
    constraint.model.Minimize(sum(terms))
    solver = cp_model.CpSolver()
    assert solver.Solve(constraint.model) == cp_model.OPTIMAL
    shortages = {
        label: solver.Value(var)
        for _, label, var, _ in constraint.optimizer.staffing_shortages
    }
    assert shortages["調剤AM"] == 6
    assert shortages["調剤PM"] == 7


def test_saturday_admission_and_chemo_count_in_correct_periods():
    constraint = WeeklyPlacementOptimizer.__new__(WeeklyPlacementOptimizer)
    constraint.model = cp_model.CpModel()
    constraint.staff = pd.DataFrame({"必須メンバー": [False, False]}, index=["A", "B"])
    constraint.days, constraint.year, constraint.month = 6, 2026, 6
    constraint.holiday_dates = set()
    constraint.hope_list = pd.DataFrame()
    constraint.hope_day_column_map = {}
    constraint.debug_enabled = False
    constraint.eligible_sections = {"A": [1, 9], "B": [3]}
    terms = []
    constraint.optimizer = SimpleNamespace(
        register_objective_term=lambda name, term: terms.append(term),
        get_period_attendance_status=lambda staff, day, period: True,
        master_shifts={
            (staff, day, period): constraint.model.NewBoolVar(f"master_{staff}_{day}_{period}")
            for staff in constraint.staff.index
            for day in range(1, 7)
            for period in ("AM", "PM")
        },
    )
    constraint.shifts = {
        (staff, day, section): constraint.model.NewBoolVar(f"primary_{staff}_{day}_{section}")
        for staff in constraint.staff.index
        for day in range(1, 7)
        for section in (1, 3, 4, 5, 6, 7, 8, 9)
    }
    constraint.concurrent_shifts = {
        (staff, day, section): constraint.model.NewBoolVar(f"concurrent_{staff}_{day}_{section}")
        for staff in constraint.staff.index
        for day in range(1, 7)
        for section in (1, 2, 3, 4, 5, 7, 8, 9, 10, 11, 12, 15)
    }
    for (staff, day, section), var in constraint.shifts.items():
        constraint.model.Add(var == int((staff, section) in {("A", 1), ("B", 3)}))
    for (staff, day, section), var in constraint.concurrent_shifts.items():
        constraint.model.Add(var == int((staff, day, section) == ("A", 6, 11)))
    for (staff, day, period), var in constraint.optimizer.master_shifts.items():
        constraint.model.Add(var == int((staff, day, period) == ("A", 6, "PM")))

    constraint.add_daily_staffing_targets()
    constraint.model.Minimize(sum(terms))
    solver = cp_model.CpSolver()
    assert solver.Solve(constraint.model) == cp_model.OPTIMAL
    shortages = {
        label: solver.Value(var)
        for day, label, var, _ in constraint.optimizer.staffing_shortages
        if day == 6
    }
    assert shortages["調剤AM"] == 4
    assert shortages["調剤PM"] == 4
    assert shortages["化療_AM"] == 1
    assert shortages["化療_PM"] == 1


def test_sunday_manager_gets_no_primary_assignment():
    """#38: 日曜日は課長（25に配置可能なスタッフ）を専属業務に配置しない。

    部長（26）や一般スタッフの日曜配置は従来どおり。課長も平日は通常どおり
    1つの専属業務に配置される。
    """
    constraint = WeeklyPlacementOptimizer.__new__(WeeklyPlacementOptimizer)
    constraint.model = cp_model.CpModel()
    constraint.staff = pd.DataFrame(
        {"ポリファーマシーチーム": [False, False, False]},
        index=["A", "B", "C"],
    )
    constraint.days, constraint.year, constraint.month = 7, 2026, 6
    constraint.holiday_dates = set()
    constraint.primary_sections = (0, 1, 6, 10, 11, 17, 25, 26)
    constraint.get_eligible_sections = {
        "A": [1, 25], "B": [6], "C": [1, 26]
    }
    constraint.mode1_attendance_list = pd.DataFrame(
        "", index=constraint.staff.index, columns=range(1, 8)
    )
    constraint.hope_list = pd.DataFrame(
        7, index=constraint.staff.index, columns=range(1, 8)
    )
    constraint.hope_day_column_map = {day: day for day in range(1, 8)}
    constraint.debug_enabled = False
    constraint.optimizer = SimpleNamespace(
        porifa_tuesday=2,
        _normalize_attendance_mark=lambda value: value,
        get_attendance_status=lambda staff, day: True,
    )
    constraint.shifts = {
        (staff, day, section): constraint.model.NewBoolVar(f"{staff}_{day}_{section}")
        for staff in constraint.staff.index
        for day in range(1, 8)
        for section in constraint.primary_sections
        if section not in (0, 17)
    }
    constraint.apply_exclusive_assignment()
    solver = cp_model.CpSolver()
    assert solver.Solve(constraint.model) == cp_model.OPTIMAL
    # 7日（日曜）: 課長のAはどの専属業務にも配置されない
    assert all(
        solver.Value(var) == 0
        for (staff, day, section), var in constraint.shifts.items()
        if staff == "A" and day == 7
    )
    # 日曜でも部長と一般スタッフは従来どおり配置される
    assert solver.Value(constraint.shifts["B", 7, 6]) == 1
    assert solver.Value(constraint.shifts["C", 7, 26]) == 1
    # 1日（月曜）: 課長のAも通常どおり1つ配置される
    assert sum(
        solver.Value(var)
        for (staff, day, section), var in constraint.shifts.items()
        if staff == "A" and day == 1
    ) == 1


def test_sunday_manager_with_work_request_can_be_assigned():
    """#38の例外: 日曜でも、出勤希望がある課長は配置可能とする。"""
    constraint = WeeklyPlacementOptimizer.__new__(WeeklyPlacementOptimizer)
    constraint.model = cp_model.CpModel()
    constraint.staff = pd.DataFrame(
        {"ポリファーマシーチーム": [False]}, index=["A"]
    )
    constraint.days, constraint.year, constraint.month = 7, 2026, 6
    constraint.holiday_dates = set()
    constraint.primary_sections = (0, 1, 6, 10, 11, 17, 25, 26)
    constraint.get_eligible_sections = {"A": [1, 25]}
    constraint.mode1_attendance_list = pd.DataFrame(
        "", index=constraint.staff.index, columns=range(1, 8)
    )
    constraint.hope_list = pd.DataFrame(
        7, index=constraint.staff.index, columns=range(1, 8)
    )
    constraint.hope_list.loc["A", 7] = 1  # 7日（日曜）に出勤希望
    constraint.hope_day_column_map = {day: day for day in range(1, 8)}
    constraint.debug_enabled = False
    constraint.optimizer = SimpleNamespace(
        porifa_tuesday=2,
        _normalize_attendance_mark=lambda value: value,
        get_attendance_status=lambda staff, day: True,
    )
    constraint.shifts = {
        (staff, day, section): constraint.model.NewBoolVar(f"{staff}_{day}_{section}")
        for staff in constraint.staff.index
        for day in range(1, 8)
        for section in constraint.primary_sections
        if section not in (0, 17)
    }
    constraint.apply_exclusive_assignment()
    solver = cp_model.CpSolver()
    assert solver.Solve(constraint.model) == cp_model.OPTIMAL
    # 出勤希望があるので、日曜でも課長セクションに配置される
    assert solver.Value(constraint.shifts["A", 7, 25]) == 1


def test_weekly_excel_palliative_times_and_nst(tmp_path):
    data = pd.DataFrame({
        "Name": ["A", "B", "C"],
        "日付": [1, 4, 4],
        "専属業務": ["調剤室", "4階", "調剤室"],
        "兼務業務": ["緩和回診", "緩和回診", "NST回診"],
        "当直": ["なし", "当直担当", "なし"],
    })
    files = CalendarCreator.mk_weekly_shift_schedule(data, 2026, 6, tmp_path)
    assert len(files) == 1
    sheet = pd.read_excel(files[0], index_col=0)
    assert "AMA" in sheet.loc["調剤室\n（月-木6名監査含）\n（金は隔週で6名/AM6名PM5名）\n（土AM7名PM6名監査含）", "6月1日（月）"]
    # #372: 対象業務は最下段の「その他」行にまとめて表示される
    assert list(sheet.index)[-1] == "その他"
    assert "緩和回診:PMA" in sheet.loc["その他", "6月1日（月）"]
    assert "PMB ◎" in sheet.loc["4階\n月5名、火～土4名", "6月4日（木）"]
    assert "緩和回診:AMB ◎" in sheet.loc["その他", "6月4日（木）"]
    assert "NST回診:C" in sheet.loc["その他", "6月4日（木）"]


def test_weekly_excel_saturday_chemo_ict_and_master(tmp_path):
    data = pd.DataFrame({
        "Name": ["A", "B"],
        "日付": [6, 2],
        "専属業務": ["調剤室", "4階"],
        "兼務業務": ["化療,マスター管理", "ICT回診"],
        "マスター時間帯": ["PM", ""],
        "当直": ["なし", "なし"],
    })
    files = CalendarCreator.mk_weekly_shift_schedule(data, 2026, 6, tmp_path)
    sheet = pd.read_excel(files[0], index_col=0)
    assert sheet.loc["調剤室\n（月-木6名監査含）\n（金は隔週で6名/AM6名PM5名）\n（土AM7名PM6名監査含）", "6月6日（土）"] == "AMA"
    assert sheet.loc["化療", "6月6日（土）"] == "PMA"
    # #372: マスター管理・ICT回診は最下段の「その他」行に表示される
    assert sheet.loc["その他", "6月6日（土）"] == "マスター管理:PMA"
    assert sheet.loc["その他", "6月2日（火）"] == "ICT回診:B"


def test_weekly_excel_saturday_admission_moves_to_dispensing_pm(tmp_path):
    data = pd.DataFrame({
        "Name": ["A"],
        "日付": [6],
        "専属業務": ["入退院センター"],
        "兼務業務": [""],
        "当直": ["なし"],
    })
    files = CalendarCreator.mk_weekly_shift_schedule(data, 2026, 6, tmp_path)
    sheet = pd.read_excel(files[0], index_col=0)
    assert sheet.loc["入退院センター", "6月6日（土）"] == "AMA"
    assert sheet.loc["調剤室\n（月-木6名監査含）\n（金は隔週で6名/AM6名PM5名）\n（土AM7名PM6名監査含）", "6月6日（土）"] == "PMA"


def test_weekly_excel_saturday_admission_shows_only_worked_half(tmp_path):
    data = pd.DataFrame({
        "Name": ["A", "B"],
        "日付": [6, 6],
        "専属業務": ["入退院センター", "入退院センター"],
        "兼務業務": ["", ""],
        "半休": ["AM休", "PM休"],
        "当直": ["なし", "なし"],
    })
    files = CalendarCreator.mk_weekly_shift_schedule(data, 2026, 6, tmp_path)
    sheet = pd.read_excel(files[0], index_col=0)
    assert sheet.loc["入退院センター", "6月6日（土）"] == "AMB"
    assert sheet.loc["調剤室\n（月-木6名監査含）\n（金は隔週で6名/AM6名PM5名）\n（土AM7名PM6名監査含）", "6月6日（土）"] == "PMA"


def test_weekly_excel_palliative_half_day_does_not_show_off_period(tmp_path):
    data = pd.DataFrame({
        "Name": ["A", "B"],
        "日付": [1, 4],
        "専属業務": ["調剤室", "4階"],
        "兼務業務": ["緩和回診", "緩和回診"],
        "半休": ["AM休", "PM休"],
        "当直": ["なし", "なし"],
    })
    files = CalendarCreator.mk_weekly_shift_schedule(data, 2026, 6, tmp_path)
    sheet = pd.read_excel(files[0], index_col=0)
    assert pd.isna(sheet.loc["調剤室\n（月-木6名監査含）\n（金は隔週で6名/AM6名PM5名）\n（土AM7名PM6名監査含）", "6月1日（月）"])
    assert pd.isna(sheet.loc["4階\n月5名、火～土4名", "6月4日（木）"])
    assert "緩和回診:PMA" in sheet.loc["その他", "6月1日（月）"]
    assert "緩和回診:AMB" in sheet.loc["その他", "6月4日（木）"]


def test_weekly_excel_holiday_saturday_admission_is_unchanged(tmp_path):
    data = pd.DataFrame({
        "Name": ["A"],
        "日付": [3],
        "専属業務": ["入退院センター"],
        "兼務業務": [""],
        "当直": ["なし"],
    })
    files = CalendarCreator.mk_weekly_shift_schedule(data, 2025, 5, tmp_path)
    sheet = pd.read_excel(files[0], index_col=0)
    assert sheet.loc["入退院センター", "5月3日（土）"] == "A"
    assert pd.isna(sheet.loc["調剤室\n（月-木6名監査含）\n（金は隔週で6名/AM6名PM5名）\n（土AM7名PM6名監査含）", "5月3日（土）"])


def test_weekly_excel_spans_december_and_january_in_calendar_order(tmp_path):
    data = pd.DataFrame({
        "Name": ["A", "B", "C", "D", "E", "F"],
        "日付": [29, 30, 31, 32, 33, 34],
        "専属業務": ["調剤室"] * 6,
        "兼務業務": ["", "", "緩和回診", "ポリファーマシー", "化療", ""],
        "当直": ["なし"] * 6,
    })

    files = CalendarCreator.mk_weekly_shift_schedule(data, 2026, 12, tmp_path)

    assert len(files) == 1
    sheet = pd.read_excel(files[0], index_col=0)
    assert list(sheet.columns) == [
        "12月29日（火）", "12月30日（水）", "12月31日（木）",
        "1月1日（金）", "1月2日（土）", "1月3日（日）",
    ]
    assert sheet.loc["調剤室\n（月-木6名監査含）\n（金は隔週で6名/AM6名PM5名）\n（土AM7名PM6名監査含）", "12月31日（木）"] == "PMC"
    assert "ポリファーマシーチーム:D" in sheet.loc["その他", "1月1日（金）"]
    assert sheet.loc["化療", "1月2日（土）"] == "PME"


def test_weekly_excel_iso_week_year_rollover(tmp_path):
    data = pd.DataFrame({
        "Name": ["A", "B", "C"],
        "日付": [30, 31, 32],
        "専属業務": ["調剤室"] * 3,
        "兼務業務": ["", "", "ポリファーマシー"],
        "当直": ["なし"] * 3,
    })

    files = CalendarCreator.mk_weekly_shift_schedule(data, 2018, 12, tmp_path)

    # 週間表は1ファイルにまとめ、週ごとにシートを分ける（#381）
    assert [file.name for file in files] == ["Shift_week_2018_12.xlsx"]
    sheets = pd.read_excel(files[0], sheet_name=None, index_col=0)
    assert list(sheets) == ["第52週", "第1週"]
    first, second = sheets["第52週"], sheets["第1週"]
    assert list(first.columns) == ["12月30日（日）"]
    assert list(second.columns) == ["12月31日（月）", "1月1日（火）"]
    assert "ポリファーマシーチーム:C" in second.loc["その他", "1月1日（火）"]


@pytest.mark.parametrize("day", [0, 1.5, 37, None])
def test_weekly_excel_rejects_invalid_day(tmp_path, day):
    data = pd.DataFrame({
        "Name": ["A"], "日付": [day], "専属業務": ["調剤室"],
        "兼務業務": [""], "当直": ["なし"],
    })

    with pytest.raises(ValueError, match="日付が不正"):
        CalendarCreator.mk_weekly_shift_schedule(data, 2026, 12, tmp_path)


def _weekly_placement_optimizer(chemo_eligible=("A", "B", "C", "D"), maternity_day=None):
    # 2026年10月1日(木)〜5日(月)。4日は日曜で対象外、3日は土曜。
    constraint = WeeklyPlacementOptimizer.__new__(WeeklyPlacementOptimizer)
    constraint.model = cp_model.CpModel()
    constraint.staff = pd.DataFrame(
        {
            "Floor": [8] * 6,
            "Floor2": [8] * 6,
            "Floor3": [8] * 6,
            "必須メンバー": [False] * 6,
            "ポリファーマシーチーム": [False] * 6,
        },
        index=["A", "B", "C", "D", "E", "F"],
    )
    constraint.days, constraint.year, constraint.month = 5, 2026, 10
    constraint.holiday_dates = set()
    constraint.debug_enabled = False
    constraint.hope_list = pd.DataFrame(
        7, index=constraint.staff.index, columns=range(1, 6)
    )
    constraint.hope_day_column_map = {day: day for day in range(1, 6)}
    if maternity_day is not None:
        constraint.staff.loc["A", "Floor"] = 6
        constraint.hope_list.loc["A", maternity_day] = 3
    constraint.get_eligible_sections = {
        staff: ([1, 9] if staff in chemo_eligible else [1])
        for staff in constraint.staff.index
    }
    constraint.eligible_sections = constraint.get_eligible_sections
    constraint.shifts = {
        (staff, day, section): constraint.model.NewBoolVar(
            f"shift_{staff}_{day}_{section}"
        )
        for staff in constraint.staff.index
        for day in range(1, 6)
        for section in (1, 3, 4, 5, 6, 7, 8, 9)
    }
    constraint.concurrent_shifts = {
        (staff, day, section): constraint.model.NewBoolVar(
            f"concurrent_{staff}_{day}_{section}"
        )
        for staff in constraint.staff.index
        for day in range(1, 6)
        for section in (1, 2, 3, 4, 5, 7, 8, 9, 10, 11, 12, 15)
    }
    terms = []
    constraint.optimizer = SimpleNamespace(
        get_period_attendance_status=lambda staff, day, period: True,
        get_attendance_status=lambda staff, day: True,
        master_shifts={
            (staff, day, period): constraint.model.NewBoolVar(
                f"master_{staff}_{day}_{period}"
            )
            for staff in constraint.staff.index
            for day in range(1, 6)
            for period in ("AM", "PM")
        },
        register_objective_term=lambda name, term: terms.append(term),
        porifa_tuesday=None,
    )
    # マスター管理に入らない前提にし、化療に配置できないスタッフは0に固定する
    for var in constraint.optimizer.master_shifts.values():
        constraint.model.Add(var == 0)
    for staff in constraint.staff.index:
        if staff not in chemo_eligible:
            for day in range(1, 6):
                constraint.model.Add(constraint.shifts[staff, day, 9] == 0)
    constraint.add_daily_staffing_targets()
    constraint.model.Minimize(sum(terms))
    return constraint


def _chemo_count(solver, constraint, day):
    return sum(
        solver.Value(constraint.shifts[staff, day, 9])
        for staff in constraint.staff.index
    )


def test_weekday_chemo_minimum_is_guaranteed_when_candidates_exist():
    constraint = _weekly_placement_optimizer()
    solver = cp_model.CpSolver()
    assert solver.Solve(constraint.model) == cp_model.OPTIMAL
    for day in (1, 2, 5):  # 木・金・月
        assert _chemo_count(solver, constraint, day) >= 4


def test_weekday_chemo_minimum_is_a_hard_constraint():
    constraint = _weekly_placement_optimizer()
    constraint.model.Add(
        sum(
            constraint.shifts[staff, 1, 9] for staff in constraint.staff.index
        )
        <= 2
    )
    assert cp_model.CpSolver().Solve(constraint.model) == cp_model.INFEASIBLE


def test_weekday_chemo_minimum_stays_soft_when_candidates_are_short():
    constraint = _weekly_placement_optimizer(chemo_eligible=("A", "B", "C"))
    constraint.model.Add(
        sum(
            constraint.shifts[staff, 1, 9] for staff in constraint.staff.index
        )
        <= 2
    )
    solver = cp_model.CpSolver()
    assert solver.Solve(constraint.model) == cp_model.OPTIMAL
    assert _chemo_count(solver, constraint, 1) == 2


def test_weekday_chemo_minimum_drops_to_three_during_maternity_leave():
    # 化療フロアのスタッフが育休の日は、最低人数が4名から3名に下がる
    constraint = _weekly_placement_optimizer(maternity_day=1)
    constraint.model.Add(
        sum(
            constraint.shifts[staff, 1, 9] for staff in constraint.staff.index
        )
        <= 2
    )
    assert cp_model.CpSolver().Solve(constraint.model) == cp_model.INFEASIBLE

    constraint = _weekly_placement_optimizer(maternity_day=1)
    constraint.model.Add(
        sum(
            constraint.shifts[staff, 1, 9] for staff in constraint.staff.index
        )
        <= 3
    )
    solver = cp_model.CpSolver()
    assert solver.Solve(constraint.model) == cp_model.OPTIMAL
    assert _chemo_count(solver, constraint, 1) == 3


# ---------- 実習希望の収集と配置（#255） ----------


def _jisshu_optimizer_stub(**overrides):
    """実習希望収集テスト用の、入力検証に必要な最小限の optimizer。"""
    stub = SimpleNamespace(
        days=30,
        staff=pd.DataFrame(index=["A", "B"]),
        get_attendance_status=lambda staff, day: True,
        get_period_attendance_status=lambda staff, day, period: True,
        concurrent_constraints=SimpleNamespace(
            get_eligible_sections={"A": [20], "B": []},
            _get_hope_value=lambda staff, day, default: 7,
            _hope_matches=lambda value, targets: value in targets,
        ),
    )
    for key, value in overrides.items():
        setattr(stub, key, value)
    return stub


def test_jisshu_request_collects_periods_and_full_day(monkeypatch):
    """資格のない人は弾かれ、終日はAM・PMの両方として登録される。"""
    optimizer = _jisshu_optimizer_stub()
    responses = iter(["B", "A", "6", "終日", "A", "7", "AM", ""])
    monkeypatch.setattr("builtins.input", lambda prompt: next(responses))
    assert Mode2Optimizer._read_jisshu_requests(optimizer) == {
        ("A", 6, "AM"), ("A", 6, "PM"), ("A", 7, "AM")
    }


def test_jisshu_request_rejects_full_day_when_period_unavailable(monkeypatch, capsys):
    """PM出勤でない日に終日は登録できず、AMだけなら登録できる。"""
    optimizer = _jisshu_optimizer_stub(
        get_period_attendance_status=lambda staff, day, period: period == "AM",
    )
    responses = iter(["A", "6", "終日", "A", "6", "AM", ""])
    monkeypatch.setattr("builtins.input", lambda prompt: next(responses))
    assert Mode2Optimizer._read_jisshu_requests(optimizer) == {("A", 6, "AM")}
    assert "指定時間帯は出勤可能ではありません" in capsys.readouterr().out


def _jisshu_shift_optimizer(jisshu_requests):
    """実習配置の制約確認用に、1日分だけの ShiftOptimizer を作る。"""
    staff = pd.DataFrame(
        {"Floor": [8], "実習": [True], "ポリファーマシーチーム": [True]},
        index=["A"],
    )
    hope = pd.DataFrame("", index=staff.index, columns=range(1, 31))
    optimizer = ShiftOptimizer(
        year=2026, month=6, holidays=[], staff_list_df=staff,
        hope_list=hope, mode1_attendance_list=hope.copy(),
        jisshu_requests=jisshu_requests,
    )
    optimizer.days = 1
    optimizer.create_variables()
    return optimizer


def test_jisshu_assignment_follows_requests():
    """希望した時間帯だけ実習に配置され、希望が無ければ配置されない。"""
    optimizer = _jisshu_shift_optimizer({("A", 1, "AM")})
    optimizer.add_jisshu_assignments()
    solver = cp_model.CpSolver()
    assert solver.Solve(optimizer.model) == cp_model.OPTIMAL
    assert solver.Value(optimizer.jisshu_shifts["A", 1, "AM"]) == 1
    assert solver.Value(optimizer.jisshu_shifts["A", 1, "PM"]) == 0


def test_jisshu_not_assigned_as_primary_section():
    """実習希望が無くても専属業務に実習（20）が選ばれない（#365）。"""
    optimizer = _jisshu_shift_optimizer(set())
    WeeklyPlacementOptimizer(
        optimizer.model, optimizer
    ).apply_exclusive_assignment()
    # 実習を専属業務として強制すると解なしになる
    optimizer.model.Add(optimizer.shifts["A", 1, 20] == 1)
    assert cp_model.CpSolver().Solve(optimizer.model) == cp_model.INFEASIBLE


def test_jisshu_assignment_conflicts_with_concurrent_duties():
    """実習と同じ時間帯には、他の兼務業務（NST回診など）を重ねない。"""
    optimizer = _jisshu_shift_optimizer({("A", 1, "AM")})
    optimizer.add_jisshu_assignments()
    optimizer.add_concurrent_time_conflicts()
    # NST回診（兼務2、午前のグループ）を強制しても実習と重ならない
    optimizer.model.Add(optimizer.concurrent_shifts["A", 1, 2] == 0)
    solver = cp_model.CpSolver()
    assert solver.Solve(optimizer.model) == cp_model.OPTIMAL
    assert solver.Value(optimizer.jisshu_shifts["A", 1, "AM"]) == 1
    # 実習とNSTを両方強制すると解なしになる
    optimizer2 = _jisshu_shift_optimizer({("A", 1, "AM")})
    optimizer2.add_jisshu_assignments()
    optimizer2.add_concurrent_time_conflicts()
    optimizer2.model.Add(optimizer2.concurrent_shifts["A", 1, 2] == 1)
    assert cp_model.CpSolver().Solve(optimizer2.model) == cp_model.INFEASIBLE


# ---------- 月間シフト表の表示記号（#180） ----------


def _monthly_mark_optimizer(floor="調剤", hope=7):
    """月間表示記号テスト用の、必要最小限の optimizer。"""
    return SimpleNamespace(
        staff=pd.DataFrame(
            {"Floor": [floor], "Floor2": [None], "Floor3": [None]},
            index=["A"],
        ),
        _normalize_attendance_mark=BaseShiftOptimizer._normalize_attendance_mark,
        concurrent_constraints=SimpleNamespace(
            _get_hope_value=lambda staff, day, default: hope,
        ),
    )


def test_monthly_mark_oncall_and_day_after():
    optimizer = _monthly_mark_optimizer()
    assert Mode2Optimizer._monthly_display_mark(optimizer, "A", 1, "調剤室", "◎") == ("◎", False)
    assert Mode2Optimizer._monthly_display_mark(optimizer, "A", 1, "調剤室", "○") == ("○", False)


def test_monthly_mark_outpatient_shows_only_oncall():
    """外来スタッフは◎のみで、当直明け○も希望も出さない。"""
    optimizer = _monthly_mark_optimizer(floor="外来", hope=14)
    assert Mode2Optimizer._monthly_display_mark(optimizer, "A", 1, "休み", "◎") == ("◎", False)
    assert Mode2Optimizer._monthly_display_mark(optimizer, "A", 1, "休み", "○") == ("", False)
    assert Mode2Optimizer._monthly_display_mark(optimizer, "A", 1, "休み", "") == ("", False)


def test_monthly_mark_training_and_conference_from_primary():
    optimizer = _monthly_mark_optimizer()
    assert Mode2Optimizer._monthly_display_mark(optimizer, "A", 1, "研修", "") == ("研", True)
    assert Mode2Optimizer._monthly_display_mark(optimizer, "A", 1, "学会", "") == ("学", True)


@pytest.mark.parametrize(
    ("attendance", "hope", "mark"),
    [("休", 0, "休"), ("育", 3, "育"), ("有", 4, "有"), ("慶", 5, "慶"),
     ("産", 12, "産"), ("特", 13, "特"), ("夏", 15, "夏"),
     ("学会", 11, "学"), ("出", 1, ""), ("", 7, "")],
)
def test_monthly_mark_from_attendance_marks(attendance, hope, mark):
    """希望由来の記号は出勤表から引き継ぎ、赤字になる。"""
    optimizer = _monthly_mark_optimizer(hope=hope)
    assert Mode2Optimizer._monthly_display_mark(
        optimizer, "A", 1, "調剤室", attendance
    ) == (mark, bool(mark))


def test_monthly_mark_assigned_designated_holiday_is_not_red():
    """mode1が割り当てた指（希望なし）は表示するが赤字にしない。"""
    optimizer = _monthly_mark_optimizer(hope=7)
    assert Mode2Optimizer._monthly_display_mark(
        optimizer, "A", 1, "調剤室", "指"
    ) == ("指", False)
    optimizer = _monthly_mark_optimizer(hope=14)
    assert Mode2Optimizer._monthly_display_mark(
        optimizer, "A", 1, "調剤室", "指"
    ) == ("指", True)


def test_monthly_mark_half_day_marks():
    """半日希望は表記のまま出し、出のみの半日記号は空白にする。"""
    optimizer = _monthly_mark_optimizer(hope=[4, 1])
    assert Mode2Optimizer._monthly_display_mark(
        optimizer, "A", 1, "調剤室", "AM有PM出"
    ) == ("AM有PM出", True)
    optimizer = _monthly_mark_optimizer(hope=7)
    assert Mode2Optimizer._monthly_display_mark(
        optimizer, "A", 1, "調剤室", "AM出PM出"
    ) == ("", False)


def test_mk_monthly_shift_schedule_writes_wide_table(tmp_path):
    """月間表はスタッフ×日付の横持ちで、曜日行と記号が入る。"""
    rows = []
    for name, marks in (("A", {1: "◎", 2: "指"}), ("B", {1: "", 2: "有"})):
        for day in (1, 2):
            rows.append({
                "Name": name, "日付": day,
                "月間表示": marks[day],
                "月間表示_赤": marks[day] in {"指", "有"},
            })
    result_file = CalendarCreator.mk_monthly_shift_schedule(
        pd.DataFrame(rows), 2026, 6, tmp_path, holidays=[],
    )
    assert result_file.name == "Shift_month_2026_06.xlsx"
    frame = pd.read_excel(result_file, header=None)
    assert frame.iloc[0, 1] == "6月"
    assert frame.iloc[1, 2] == "月"  # 2026-06-01は月曜
    body = frame.iloc[2:4].set_index(1)
    assert body.loc["A", 2] == "◎"
    assert body.loc["A", 3] == "指"
    assert body.loc["B", 3] == "有"
    # 日付列の後ろに集計列が付く
    assert body.loc["A", 4] == 1  # 指定休
    assert body.loc["A", 5] == 0  # 有給休暇
    assert body.loc["B", 4] == 0
    assert body.loc["B", 5] == 1
    assert body.loc["A", 6] == 0  # 研修・学会
    assert body.loc["A", 7] == 0  # 産前産後・育児休業


def test_mk_monthly_shift_schedule_marks_outpatient_names(tmp_path):
    """外来スタッフの名前には「(◎のみ)」が付き、赤字もその行に付く（#261）。"""
    rows = []
    for name, marks in (("A", {1: "◎", 2: ""}), ("B", {1: "◎", 2: "指"})):
        for day in (1, 2):
            rows.append({
                "Name": name, "日付": day,
                "月間表示": marks[day],
                "月間表示_赤": day == 1,
            })
    result_file = CalendarCreator.mk_monthly_shift_schedule(
        pd.DataFrame(rows), 2026, 6, tmp_path, holidays=[],
        outpatient_names={"A"},
    )
    frame = pd.read_excel(result_file, header=None)
    body = frame.iloc[2:4].set_index(1)
    assert "A(◎のみ)" in body.index
    assert body.loc["A(◎のみ)", 2] == "◎"
    assert body.loc["B", 3] == "指"
    # 赤字が A(◎のみ) 行の◎セル（3行目・3列目）に付いている
    import openpyxl

    sheet = openpyxl.load_workbook(result_file).active
    assert sheet.cell(row=3, column=3).font.color.rgb == "FFFF0000"


def test_medical_safety_preferred_over_director_all_days():
    """部長と医療安全・感染管理の両方に入れる人は曜日によらず後者へ（#278）。"""
    constraint = WeeklyPlacementOptimizer.__new__(WeeklyPlacementOptimizer)
    constraint.model = cp_model.CpModel()
    constraint.staff = pd.DataFrame(
        {"ポリファーマシーチーム": [False]}, index=["A"]
    )
    # 2026-06-01 は月曜日、7日は日曜日
    constraint.days, constraint.year, constraint.month = 7, 2026, 6
    constraint.holiday_dates = set()
    constraint.primary_sections = (0, 14, 17, 26)
    constraint.get_eligible_sections = {"A": [14, 26]}
    constraint.mode1_attendance_list = pd.DataFrame(
        "", index=["A"], columns=range(1, 8)
    )
    constraint.hope_list = pd.DataFrame(7, index=["A"], columns=range(1, 8))
    constraint.hope_day_column_map = {day: day for day in range(1, 8)}
    constraint.debug_enabled = False
    constraint.optimizer = SimpleNamespace(
        porifa_tuesday=2,
        _normalize_attendance_mark=lambda value: value,
        get_attendance_status=lambda staff, day: True,
    )
    constraint.shifts = {
        ("A", day, section): constraint.model.NewBoolVar(f"A_{day}_{section}")
        for day in range(1, 8)
        for section in (14, 26)
    }
    constraint.apply_exclusive_assignment()
    solver = cp_model.CpSolver()
    assert solver.Solve(constraint.model) == cp_model.OPTIMAL
    for day in range(1, 8):
        assert solver.Value(constraint.shifts["A", day, 14]) == 1
        assert solver.Value(constraint.shifts["A", day, 26]) == 0
