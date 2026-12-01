"""スタッフ判定理由レポート（#120）のテスト。

mode1 が判定したスタッフ単位の理由（指定休の対象外・上限適用、
当直の前月バランス目標）を集約し、mode2 の配置不足レポート
（#156）に「スタッフ判定理由」シートとして追加する機能を検証する。

- 指定休の理由収集（WorkConstraints.log_offrequest_conflicts）:
  対象外の理由（休職・外来・月全体の育休産休）と、上限適用時の
  集計内容が全員分残ること。
- 当直の理由収集（OncallConstraints
  .add_oncall_prev_month_balance_penalties）:
  前月1回→目標2回、前月2回以上→目標1回の行が残ること。
- レポートの書き出し（CalendarCreator.mk_staffing_shortage_report）:
  不足シートと判定理由シートが同じファイルに入ること。
  判定理由だけでもファイルができ、どちらも無ければ作らないこと。
"""
import sys
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
from ortools.sat.python import cp_model

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from create_calender import CalendarCreator
from optimizer.mode1.constraint_diagnostics import TrackedCpModel
from optimizer.mode1.night_shift.oncall_constraints import OncallConstraints
from optimizer.mode1.primary_shift.work_constraints import WorkConstraints


def _make_work_constraint(*, hopes=None, kyushoku=False, sections=(1,)):
    """log_offrequest_conflicts を単独で呼べる最小の WorkConstraints。"""
    constraint = WorkConstraints.__new__(WorkConstraints)
    constraint.year = 2026
    constraint.month = 12
    constraint.days = 34
    constraint.staff = pd.DataFrame({"休職": [kyushoku]}, index=["A"])
    constraint.hope_list = pd.DataFrame(
        [{day: (hopes or {}).get(day, 7) for day in range(1, 35)}],
        index=["A"],
    )
    constraint.hope_day_column_map = {day: day for day in range(1, 35)}
    constraint.debug_enabled = False
    constraint._fixed_off_days = set()
    constraint._offrequest_excluded_days = set()
    constraint.prev_month_oncall_staff_ids = set()
    constraint.get_eligible_sections = {"A": list(sections)}
    constraint.offrequest_day = 10
    constraint.model = TrackedCpModel()
    constraint.optimizer = SimpleNamespace()
    return constraint


def test_offrequest_reason_for_regular_staff():
    constraint = _make_work_constraint()

    assert constraint.log_offrequest_conflicts() == {}

    assert constraint.offrequest_reason_rows == [{
        "スタッフ名": "A", "項目": "指定休",
        "内容": "上限10日を適用。確定休み0日（希望の指0日）",
    }]


def test_offrequest_reason_for_full_month_leave():
    constraint = _make_work_constraint(
        hopes={day: 3 for day in range(1, 32)}
    )

    assert constraint.log_offrequest_conflicts() == {}

    assert constraint.offrequest_reason_rows == [{
        "スタッフ名": "A", "項目": "指定休",
        "内容": "月全体が育休・産休のため指定休の対象外",
    }]


def test_offrequest_reason_for_partial_leave():
    constraint = _make_work_constraint(hopes={1: 3})

    assert constraint.log_offrequest_conflicts() == {}

    (row,) = constraint.offrequest_reason_rows
    assert row["スタッフ名"] == "A"
    assert row["項目"] == "指定休"
    assert "育休・産休の日を除いた30日を集計" in row["内容"]


def test_offrequest_reason_for_kyushoku_and_gairai():
    kyushoku = _make_work_constraint(kyushoku=True)
    kyushoku.log_offrequest_conflicts()
    assert kyushoku.offrequest_reason_rows == [{
        "スタッフ名": "A", "項目": "指定休",
        "内容": "休職のため指定休の対象外",
    }]

    gairai = _make_work_constraint(sections=(16,))
    gairai.log_offrequest_conflicts()
    assert gairai.offrequest_reason_rows == [{
        "スタッフ名": "A", "項目": "指定休",
        "内容": "外来のため指定休の対象外",
    }]


def test_oncall_balance_reason_rows():
    constraint = OncallConstraints.__new__(OncallConstraints)
    constraint.model = cp_model.CpModel()
    constraint.staff = pd.DataFrame(
        {"主任以上": [False, False], "当直": [True, True]},
        index=["Staff A", "Staff B"],
    )
    constraint.get_eligible_sections = {
        staff: [] for staff in constraint.staff.index
    }
    constraint.optimizer = SimpleNamespace(
        previous_month_oncall_counts={"Staff A": 1, "Staff B": 2}
    )
    constraint.monthly_oncall_counts = {
        staff: constraint.model.NewIntVar(0, 2, f"{staff}_count")
        for staff in constraint.staff.index
    }

    constraint.add_oncall_prev_month_balance_penalties()

    assert constraint.oncall_balance_reason_rows == [
        {
            "スタッフ名": "Staff A", "項目": "当直",
            "内容": "前月当直1回のため今月の目標2回",
        },
        {
            "スタッフ名": "Staff B", "項目": "当直",
            "内容": "前月当直2回のため今月の目標1回",
        },
    ]


_SHORTAGE_ROWS = [{
    "日付": "12/01", "曜日": "火曜日", "フロア": "DI",
    "時間帯": "PM", "必要人数": 1, "配置人数": 0, "不足数": 1,
}]
_REASON_ROWS = [{
    "スタッフ名": "Name1", "項目": "指定休",
    "内容": "月全体が育休・産休のため指定休の対象外",
}]


def test_report_contains_both_sheets(tmp_path):
    report_file = CalendarCreator.mk_staffing_shortage_report(
        _SHORTAGE_ROWS, 2026, 12, tmp_path, reason_rows=_REASON_ROWS
    )

    assert report_file == tmp_path / "配置不足レポート_2026_12.xlsx"
    shortage = pd.read_excel(report_file, sheet_name="配置不足")
    assert shortage.to_dict("records") == _SHORTAGE_ROWS
    reasons = pd.read_excel(report_file, sheet_name="スタッフ判定理由")
    assert reasons.to_dict("records") == _REASON_ROWS


def test_report_written_with_reasons_only(tmp_path):
    report_file = CalendarCreator.mk_staffing_shortage_report(
        [], 2026, 12, tmp_path, reason_rows=_REASON_ROWS
    )

    assert report_file == tmp_path / "配置不足レポート_2026_12.xlsx"
    reasons = pd.read_excel(report_file, sheet_name="スタッフ判定理由")
    assert reasons.to_dict("records") == _REASON_ROWS


def test_report_not_written_when_both_empty(tmp_path):
    assert (
        CalendarCreator.mk_staffing_shortage_report(
            [], 2026, 12, tmp_path, reason_rows=[]
        )
        is None
    )
    assert list(tmp_path.iterdir()) == []
