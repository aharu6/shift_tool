"""旧姓→現姓の対応（#130・#70）のテスト。

結婚などで名字が変わったスタッフについて、スタッフ条件の「旧姓」列を
使って、過去シフトの集計・照合で同一人物として扱うことを確認する。
"""

import pandas as pd

from get_previous_data import GetPreviousData
from optimizer.method.staff_name_matching import (
    build_former_name_map,
    map_former_name,
)
from staff_conditions.staff_conditions_json import COLUMN_NAMES


def _staff_df():
    return pd.DataFrame(
        {
            "Name": ["毛塚 未麻", "相澤 春香", "田島 佳奈"],
            "旧姓": ["蓮田 未麻", None, "田島 佳奈"],
        }
    )


def test_build_former_name_map_normalizes_and_skips_empty_and_same():
    former_map = build_former_name_map(_staff_df())
    # スペースを取り除いた正規化済みの対応だけが入る（同一・空は除く）
    assert former_map == {"蓮田未麻": "毛塚未麻"}


def test_build_former_name_map_without_column_returns_empty():
    assert build_former_name_map(pd.DataFrame({"Name": ["A"]})) == {}
    assert build_former_name_map(None) == {}


def test_map_former_name():
    former_map = {"蓮田未麻": "毛塚未麻"}
    assert map_former_name("蓮田未麻", former_map) == "毛塚未麻"
    assert map_former_name("相澤春香", former_map) == "相澤春香"
    assert map_former_name("蓮田未麻", None) == "蓮田未麻"
    assert map_former_name("蓮田未麻", {}) == "蓮田未麻"


def _shift_df(rows):
    return pd.DataFrame(rows, columns=["Name", "1", "2", "3"])


def test_sum_previous_shifts_unifies_former_and_current_names():
    """#130: 旧姓と現姓の当直回数が合算される。"""
    former_map = build_former_name_map(_staff_df())
    old = _shift_df([["蓮田 未麻", "◎", "", "◎"]])
    new = _shift_df([["毛塚 未麻", "◎", "", ""]])
    counts = GetPreviousData._sum_previous_month_shifts([old, new], former_map)
    assert counts == {"毛塚未麻": 3}


def test_count_two_oncall_months_unifies_names():
    """#130: 月2回だった月数も現姓に寄せて数える。"""
    former_map = build_former_name_map(_staff_df())
    old = _shift_df([["蓮田 未麻", "◎", "◎", ""]])
    counts = GetPreviousData._count_previous_months_with_two_oncalls(
        [old], former_map
    )
    assert counts == {"毛塚未麻": 1}


def test_count_oncall_by_staff_unifies_names():
    former_map = build_former_name_map(_staff_df())
    df = _shift_df([["蓮田 未麻", "◎", "◎", ""], ["毛塚 未麻", "◎", "", ""]])
    counts = GetPreviousData._count_oncall_by_staff(df, ["1", "2", "3"], former_map)
    assert counts == {"毛塚未麻": 3}


def test_cleaning_previous_month_shift_renames_former_names():
    """#70: 前月シフトの読み込み整形で旧姓が現姓に置き換わる。"""
    former_map = build_former_name_map(_staff_df())
    df = pd.DataFrame(
        {"Name": ["蓮田 未麻", "相澤 春香"], "1": ["出", "出"], "2": ["", ""]}
    )
    cleaned = GetPreviousData._cleaning_previous_month_shift(df, former_map)
    # 旧姓の行は現姓（正規化形）に置き換わり、それ以外は原表記のまま
    assert list(cleaned["Name"]) == ["毛塚未麻", "相澤 春香"]
    assert list(cleaned.index) == ["毛塚未麻", "相澤春香"]


def test_staff_conditions_schema_has_former_name_column():
    """スタッフ条件（JSONスキーマ）に旧姓列がある。"""
    assert "旧姓" in COLUMN_NAMES
    assert COLUMN_NAMES.index("旧姓") == COLUMN_NAMES.index("Name") + 1
