"""12月作成時に翌1月4日・5日を出力するテスト（#277）。"""

from types import SimpleNamespace

import openpyxl
import pandas as pd

from create_calender import CalendarCreator


def test_december_output_extends_to_january_5(tmp_path, monkeypatch):
    """1月4日・5日は希望と明け・明けの休みだけが入る。"""
    monkeypatch.chdir(tmp_path)
    rows = []
    for name in ("A", "B", "C"):
        for day in (32, 33, 34):
            rows.append({
                "Name": name,
                "日付": day,
                "当直": (
                    "当直担当" if (name, day) in {("A", 34), ("B", 33)}
                    else "なし"
                ),
                "勤務状態": "非出勤",
            })
    hope_list = pd.DataFrame([
        {"Name": "A", "1.1": "指", "2.1": "指", "3.1": "指",
         "4.1": "", "5.1": ""},
        {"Name": "B", "1.1": "指", "2.1": "指", "3.1": "指",
         "4.1": "", "5.1": ""},
        {"Name": "C", "1.1": "指", "2.1": "指", "3.1": "指",
         "4.1": "出", "5.1": "×"},
    ])
    optimizer = SimpleNamespace(
        staff=pd.DataFrame(
            {"Floor": [1, 1, 1], "Floor2": [None] * 3,
             "Floor3": [None] * 3},
            index=["A", "B", "C"],
        )
    )
    CalendarCreator().save_results(
        pd.DataFrame(rows), hope_list, optimizer, 2026, 12
    )
    sheet = openpyxl.load_workbook(
        tmp_path / "result" / "work_status_wide_2026_12.xlsx"
    ).active
    headers = [
        sheet.cell(1, column).value
        for column in range(1, sheet.max_column + 1)
    ]
    assert headers[-3:] == [3, 4, 5]
    # 最終行の日付・曜日行も1月5日まである
    assert [
        sheet.cell(sheet.max_row - 1, column).value
        for column in range(sheet.max_column - 2, sheet.max_column + 1)
    ] == [3, 4, 5]
    assert sheet.cell(sheet.max_row, sheet.max_column).value == "火"
    values = {}
    for row in range(3, sheet.max_row + 1):
        name = sheet.cell(row, 2).value
        if name in {"A", "B", "C"}:
            values[name] = [
                sheet.cell(row, sheet.max_column - 1).value,
                sheet.cell(row, sheet.max_column).value,
            ]
    # A: 1月3日当直→4日○→5日指（明けの休み）
    assert values["A"] == ["○", "指"]
    # B: 1月3日○→4日指、5日は空欄
    assert values["B"] == ["指", None]
    # C: 希望そのまま
    assert values["C"] == ["出", "×"]
    # 4日・5日列も1月3日までの列と同じ幅・文字・背景色の扱い
    from openpyxl.utils import get_column_letter

    for column in (sheet.max_column - 1, sheet.max_column):
        assert sheet.column_dimensions[get_column_letter(column)].width == 3.58
        cell = sheet.cell(row=3, column=column)
        assert cell.font.name == "ＭＳ Ｐゴシック"
        assert cell.font.size == 11
