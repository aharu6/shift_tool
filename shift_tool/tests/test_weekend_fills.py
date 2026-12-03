"""mode1月間シフト表の土曜・日曜・祝日列の色付け（#78）のテスト。

職場の決定済み勤務表に合わせ、土曜は青（67D5EB）、
日曜と祝日はピンク（FF97C1）で、日列の全行に色を付ける。
土曜日が祝日と重なる場合はピンクを優先する。
"""

import datetime

import openpyxl
from openpyxl.styles import PatternFill

from create_calender import _apply_weekend_fills

SATURDAY = "FF67D5EB"
HOLIDAY = "FFFF97C1"


def _make_wide_excel(path):
    """出勤表形式（1行目=日番号、2行目=曜日、3行目以降=スタッフ）の
    最小限のExcelを作る。2026年12月（36日=翌1月5日まで）を想定。"""
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    days = list(range(1, 37))
    sheet.append(["Name"] + days + ["当直回数"])
    sheet.append(["曜日"] + [""] * len(days) + [""])
    sheet.append(["StaffA"] + ["出"] * len(days) + [0])
    sheet.append(["StaffB"] + [""] * len(days) + [0])
    workbook.save(path)


def _fill_rgb(sheet, row, day):
    """日番号 day の列・指定行のセルの塗り色を返す（塗りなしは None）。"""
    day_to_column = {
        cell.value: cell.column
        for cell in sheet[1]
        if isinstance(cell.value, int)
    }
    cell = sheet.cell(row=row, column=day_to_column[day])
    if cell.fill is None or cell.fill.patternType is None:
        return None
    return cell.fill.fgColor.rgb


def test_weekend_and_holiday_fills_december_2026(tmp_path):
    path = tmp_path / "wide.xlsx"
    _make_wide_excel(path)
    holidays = [
        datetime.date(2026, 12, 30),
        datetime.date(2026, 12, 31),
        (datetime.date(2027, 1, 1), "元日"),
        datetime.date(2027, 1, 2),
        datetime.date(2027, 1, 3),
    ]
    _apply_weekend_fills(path, 2026, 12, holidays)

    sheet = openpyxl.load_workbook(path).active
    # 土曜（5日）は青、日曜（6日）はピンク。全行に付く
    for row in (1, 2, 3, 4):
        assert _fill_rgb(sheet, row, 5) == SATURDAY
        assert _fill_rgb(sheet, row, 6) == HOLIDAY
    # 平日（7日・月曜）は色なし
    assert _fill_rgb(sheet, 3, 7) is None
    # 年末の平日でも休業日（30日・水曜）はピンク
    assert _fill_rgb(sheet, 3, 30) == HOLIDAY
    # 1月2日（通し33日）は土曜だが休業日なのでピンク優先
    assert _fill_rgb(sheet, 3, 33) == HOLIDAY
    # 1月3日（通し34日・日曜）はピンク
    assert _fill_rgb(sheet, 3, 34) == HOLIDAY
    # 1月4日（通し35日・月曜、休業日でない）は色なし
    assert _fill_rgb(sheet, 3, 35) is None


def test_weekend_fills_without_holidays(tmp_path):
    path = tmp_path / "wide.xlsx"
    _make_wide_excel(path)
    _apply_weekend_fills(path, 2026, 12, [])

    sheet = openpyxl.load_workbook(path).active
    assert _fill_rgb(sheet, 3, 5) == SATURDAY
    assert _fill_rgb(sheet, 3, 6) == HOLIDAY
    # 年末年始（12/30〜1/3）は休日リストに無くてもピンクになる
    assert _fill_rgb(sheet, 3, 30) == HOLIDAY
    assert _fill_rgb(sheet, 3, 33) == HOLIDAY
    # 12月29日（火曜）は年末年始に含めない
    assert _fill_rgb(sheet, 3, 29) is None
