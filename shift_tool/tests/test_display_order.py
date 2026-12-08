"""スタッフ条件「表示順」によるmode2の並び替えのテスト（#181）。

並び規則:
1. 表示順がある人は表示順の昇順
2. 表示順がない人は、その後ろに同期変数の降順（空欄は最後）
3. それも同じなら元の並びを保つ
"""

import pandas as pd

from create_calender import (
    _sort_staff_names_for_mode2,
    _sort_weekly_names_by_display_order,
)
from staff_conditions.staff_conditions_json import COLUMNS


def _staff(rows):
    """{Name: (表示順, 同期変数)} からスタッフ条件の表を作る。"""
    return pd.DataFrame(
        [
            {"表示名": None, "表示順": order, "同期変数": sync}
            for order, sync in rows.values()
        ],
        index=list(rows),
    )


def test_display_order_column_is_optional_int():
    """「表示順」が任意の整数列として定義されていること。"""
    column = next(c for c in COLUMNS if c["name"] == "表示順")
    assert column["type"] == "int"
    assert column["optional"] is True


def test_monthly_sort_prefers_display_order_then_sync():
    """表示順が優先され、未設定の人は同期変数の降順で後ろに並ぶこと。"""
    staff = _staff(
        {
            "Name1": (2, 99),    # 表示順2
            "Name2": (1, 1),     # 表示順1（同期変数が小さくても先）
            "Name3": (None, 50), # 未設定・同期変数50
            "Name4": (None, 80), # 未設定・同期変数80（Name3より先）
            "Name5": (None, None),  # どちらも無しは最後
        }
    )
    names = ["Name1", "Name2", "Name3", "Name4", "Name5"]
    assert _sort_staff_names_for_mode2(names, staff) == [
        "Name2",
        "Name1",
        "Name4",
        "Name3",
        "Name5",
    ]


def test_monthly_sort_without_display_order_matches_sync_order():
    """表示順が全員未設定なら、従来の同期変数順と同じになること。"""
    staff = _staff(
        {
            "Name1": (None, 10),
            "Name2": (None, 30),
            "Name3": (None, 20),
        }
    )
    assert _sort_staff_names_for_mode2(
        ["Name1", "Name2", "Name3"], staff
    ) == ["Name2", "Name3", "Name1"]


def test_weekly_cell_names_are_sorted():
    """週間表のセル内の名前が、装飾付きでも表示順に並ぶこと。"""
    staff = _staff(
        {
            "Name1": (2, None),
            "Name2": (1, None),
            "Name3": (None, 10),
        }
    )
    week = pd.DataFrame(
        {"12月7日（月）": ["Name1\nName3\nName2(時短)"]},
        index=["調剤室"],
    )
    result = _sort_weekly_names_by_display_order(week, staff)
    assert result.loc["調剤室", "12月7日（月）"] == "Name2(時短)\nName1\nName3"


def test_weekly_sort_uses_display_name_lookup():
    """表示名で表示されている名前も、スタッフ条件を引いて並べ替えること。"""
    staff = pd.DataFrame(
        [
            {"表示名": "表示A", "表示順": 2, "同期変数": None},
            {"表示名": "表示B", "表示順": 1, "同期変数": None},
        ],
        index=["Name1", "Name2"],
    )
    week = pd.DataFrame(
        {"12月7日（月）": ["表示A\n表示B"]},
        index=["調剤室"],
    )
    result = _sort_weekly_names_by_display_order(week, staff)
    assert result.loc["調剤室", "12月7日（月）"] == "表示B\n表示A"
