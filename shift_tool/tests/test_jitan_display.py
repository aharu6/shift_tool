"""時短スタッフの登録と週間表の「Name(時短)」表記のテスト（#241）。

- スタッフ条件の列定義に真偽値の任意列「時短」が含まれること
- 型統一（#47）で「時短」列も bool にそろうこと
- mode2週間表で、時短スタッフの名前末尾に (時短) が付くこと
  （表示名がある場合は表示名の方に付く）
"""

import json

import pandas as pd

from create_calender import (
    CalendarCreator,
    _is_truthy_flag,
    _oncall_display_name,
    _weekly_base_name,
)
from optimizer.method.staff_conditions import _clean_staff_conditions
from staff_conditions.staff_conditions_json import (
    COLUMN_NAMES,
    COLUMNS,
    load_staff_conditions,
)


def test_jitan_column_defined_as_optional_bool():
    """列定義に「時短」（bool・任意）が含まれること。"""
    column = next(c for c in COLUMNS if c["name"] == "時短")
    assert column["type"] == "bool"
    assert column["optional"] is True


def test_jitan_values_are_cleaned_to_bool():
    """文字列で入った「時短」も型統一で bool になること（#47）。"""
    frame = pd.DataFrame(
        {
            "Name": ["A", "B"],
            "時短": ["TRUE", "FALSE"],
        }
    )
    cleaned = _clean_staff_conditions(frame)
    assert cleaned["時短"].tolist() == [True, False]


def _write_json(tmp_path, staff_list):
    path = tmp_path / "staff_conditions.json"
    path.write_text(
        json.dumps(
            {"version": 2, "staff": staff_list}, ensure_ascii=False
        ),
        encoding="utf-8",
    )
    return path


def test_load_fills_missing_optional_jitan(tmp_path):
    """「時短」の無い既存JSONは、時短=None で補われて読み込めること。"""
    record = {name: None for name in COLUMN_NAMES}
    record.update({"Name": "A", "当直": False, "休職": False,
                   "Sex": "M", "Floor": "調剤室", "主任以上": False,
                   "緩和回診": False, "心不全回診": False,
                   "ポリファーマシーチーム": False, "実習": False,
                   "NST": False, "マスター管理": False, "RI": False,
                   "医薬品安全使用WG": False, "認知症せん妄ラウンド": False,
                   "日曜出勤": False, "感染管理,AST": False, "ICT": False})
    del record["時短"]
    loaded = load_staff_conditions(_write_json(tmp_path, [record]))
    assert loaded[0]["時短"] is None
    assert loaded[0]["Name"] == "A"


def test_load_still_rejects_missing_required_column(tmp_path):
    """必須列の不足は今まで通りエラーになること。"""
    record = {name: None for name in COLUMN_NAMES}
    record.update({"Name": "A", "当直": False, "休職": False,
                   "Sex": "M", "Floor": "調剤室", "主任以上": False,
                   "緩和回診": False, "心不全回診": False,
                   "ポリファーマシーチーム": False, "実習": False,
                   "NST": False, "マスター管理": False, "RI": False,
                   "医薬品安全使用WG": False, "認知症せん妄ラウンド": False,
                   "日曜出勤": False, "感染管理,AST": False, "ICT": False})
    del record["当直"]
    try:
        load_staff_conditions(_write_json(tmp_path, [record]))
    except ValueError as e:
        assert "当直" in str(e)
    else:
        raise AssertionError("必須列の不足でエラーになるはず")


def test_is_truthy_flag_variants():
    """真偽値らしい値の判定が想定どおりであること。"""
    assert _is_truthy_flag(True) is True
    assert _is_truthy_flag(1) is True
    assert _is_truthy_flag("TRUE") is True
    assert _is_truthy_flag("1") is True
    assert _is_truthy_flag(False) is False
    assert _is_truthy_flag(0) is False
    assert _is_truthy_flag("FALSE") is False
    assert _is_truthy_flag(None) is False


def _weekly_sheet(tmp_path, data, staff_info):
    files = CalendarCreator.mk_weekly_shift_schedule(
        data, 2026, 6, tmp_path, staff_info=staff_info
    )
    assert len(files) == 1
    return pd.read_excel(files[0], index_col=0)


def test_weekly_jitan_suffix(tmp_path):
    """時短スタッフだけ名前の末尾に (時短) が付くこと。"""
    data = pd.DataFrame(
        {
            "Name": ["A", "B"],
            "日付": [1, 1],
            "専属業務": ["調剤室", "4階"],
            "兼務業務": ["", ""],
            "当直": ["なし", "なし"],
        }
    )
    staff_info = pd.DataFrame(
        {"時短": [True, False], "表示名": [None, None]}, index=["A", "B"]
    )
    sheet = _weekly_sheet(tmp_path, data, staff_info)
    dispensing = sheet.loc[
        "調剤室\n（月-木6名監査含）\n（金は隔週で6名/AM6名PM5名）\n（土AM7名PM6名監査含）",
        "6月1日（月）",
    ]
    assert dispensing == "A(時短)"
    assert sheet.loc["4階\n月5名、火～土4名", "6月1日（月）"] == "B"


def test_weekly_jitan_suffix_follows_display_name(tmp_path):
    """表示名が設定されているスタッフは表示名の方に (時短) が付くこと。"""
    data = pd.DataFrame(
        {
            "Name": ["A"],
            "日付": [1],
            "専属業務": ["調剤室"],
            "兼務業務": [""],
            "当直": ["なし"],
        }
    )
    staff_info = pd.DataFrame(
        {"時短": [True], "表示名": ["表示A"]}, index=["A"]
    )
    sheet = _weekly_sheet(tmp_path, data, staff_info)
    dispensing = sheet.loc[
        "調剤室\n（月-木6名監査含）\n（金は隔週で6名/AM6名PM5名）\n（土AM7名PM6名監査含）",
        "6月1日（月）",
    ]
    assert dispensing == "表示A(時短)"


def test_weekly_without_jitan_column_is_unchanged(tmp_path):
    """「時短」列の無いスタッフ条件でも従来どおり出力されること。"""
    data = pd.DataFrame(
        {
            "Name": ["A"],
            "日付": [1],
            "専属業務": ["調剤室"],
            "兼務業務": [""],
            "当直": ["なし"],
        }
    )
    staff_info = pd.DataFrame({"表示名": [None]}, index=["A"])
    sheet = _weekly_sheet(tmp_path, data, staff_info)
    dispensing = sheet.loc[
        "調剤室\n（月-木6名監査含）\n（金は隔週で6名/AM6名PM5名）\n（土AM7名PM6名監査含）",
        "6月1日（月）",
    ]
    assert dispensing == "A"


def test_oncall_display_name():
    """当直の日の表示名（#344）。

    時短スタッフは「(時短)」を外して「Name◎」、通常スタッフは
    従来どおり「Name ◎」、半休装飾がある時短者は注記だけ外す。
    """
    assert _oncall_display_name("A(時短)") == "A◎"
    assert _oncall_display_name("B") == "B ◎"
    assert _oncall_display_name("A(時短)（AM休）") == "A（AM休） ◎"


def test_weekly_base_name_strips_oncall_mark_without_space():
    """「Name◎」からも素の名前を取り出せること（#344）。"""
    assert _weekly_base_name("A◎") == "A"
    assert _weekly_base_name("A ◎") == "A"
    assert _weekly_base_name("A(時短)") == "A"


def test_weekly_jitan_oncall_has_no_suffix(tmp_path):
    """時短スタッフが当直の日は「Name◎」、当直でない日は「Name(時短)」。

    通常スタッフの当直は従来どおり「Name ◎」のままであること。
    """
    data = pd.DataFrame(
        {
            "Name": ["A", "A", "B"],
            "日付": [1, 2, 1],
            "専属業務": ["調剤室", "調剤室", "4階"],
            "兼務業務": ["", "", ""],
            "当直": ["当直担当", "なし", "当直相方"],
        }
    )
    staff_info = pd.DataFrame(
        {"時短": [True, False], "表示名": [None, None]}, index=["A", "B"]
    )
    sheet = _weekly_sheet(tmp_path, data, staff_info)
    dispensing_row = "調剤室\n（月-木6名監査含）\n（金は隔週で6名/AM6名PM5名）\n（土AM7名PM6名監査含）"
    assert sheet.loc[dispensing_row, "6月1日（月）"] == "A◎"
    assert sheet.loc[dispensing_row, "6月2日（火）"] == "A(時短)"
    assert sheet.loc["4階\n月5名、火～土4名", "6月1日（月）"] == "B ◎"
