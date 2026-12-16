"""mode1書き出し時のスタッフ並び順（#244）のテスト。"""
import pandas as pd

from create_calender import _sort_staff_names_for_display


def _staff(rows):
    return pd.DataFrame(rows).set_index("Name")


def test_floor_group_order():
    """Floorグループ順: 部長 → 化療 → 課長 → DI → 1-2 → 3 → 4 → 5 → 調剤 → 外来。"""
    staff = _staff([
        {"Name": "外来A", "Floor": 9, "主任以上": False, "同期変数": 3},
        {"Name": "調剤A", "Floor": 8, "主任以上": False, "同期変数": 3},
        {"Name": "部長A", "Floor": 10, "主任以上": True, "同期変数": 3},
        {"Name": "化療A", "Floor": 6, "主任以上": False, "同期変数": 3},
        {"Name": "課長A", "Floor": 13, "主任以上": True, "同期変数": 3},
        {"Name": "DI A", "Floor": 2, "主任以上": False, "同期変数": 3},
        {"Name": "病棟A", "Floor": 1, "主任以上": False, "同期変数": 3},
    ])
    names = list(staff.index)
    assert _sort_staff_names_for_display(names, staff) == [
        "部長A", "化療A", "課長A", "DI A", "病棟A", "調剤A", "外来A",
    ]


def test_senior_first_then_sync_desc_within_group():
    """グループ内は主任以上が先頭、次いで同期変数の降順、空欄は最後。"""
    staff = _staff([
        {"Name": "若手", "Floor": 8, "主任以上": False, "同期変数": 1},
        {"Name": "主任", "Floor": 8, "主任以上": True, "同期変数": 0},
        {"Name": "中堅", "Floor": 8, "主任以上": False, "同期変数": 5},
        {"Name": "未設定", "Floor": 8, "主任以上": False, "同期変数": None},
    ])
    names = list(staff.index)
    assert _sort_staff_names_for_display(names, staff) == [
        "主任", "中堅", "若手", "未設定",
    ]


def test_floor_label_strings_and_unknown_names():
    """Floorが文字列ラベルでも判定し、staffに無い名前は落とさず最後に付ける。"""
    staff = _staff([
        {"Name": "外来B", "Floor": "外来", "主任以上": False, "同期変数": 2},
        {"Name": "部長B", "Floor": "部長", "主任以上": True, "同期変数": 2},
    ])
    names = ["外来B", "不明", "部長B"]
    assert _sort_staff_names_for_display(names, staff) == [
        "部長B", "外来B", "不明",
    ]


def test_unlisted_floor_goes_after_listed_groups():
    """グループ順に無いFloor（入退院センターなど）は、対象グループの後ろ。"""
    staff = _staff([
        {"Name": "入退院", "Floor": 11, "主任以上": False, "同期変数": 9},
        {"Name": "外来C", "Floor": 9, "主任以上": False, "同期変数": 1},
    ])
    names = list(staff.index)
    assert _sort_staff_names_for_display(names, staff) == ["外来C", "入退院"]


def test_display_order_prioritized_within_floor_group():
    """グループ内では表示順の昇順が主任・同期変数より優先される（#369）。"""
    staff = _staff([
        {"Name": "主任", "Floor": 8, "主任以上": True,
         "同期変数": 9, "表示順": None},
        {"Name": "表示順20", "Floor": 8, "主任以上": False,
         "同期変数": 1, "表示順": 20},
        {"Name": "表示順10", "Floor": 8, "主任以上": False,
         "同期変数": 0, "表示順": 10},
        {"Name": "外来", "Floor": 9, "主任以上": False,
         "同期変数": 9, "表示順": 1},
    ])
    names = list(staff.index)
    # 調剤グループ内は表示順10→20→未設定の主任。
    # 外来は表示順1でもグループ順で調剤の後ろのまま。
    assert _sort_staff_names_for_display(names, staff) == [
        "表示順10", "表示順20", "主任", "外来",
    ]
