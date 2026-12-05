"""#114 前月最終日の当直者は今月1日に当直明け（○）と表示するテスト。

- 最適化側では前月末当直者の1日は出勤不可になっているが、出力表の明けは
  今月内の当直列をずらして作るため、1日には○が付かず「指」になっていた
- 前月末当直者リスト（optimizer.prev_month_oncall_staff_ids）に含まれる
  スタッフの1日は、希望で○を出していなくても明け（○）と表示する
- 対象外のスタッフの1日は従来どおり（非出勤なら「指」）
"""
from types import SimpleNamespace

import openpyxl
import pandas as pd

from create_calender import CalendarCreator


def _run_save_results(tmp_path, monkeypatch, result_rows, hope_rows, prev_oncall):
    monkeypatch.chdir(tmp_path)
    df_result = pd.DataFrame(result_rows)
    hope_list = pd.DataFrame(hope_rows)
    optimizer = SimpleNamespace(
        staff=pd.DataFrame(
            {"Floor": [1] * len(hope_rows), "Floor2": [None] * len(hope_rows),
             "Floor3": [None] * len(hope_rows)},
            index=[row["Name"] for row in hope_rows],
        ),
        prev_month_oncall_staff_ids=prev_oncall,
    )
    CalendarCreator().save_results(df_result, hope_list, optimizer, 2026, 10)
    return tmp_path / "result" / "work_status_wide_2026_10.xlsx"


def _cell(xlsx_path, name, day):
    workbook = openpyxl.load_workbook(xlsx_path)
    sheet = workbook.active
    day_column = None
    for cell in sheet[1]:
        if cell.value == day:
            day_column = cell.column
    for row in sheet.iter_rows(min_row=3):
        if row[1].value == name:
            return sheet.cell(row=row[1].row, column=day_column).value
    raise AssertionError(f"{name} の行が見つからない")


def test_previous_month_end_oncall_shows_rest_on_day_one(tmp_path, monkeypatch):
    """前月末当直のスタッフは1日が明け（○）になる。"""
    path = _run_save_results(
        tmp_path, monkeypatch,
        [
            {"Name": "A", "日付": 1, "当直": "なし", "勤務状態": "非出勤"},
            {"Name": "A", "日付": 2, "当直": "なし", "勤務状態": "出勤"},
        ],
        [{"Name": "A", "1": "", "2": ""}],
        prev_oncall={"A"},
    )
    assert _cell(path, "A", 1) == "○"
    assert _cell(path, "A", 2) != "○"


def test_other_staff_day_one_unchanged(tmp_path, monkeypatch):
    """前月末当直でないスタッフの1日は従来どおり「指」のまま。"""
    path = _run_save_results(
        tmp_path, monkeypatch,
        [
            {"Name": "B", "日付": 1, "当直": "なし", "勤務状態": "非出勤"},
            {"Name": "B", "日付": 2, "当直": "なし", "勤務状態": "出勤"},
        ],
        [{"Name": "B", "1": "", "2": ""}],
        prev_oncall={"A"},
    )
    assert _cell(path, "B", 1) == "指"
