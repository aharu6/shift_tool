"""mode2月間表・週間表の見た目調整のテスト。

月間表はmode1月間表（#243・#235）と同じレイアウトにし、週間表は
フォント・列幅・行高・罫線・土日色付け・印刷設定を整える。
"""

import datetime

import openpyxl
import pandas as pd

from create_calender import CalendarCreator
from optimizer.mode2.mode2 import read_mode1_attendance_offrequest_day


def test_monthly_appearance_matches_mode1_layout(tmp_path):
    """月間表は空白A列・B1月・B2指定休数・下部見出し繰り返しになる。"""
    rows = [
        {
            "Name": "A",
            "日付": day,
            "月間表示": "学会" if day == 1 else "",
            "月間表示_赤": False,
        }
        for day in (1, 2)
    ]
    result_file = CalendarCreator.mk_monthly_shift_schedule(
        pd.DataFrame(rows),
        2026,
        12,
        tmp_path,
        holidays=[],
        offrequest_day=10,
    )
    sheet = openpyxl.load_workbook(result_file).active

    assert sheet["A1"].value is None
    assert sheet["B1"].value == "12月"
    assert sheet["B1"].font.bold is True
    assert sheet["B1"].alignment.horizontal == "center"
    assert sheet["B1"].alignment.vertical == "center"
    assert sheet["B2"].value == "指定休：10日"
    assert sheet["B3"].value == "A"
    # 「学会」は表示幅4なので7pt（#235と同じ対応）
    assert sheet["C3"].value == "学会"
    assert sheet["C3"].font.name == "ＭＳ Ｐゴシック"
    assert sheet["C3"].font.size == 7
    assert sheet.column_dimensions["A"].width == 2.87
    assert sheet.column_dimensions["B"].width == 12.87
    assert sheet.column_dimensions["C"].width == 3.58
    assert sheet.row_dimensions[3].height == 21
    # スタッフ行の下に空行と日付・曜日行の繰り返し
    assert sheet.max_row == 6
    assert sheet.row_dimensions[4].height == 8
    assert sheet["C5"].value == 1
    assert sheet["C6"].value == "火"  # 2026-12-01は火曜
    assert sheet.page_setup.orientation == "portrait"
    assert sheet.page_setup.fitToWidth == 1
    assert sheet.page_setup.fitToHeight == 1


def test_monthly_floor_boundary_border_is_medium(tmp_path):
    """Floor所属の境目の下罫線が太線になる。"""
    rows = [
        {"Name": name, "日付": day, "月間表示": "", "月間表示_赤": False}
        for name in ("A", "B", "C")
        for day in (1, 2)
    ]
    result_file = CalendarCreator.mk_monthly_shift_schedule(
        pd.DataFrame(rows), 2026, 12, tmp_path, holidays=[],
        staff_floors=[10, 6, 6],
    )
    sheet = openpyxl.load_workbook(result_file).active
    # A（部長）とB（化療）の境目だけ太線、BとCの間は細線
    assert sheet["B3"].border.bottom.style == "medium"
    assert sheet["C3"].border.bottom.style == "medium"
    assert sheet["B4"].border.bottom.style == "thin"


def test_monthly_header_repeated_above_5f(tmp_path):
    """5F担当者の上に日付・曜日の行が繰り返される。"""
    rows = [
        {"Name": name, "日付": day, "月間表示": "", "月間表示_赤": False}
        for name in ("A", "B", "C")
        for day in (1, 2)
    ]
    result_file = CalendarCreator.mk_monthly_shift_schedule(
        pd.DataFrame(rows), 2026, 12, tmp_path, holidays=[],
        staff_floors=[10, 5, 5],
    )
    sheet = openpyxl.load_workbook(result_file).active
    # A行(3) の下に日付行(4)・曜日行(5)、その下に5FのB・C行
    assert sheet["B3"].value == "A"
    assert sheet["C4"].value == 1
    assert sheet["D4"].value == 2
    assert sheet["C5"].value == "火"  # 2026-12-01は火曜
    assert sheet["B6"].value == "B"
    assert sheet["B7"].value == "C"
    assert sheet["C4"].border.top.style == "medium"
    assert sheet["C5"].border.bottom.style == "medium"


def test_monthly_staff_sorted_by_sync_overall(tmp_path):
    """mode2月間表の行が全体で同期変数の降順に並ぶ（Floor順なし）。"""
    rows = [
        {"Name": name, "日付": day, "月間表示": "", "月間表示_赤": False}
        for name in ("C", "A", "B", "D")
        for day in (1, 2)
    ]
    staff = pd.DataFrame(
        {
            "Floor": [10, 6, 5, 3],
            "主任以上": [True, False, False, False],
            "同期変数": [1, 3, 2, None],
        },
        index=["A", "B", "C", "D"],
    )
    result_file = CalendarCreator.mk_monthly_shift_schedule(
        pd.DataFrame(rows), 2026, 12, tmp_path, holidays=[], staff=staff,
    )
    sheet = openpyxl.load_workbook(result_file).active
    # 同期変数 3→2→1、空欄のDは最後。主任・Floorでは並ばない
    assert [sheet.cell(row, 2).value for row in range(3, 7)] == [
        "B", "C", "A", "D",
    ]
    # Floor順ではないので5F見出し行は入らない
    assert sheet.max_row == 9


def test_monthly_spillover_columns_do_not_overwrite_first_days(tmp_path):
    """翌月分の表示ラベル1〜3が当月1〜3日の列幅・赤字を上書きしない。"""
    rows = [
        {
            "Name": "A",
            "日付": day,
            "月間表示": "指" if day == 1 else "",
            "月間表示_赤": day == 1,
        }
        for day in range(1, 35)
    ]
    result_file = CalendarCreator.mk_monthly_shift_schedule(
        pd.DataFrame(rows), 2026, 12, tmp_path, holidays=[]
    )
    sheet = openpyxl.load_workbook(result_file).active
    # 当月1〜3日（C〜E列）も他の日付列と同じ幅
    for column in ("C", "D", "E"):
        assert sheet.column_dimensions[column].width == 3.58
    # 集計列（AH〜AK）も日付列と同じ幅
    for column in ("AH", "AI", "AJ", "AK"):
        assert sheet.column_dimensions[column].width == 3.58
    # 当月1日の指が赤字になる
    assert sheet["C3"].value == "指"
    assert sheet["C3"].font.color.rgb == "FFFF0000"


def test_weekly_appearance(tmp_path):
    """週間表は実物レイアウト（見出し・列幅・行高・罫線・グレー見出し）になる。"""
    shift = pd.DataFrame(
        {
            "Name": ["Staff A", "Staff B", "Staff C", "Staff D"],
            "日付": [5, 5, 6, 5],
            "専属業務": ["調剤室", "調剤室", "調剤室", "4階"],
            "兼務業務": ["", "", "", ""],
            "当直": ["なし", "なし", "なし", "なし"],
        }
    )
    files = CalendarCreator.mk_weekly_shift_schedule(
        shift,
        2026,
        12,
        tmp_path,
        holidays=[(datetime.date(2026, 12, 6), "休業日")],
    )
    assert len(files) == 1
    sheet = openpyxl.load_workbook(files[0]).active

    assert sheet["A1"].value is None
    assert sheet["A1"].font.name == "ＭＳ Ｐゴシック"
    assert sheet["B1"].value == "12月5日（土）"
    assert sheet.column_dimensions["A"].width == 20
    assert sheet.column_dimensions["B"].width == 15
    dispensing_row = next(
        row for row in range(2, sheet.max_row + 1)
        if str(sheet.cell(row=row, column=1).value or "").startswith("調剤室")
    )
    # 調剤室行は最大2名なので行高30pt
    assert sheet.row_dimensions[dispensing_row].height == 30
    assert sheet.cell(row=dispensing_row, column=1).border.right.style == "medium"
    # 化療はAM・PM2行ではなく、病棟と同じ1人1行の縦長表示（#347）
    labels = [
        str(sheet.cell(row=row, column=1).value or "")
        for row in range(2, sheet.max_row + 1)
    ]
    assert "化療" in labels
    assert "化療AM" not in labels
    assert "化療PM" not in labels
    # 病棟見出しは縦に結合され、行間は点線
    ward_row = next(
        row for row in range(2, sheet.max_row + 1)
        if str(sheet.cell(row=row, column=1).value or "").startswith("4階")
    )
    assert any(
        merged.min_row == ward_row and merged.max_row > ward_row
        for merged in sheet.merged_cells.ranges
    )
    assert sheet.cell(row=ward_row, column=2).border.bottom.style == "dashed"
    # 土曜見出しは無色、日曜見出しだけグレー
    saturday_column = next(
        column for column in range(2, sheet.max_column + 1)
        if "12月5日" in str(sheet.cell(row=1, column=column).value)
    )
    sunday_column = next(
        column for column in range(2, sheet.max_column + 1)
        if "12月6日" in str(sheet.cell(row=1, column=column).value)
    )
    assert sheet.cell(row=1, column=saturday_column).fill.fill_type is None
    assert (
        sheet.cell(row=1, column=sunday_column).fill.fgColor.rgb
        == "FFBFBFBF"
    )
    assert sheet.page_setup.orientation == "landscape"
    assert sheet.page_setup.fitToWidth == 1
    assert sheet.page_setup.fitToHeight == 1


def test_read_attendance_offrequest_day(tmp_path):
    """mode1出勤表B2から指定休日数を読み取り、旧形式ではNoneになる。"""
    new_file = tmp_path / "new.xlsx"
    pd.DataFrame([[None, "12月", 1], [None, "指定休：10日", "火"]]).to_excel(
        new_file, index=False, header=False
    )
    assert read_mode1_attendance_offrequest_day(new_file) == 10

    old_file = tmp_path / "old.xlsx"
    pd.DataFrame([["Name", 1], ["曜日", "火"]]).to_excel(
        old_file, index=False, header=False
    )
    assert read_mode1_attendance_offrequest_day(old_file) is None


def test_weekly_chemo_vertical_layout(tmp_path):
    """化療は1人1行の縦長表示で、半休は出勤時間帯を先頭に付ける（#347）。"""
    shift = pd.DataFrame(
        {
            "Name": ["A", "B", "C", "D", "E", "F"],
            "日付": [1, 1, 1, 1, 1, 1],
            "専属業務": ["化療", "化療", "化療", "化療", "調剤室", "4階"],
            "兼務業務": ["", "", "", "", "", ""],
            "半休": ["", "AM休", "PM休", "", "PM休", "AM休"],
            "当直": ["なし"] * 6,
        }
    )
    files = CalendarCreator.mk_weekly_shift_schedule(
        shift, 2026, 6, tmp_path
    )
    assert len(files) == 1
    sheet = openpyxl.load_workbook(files[0]).active

    chemo_row = next(
        row for row in range(2, sheet.max_row + 1)
        if sheet.cell(row=row, column=1).value == "化療"
    )
    # 2026年6月1日（月）の列
    monday_column = next(
        column for column in range(2, sheet.max_column + 1)
        if "6月1日" in str(sheet.cell(row=1, column=column).value)
    )
    names = [
        sheet.cell(row=chemo_row + offset, column=monday_column).value
        for offset in range(4)
    ]
    # AM休のBは午後出勤で「PMB」、PM休のCは午前出勤で「AMC」
    assert names == ["A", "PMB", "AMC", "D"]
    # 見出しは4行分縦に結合される（固定枠4行）
    assert any(
        merged.min_row == chemo_row
        and merged.max_row == chemo_row + 3
        for merged in sheet.merged_cells.ranges
    )
    # 化療行のフォントは他と同じ11pt（旧8ptではない）
    assert sheet.cell(row=chemo_row, column=monday_column).font.size == 11
    # 半休のAM/PM先頭付けは調剤室・病棟など全セクション共通
    values = [
        str(sheet.cell(row=row, column=monday_column).value or "")
        for row in range(2, sheet.max_row + 1)
    ]
    assert "AME" in values  # 調剤室・PM休
    assert "PMF" in values  # 4階・AM休
    assert not any("（AM休）" in v or "（PM休）" in v for v in values)


def test_weekly_extra_section_row_for_sunday_hope_work(tmp_path):
    """日曜に希望出勤し既存セクションに無い配置先は行を足す（#351）。"""
    # 2026-12-08を祝日として扱い、12-07は平日
    shift = pd.DataFrame(
        {
            "Name": ["A", "B", "C", "D"],
            "日付": [8, 8, 8, 7],
            "専属業務": ["部長", "部長", "調剤室", "部長"],
            "兼務業務": ["", "", "", ""],
            "当直": ["なし", "なし", "なし", "なし"],
            "希望出勤": [True, False, True, True],
        }
    )
    files = CalendarCreator.mk_weekly_shift_schedule(
        shift,
        2026,
        12,
        tmp_path,
        holidays=[(datetime.date(2026, 12, 8), "祝日")],
    )
    sheet = openpyxl.load_workbook(files[0]).active
    labels = {
        str(sheet.cell(row=row, column=1).value or ""): row
        for row in range(2, sheet.max_row + 1)
    }
    # 既存セクションに無い「部長」行が足され、日曜の希望出勤者Aだけ出る
    assert "部長" in labels
    sunday_column = next(
        column for column in range(2, sheet.max_column + 1)
        if "12月8日" in str(sheet.cell(row=1, column=column).value)
    )
    monday_column = next(
        column for column in range(2, sheet.max_column + 1)
        if "12月7日" in str(sheet.cell(row=1, column=column).value)
    )
    assert sheet.cell(row=labels["部長"], column=sunday_column).value == "A"
    assert sheet.cell(row=labels["部長"], column=monday_column).value is None
