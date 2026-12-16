"""週間予定表で「その他」行を廃止し、セクションごとの行に分けるテスト（#212）。

以前は緩和回診・NST回診・学会などを全て「その他」行の1セルに
「セクション名:\\n名前」の形で詰め込んでいた。#212 の対応後は、
各セクションが独立した行になり、セルには名前だけが入る。
"""

import pandas as pd

from create_calender import CalendarCreator


def test_weekly_other_sections_collapsed_into_bottom_row(tmp_path):
    """対象業務は専用行ではなく最下段の「その他」行にまとまる。"""
    data = pd.DataFrame({
        "Name": ["A", "B", "C", "D", "E"],
        "日付": [1, 1, 1, 1, 1],
        "専属業務": ["調剤室", "4階", "学会", "調剤室", "調剤室"],
        "兼務業務": ["緩和回診", "NST回診", "", "NST回診", "役職者会議"],
        "当直": ["なし"] * 5,
    })

    files = CalendarCreator.mk_weekly_shift_schedule(data, 2026, 6, tmp_path)

    assert len(files) == 1
    sheet = pd.read_excel(files[0], index_col=0)
    # 専用行は無く、最下段が「その他」行
    for section in ("緩和回診", "NST回診", "学会", "役職者会議"):
        assert section not in sheet.index
    assert list(sheet.index)[-1] == "その他"
    # 業務ごとに改行し、名前同士は「,」でつなぐ。
    # 役職者会議は表示されない
    assert sheet.loc["その他", "6月1日（月）"] == (
        "緩和回診:PMA\nNST回診:B,D\n学会:C"
    )


def test_weekly_no_other_row_when_no_other_sections(tmp_path):
    """対象セクションが無い週でも「その他」行は作られない。"""
    data = pd.DataFrame({
        "Name": ["A"],
        "日付": [1],
        "専属業務": ["調剤室"],
        "兼務業務": [""],
        "当直": ["なし"],
    })

    files = CalendarCreator.mk_weekly_shift_schedule(data, 2026, 6, tmp_path)

    sheet = pd.read_excel(files[0], index_col=0)
    assert "その他" not in sheet.index
    assert sheet.loc["調剤室\n（月-木6名監査含）\n（金は隔週で6名/AM6名PM5名）\n（土AM7名PM6名監査含）", "6月1日（月）"] == "A"


def test_weekly_kachogyomu_row_hidden_when_empty(tmp_path):
    """課長業務は、その週に担当者がいなければ行自体が出ない（#212）。"""
    data = pd.DataFrame({
        "Name": ["A"],
        "日付": [1],
        "専属業務": ["調剤室"],
        "兼務業務": [""],
        "当直": ["なし"],
    })

    files = CalendarCreator.mk_weekly_shift_schedule(data, 2026, 6, tmp_path)

    sheet = pd.read_excel(files[0], index_col=0)
    assert "課長業務" not in sheet.index


def test_weekly_kachogyomu_row_shown_when_present(tmp_path):
    """課長業務の担当者がいる週は、固定の位置（DIと課長の間）に行が出る。"""
    data = pd.DataFrame({
        "Name": ["A", "B"],
        "日付": [1, 1],
        "専属業務": ["調剤室", "課長業務"],
        "兼務業務": ["", ""],
        "当直": ["なし", "なし"],
    })

    files = CalendarCreator.mk_weekly_shift_schedule(data, 2026, 6, tmp_path)

    sheet = pd.read_excel(files[0], index_col=0)
    assert sheet.loc["課長業務", "6月1日（月）"] == "B"
    index = list(sheet.index)
    assert index.index("DI等") < index.index("課長業務") < index.index("課長")


def test_weekly_bottom_row_small_font_centered(tmp_path):
    """最下段の「その他」行は小さいフォントで中央揃え（#372）。"""
    from openpyxl import load_workbook

    data = pd.DataFrame({
        "Name": ["A"],
        "日付": [1],
        "専属業務": ["調剤室"],
        "兼務業務": ["NST回診"],
        "当直": ["なし"],
    })
    files = CalendarCreator.mk_weekly_shift_schedule(data, 2026, 6, tmp_path)
    sheet = load_workbook(files[0]).active
    bottom = sheet.max_row
    assert sheet.cell(row=bottom, column=1).value == "その他"
    cell = sheet.cell(row=bottom, column=2)
    assert cell.value == "NST回診:A"
    assert cell.font.size == 9
    assert cell.alignment.horizontal == "center"
