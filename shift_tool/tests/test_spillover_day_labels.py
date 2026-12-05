"""月間表の日付ラベル（#247）のテスト。

12月作成時のように翌月へはみ出す列（通し番号32以降）は、
32・33・34 ではなく実際の日付（1・2・3）と表示する。
表示ラベルが当月の日と重複するため、赤字化（#176）と
土日祝の色付け（#78）はラベルの値ではなく列の位置で対応付ける。
"""

import openpyxl
import pandas as pd

from create_calender import (
    CalendarCreator,
    _add_calendar_header_rows,
    _apply_hope_red_font,
    _apply_weekend_fills,
)
from optimizer.mode2.mode2 import renumber_attendance_day_columns
from optimizer.mode2.shift_optimizer import ShiftOptimizer

SATURDAY = "FF67D5EB"
HOLIDAY = "FFFF97C1"
RED = "FFFF0000"
DAYS = list(range(1, 35))  # 2026年12月＋1月3日まで（通し番号）


def _wide():
    wide = pd.DataFrame(
        {day: ["", ""] for day in DAYS},
        index=["StaffA", "StaffB"],
    )
    wide.index.name = "Name"
    weekdays = pd.Series({day: "月" for day in DAYS})
    return wide, weekdays


def test_header_labels_use_real_dates_for_spillover_days():
    wide, weekdays = _wide()
    frame = _add_calendar_header_rows(wide, weekdays, 2026, 12)
    header = frame.iloc[0].tolist()
    assert header == ["Name"] + list(range(1, 32)) + [1, 2, 3]
    # 曜日行とスタッフ行はそのまま付く
    assert frame.iloc[1, 0] == "曜日"
    assert frame.iloc[2, 0] == "StaffA"


def test_header_labels_without_year_month_keep_through_numbers():
    wide, weekdays = _wide()
    frame = _add_calendar_header_rows(wide, weekdays)
    assert frame.iloc[0].tolist() == ["Name"] + DAYS


def _make_relabeled_excel(path):
    """新しい表示ラベル（はみ出し列が 1・2・3）の出勤表を作る。"""
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    labels = list(range(1, 32)) + [1, 2, 3]
    sheet.append(["Name"] + labels)
    sheet.append(["曜日"] + [""] * len(labels))
    sheet.append(["StaffA"] + ["出"] * len(labels))
    sheet.append(["StaffB"] + ["出"] * len(labels))
    workbook.save(path)


def test_red_font_lands_on_spillover_column_not_same_label_day(tmp_path):
    path = tmp_path / "wide.xlsx"
    _make_relabeled_excel(path)
    # 通し32日（1月1日）と通し1日（12月1日）を赤くする
    _apply_hope_red_font(
        path, {("StaffA", 32), ("StaffA", 1)}, columns=["Name"] + DAYS
    )
    sheet = openpyxl.load_workbook(path).active
    # 通し1日は2列目、通し32日は33列目。ラベルはどちらも「1」
    assert sheet.cell(row=3, column=2).font.color.rgb == RED
    assert sheet.cell(row=3, column=33).font.color.rgb == RED
    # 赤指定のない通し2日（3列目）は赤くならない
    assert sheet.cell(row=3, column=3).font.color.rgb != RED


def test_monthly_counts_sit_right_after_last_day_of_month(tmp_path):
    """月間表の集計列は31日の直後、はみ出し列はその後ろ（#263）。

    赤字と色付けも、集計列を挟んだ新しい列位置で正しく付く。
    """
    rows = []
    for day in DAYS:
        mark = ""
        if day == 5:
            mark = "指"
        if day == 32:
            mark = "◎"
        rows.append({
            "Name": "StaffA", "日付": day,
            "月間表示": mark, "月間表示_赤": day == 32,
        })
    result_file = CalendarCreator.mk_monthly_shift_schedule(
        pd.DataFrame(rows), 2026, 12, tmp_path, holidays=[],
    )
    sheet = openpyxl.load_workbook(result_file).active
    header = [c.value for c in sheet[1]]
    assert header == (
        [None, "12月"] + list(range(1, 32))
        + ["指定休", "有給休暇", "研修・学会", "産前産後・育児休業"]
        + [1, 2, 3]
    )
    # 集計は12月分のみ: 通し5日（12/5）の指が1件、1月分は数えない
    assert sheet.cell(row=3, column=34).value == 1
    # 通し32日（1/1）の◎は集計列の後ろ（38列目）で赤字になる
    assert sheet.cell(row=3, column=38).value == "◎"
    assert sheet.cell(row=3, column=38).font.color.rgb == RED
    # 通し33日（1/2）は39列目で、休業日優先のピンク
    cell = sheet.cell(row=3, column=39)
    assert cell.fill.fgColor.rgb == HOLIDAY


def test_mode2_reader_renumbers_day_columns_by_position():
    """mode2が新しい表示ラベルの出勤表を読んでも、通し番号で引ける。

    見出しは [Name, 1..31, 1, 2, 3]（1月分が実日付）でも、
    列の位置から通し番号 1..34 に付け直すので、通し32日（1月1日）
    のセルと通し1日（12月1日）のセルを取り違えない。
    """
    labels = ["Name"] + list(range(1, 32)) + [1, 2, 3]
    marks = ["出"] * 34
    marks[0] = "指"   # 通し1日（12月1日）
    marks[31] = "◎"  # 通し32日（1月1日）
    frame = pd.DataFrame([["StaffA"] + marks], columns=labels)
    frame = renumber_attendance_day_columns(frame)
    assert list(frame.columns) == ["Name"] + DAYS

    optimizer = ShiftOptimizer.__new__(ShiftOptimizer)
    optimizer.mode1_attendance_list = frame.set_index("Name")
    assert optimizer._attendance_value("StaffA", 1) == "指"
    assert optimizer._attendance_value("StaffA", 32) == "◎"


def test_weekend_fills_with_relabeled_header(tmp_path):
    path = tmp_path / "wide.xlsx"
    _make_relabeled_excel(path)
    _apply_weekend_fills(path, 2026, 12, [], columns=["Name"] + DAYS)
    sheet = openpyxl.load_workbook(path).active

    def fill_rgb(column):
        cell = sheet.cell(row=3, column=column)
        if cell.fill is None or cell.fill.patternType is None:
            return None
        return cell.fill.fgColor.rgb

    # 通し5日（12/5・土曜）は6列目で青
    assert fill_rgb(6) == SATURDAY
    # 通し32日（1/1・金曜）は33列目だが年末年始の休業日なのでピンク
    assert fill_rgb(33) == HOLIDAY
    # 通し33日（1/2・土曜）は34列目で、休業日優先のピンク
    assert fill_rgb(34) == HOLIDAY
    # 通し1日（12/1・火曜）は2列目で色なし
    assert fill_rgb(2) is None
