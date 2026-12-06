"""mode1月間表の外来スタッフ表示のテスト（#285）。

- 外来スタッフの名前の末尾に「(◎のみ)」を付ける（mode2の #261 と同じ）
- 外来スタッフの当直明け（○）は出力しない
"""

from types import SimpleNamespace

import openpyxl
import pandas as pd

from create_calender import CalendarCreator


def test_mode1_monthly_outpatient_suffix_and_no_ake(tmp_path, monkeypatch):
    """外来のAは「A(◎のみ)」になり、明け○が出ない。通常のBは○が出る。"""
    monkeypatch.chdir(tmp_path)
    rows = []
    for name in ("A", "B"):
        for day in range(1, 31):
            rows.append({
                "Name": name,
                "日付": day,
                "当直": "当直担当" if (name, day) == ("A", 5) or (name, day) == ("B", 5) else "なし",
                "勤務状態": "出勤",
            })
    hope_list = pd.DataFrame([
        {"Name": "A", **{str(d): "" for d in range(1, 31)}},
        {"Name": "B", **{str(d): "" for d in range(1, 31)}},
    ])
    optimizer = SimpleNamespace(
        staff=pd.DataFrame(
            {"Floor": [9, 1], "Floor2": [None, None], "Floor3": [None, None]},
            index=["A", "B"],
        )
    )
    CalendarCreator().save_results(
        pd.DataFrame(rows), hope_list, optimizer, 2026, 11
    )
    sheet = openpyxl.load_workbook(
        tmp_path / "result" / "work_status_wide_2026_11.xlsx"
    ).active
    values = {}
    for row in range(3, sheet.max_row + 1):
        name = sheet.cell(row, 2).value
        if name:
            values[name] = {
                sheet.cell(1, column).value: sheet.cell(row, column).value
                for column in range(3, sheet.max_column + 1)
            }
    assert "A(◎のみ)" in values
    assert values["A(◎のみ)"][5] == "◎"
    assert values["A(◎のみ)"][6] in (None, "")
    assert values["B"][5] == "◎"
    assert values["B"][6] == "○"
