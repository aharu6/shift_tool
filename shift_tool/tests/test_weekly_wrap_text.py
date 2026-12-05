"""週間予定表の折り返し設定（#218）のテスト。

セル内の名前は改行で連結されるが、Excelは折り返し設定がないセルでは
改行を表示に反映しない。書き出されたファイルの全セルに wrap_text が
付いていることを確認する。
"""

import pandas as pd
from openpyxl import load_workbook

from create_calender import CalendarCreator


def test_weekly_schedule_cells_have_wrap_text(tmp_path):
    shift = pd.DataFrame(
        {
            "Name": ["Staff A", "Staff B"],
            "日付": [1, 1],
            "専属業務": ["調剤室", "調剤室"],
            "兼務業務": ["", ""],
            "当直": ["なし", "なし"],
        }
    )
    files = CalendarCreator.mk_weekly_shift_schedule(shift, 2026, 9, tmp_path)
    assert len(files) == 1

    workbook = load_workbook(files[0])
    worksheet = workbook.active
    # 同じセルに2名が改行で入っている
    cell_values = [
        cell.value
        for row in worksheet.iter_rows()
        for cell in row
        if isinstance(cell.value, str)
    ]
    assert any("Staff A\nStaff B" in value for value in cell_values)
    # 全セルに折り返しと中央揃えが付いている（実物レイアウト）
    for row in worksheet.iter_rows():
        for cell in row:
            if cell.coordinate in worksheet.merged_cells:
                continue
            assert cell.alignment is not None
            assert cell.alignment.wrap_text is True
            assert cell.alignment.vertical == "center"
            assert cell.alignment.horizontal == "center"
    # 列幅: A列は20、日付列は15
    assert worksheet.column_dimensions["A"].width == 20
    assert worksheet.column_dimensions["B"].width == 15
