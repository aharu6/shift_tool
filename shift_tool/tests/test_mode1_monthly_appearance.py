"""mode1月間表の見た目（#243・#235）と新形式の読み戻しテスト。"""
from types import SimpleNamespace

import openpyxl
import pandas as pd
import pytest

from create_calender import CalendarCreator, _mode1_mark_font_size
from optimizer.mode2.mode2 import read_mode1_attendance_list


def _save(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    df_result = pd.DataFrame([
        {
            "Name": "A", "日付": 1, "当直": "なし", "勤務状態": "非出勤",
            "AM勤務": 0, "PM勤務": 0, "勤務時間": "",
        },
        {
            "Name": "A", "日付": 2, "当直": "なし", "勤務状態": "出勤",
            "AM勤務": 0, "PM勤務": 1, "勤務時間": "",
        },
        {
            "Name": "A", "日付": 3, "当直": "なし", "勤務状態": "出勤",
            "AM勤務": 1, "PM勤務": 1, "勤務時間": "",
        },
    ])
    hope_list = pd.DataFrame([
        {"Name": "A", "1": "有", "2": "PM出", "3": ""}
    ])
    optimizer = SimpleNamespace(
        staff=pd.DataFrame(
            {"Floor": [1], "Floor2": [None], "Floor3": [None]},
            index=["A"],
        ),
        offrequest_day=10,
        holidays=[],
    )
    CalendarCreator().save_results(df_result, hope_list, optimizer, 2026, 10)
    return tmp_path / "result" / "work_status_wide_2026_10.xlsx"


def test_mode1_monthly_appearance_matches_production_layout(tmp_path, monkeypatch):
    path = _save(tmp_path, monkeypatch)
    sheet = openpyxl.load_workbook(path, rich_text=True).active

    assert sheet["A1"].value is None
    assert sheet["A2"].value is None
    assert sheet["B1"].value == "10月"
    assert sheet["B1"].font.bold is True
    assert sheet["B2"].value == "指定休：10日"
    assert sheet["C1"].value == 1
    assert sheet["C2"].value == "木"
    assert sheet["A3"].value is None
    assert sheet["B3"].value == "A"
    assert sheet["C3"].value == "有"
    assert sheet["C3"].font.color.rgb == "FFFF0000"

    # スタッフ行の下に空行を挟んで日付・曜日行を繰り返す
    assert sheet.max_row == 6
    assert [sheet.cell(row=4, column=c).value for c in range(1, 6)] == [None] * 5
    assert sheet["C5"].value == 1
    assert sheet["C6"].value == "木"

    assert sheet.column_dimensions["A"].width == 2.87
    assert sheet.column_dimensions["B"].width == 12.87
    assert sheet.column_dimensions["C"].width == 3.58
    assert sheet.row_dimensions[3].height == 21
    assert sheet.row_dimensions[4].height == 8
    assert sheet["B3"].font.name == "ＭＳ Ｐゴシック"
    assert sheet["B3"].font.size == 11
    assert sheet["A3"].border.right.style == "medium"
    assert sheet["A3"].border.left is None
    assert sheet["A3"].border.top is None
    assert sheet["A3"].border.bottom is None
    assert sheet["B3"].border.left.style == "medium"
    assert sheet["B3"].border.right.style == "medium"
    assert sheet["C3"].border.left.style == "medium"
    assert sheet["C3"].border.top.style == "thin"
    assert sheet["C3"].border.bottom.style == "medium"  # スタッフ最終行
    assert sheet["C3"].alignment.horizontal == "center"
    assert sheet["C3"].alignment.vertical == "bottom"
    assert sheet.page_setup.orientation == "portrait"
    assert sheet.page_setup.fitToWidth == 1
    assert sheet.page_setup.fitToHeight == 1
    assert sheet.sheet_properties.pageSetUpPr.fitToPage is True
    assert sheet.page_margins.left == 0.25
    assert sheet.page_margins.top == 0.75

    # 半日希望のリッチテキストもフォントを保ち、赤字部分が残る
    rich = sheet["D3"].value
    assert str(rich) == "AM指PM出"
    blocks = [
        (block, None) if isinstance(block, str) else (block.text, block.font)
        for block in rich
    ]
    assert blocks[-1][0] == "PM出"
    assert blocks[-1][1].color.rgb == "FFFF0000"
    assert blocks[-1][1].rFont == "ＭＳ Ｐゴシック"
    assert blocks[-1][1].sz == 5  # 表示幅8の印は5pt（#235）

    # 土曜色は下部見出しにも付き、区切りの空行には付かない
    assert sheet["E3"].fill.fgColor.rgb == "FF67D5EB"
    assert sheet["E5"].fill.fgColor.rgb == "FF67D5EB"
    assert sheet["E4"].fill.patternType is None


def test_read_mode1_attendance_list_accepts_new_and_legacy_formats(
    tmp_path, monkeypatch
):
    path = _save(tmp_path, monkeypatch)
    frame = read_mode1_attendance_list(path)
    assert list(frame.columns) == ["Name", 1, 2, 3]
    assert frame.loc[0, "Name"] == "A"
    assert frame.loc[0, 1] == "有"
    assert len(frame) == 1  # 下部の見出し繰り返しは読まない

    legacy = tmp_path / "legacy.xlsx"
    pd.DataFrame(
        [["Name", 1, 2, 1], ["曜日", "木", "金", "土"], ["A", "出", "指", "◎"]]
    ).to_excel(legacy, index=False, header=False)
    legacy_frame = read_mode1_attendance_list(legacy)
    assert list(legacy_frame.columns) == ["Name", 1, 2, 3]
    assert legacy_frame.loc[0, 3] == "◎"


def test_read_mode1_attendance_list_skips_header_repeat_above_5f(tmp_path):
    """5Fの上の日付・曜日行があっても全スタッフを読める。"""
    path = tmp_path / "attendance.xlsx"
    pd.DataFrame(
        [
            [None, "12月", 1, 2],
            [None, "指定休：10日", "火", "水"],
            [None, "A", "出", "指"],
            [None, None, 1, 2],
            [None, None, "火", "水"],
            [None, "B", "指", "出"],
            [None, None, None, None],
            [None, None, 1, 2],
            [None, None, "火", "水"],
        ]
    ).to_excel(path, index=False, header=False)
    frame = read_mode1_attendance_list(path)
    assert frame["Name"].tolist() == ["A", "B"]
    assert frame.loc[1, 1] == "指"


@pytest.mark.parametrize(
    ("mark", "expected"),
    [
        (None, 11),
        ("", 11),
        ("指", 11),
        ("◎", 11),
        ("学会", 7),
        ("研修", 7),
        ("AM有", 7),
        ("PM指", 7),
        ("AM指\nPM有", 6),
        ("AM出PM出", 5),
        ("AM指PM出", 5),
        ("AM出PM出◎", 4),
    ],
)
def test_mode1_mark_font_size_by_display_width(mark, expected):
    assert _mode1_mark_font_size(mark) == expected
