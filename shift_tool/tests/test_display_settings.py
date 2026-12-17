"""表示設定（#373・#377・#378・#379）のテスト。"""

import pandas as pd

from config.display_settings import (
    DEFAULT_SETTINGS,
    load_display_settings,
    save_display_settings,
)
from create_calender import (
    _sort_staff_names_for_display,
    _sort_staff_names_for_mode2,
)


def test_load_defaults_when_no_file(tmp_path):
    """設定ファイルが無ければ既定値（今までの固定値）になる。"""
    settings = load_display_settings(tmp_path / "none.json")
    assert settings == DEFAULT_SETTINGS


def test_save_and_load_round_trip(tmp_path):
    path = tmp_path / "display_settings.json"
    save_display_settings(
        {"sync_descending": False, "hidden_sections": ["薬審"]}, path
    )
    settings = load_display_settings(path)
    assert settings["sync_descending"] is False
    assert settings["hidden_sections"] == ["薬審"]
    # 触っていない項目は既定値のまま
    assert settings["floor_order"] == DEFAULT_SETTINGS["floor_order"]


def _staff():
    return pd.DataFrame(
        [
            {"Name": "A", "Floor": "3", "主任以上": False,
             "同期変数": 20, "表示順": 10},
            {"Name": "B", "Floor": "外来", "主任以上": False,
             "同期変数": 5, "表示順": 30},
            {"Name": "C", "Floor": "3", "主任以上": False,
             "同期変数": 9, "表示順": 20},
        ]
    ).set_index("Name")


def test_floor_order_setting_changes_mode1_order():
    """Floor順番を変えるとmode1の並びが変わる（#377）。"""
    settings = dict(DEFAULT_SETTINGS)
    settings["floor_order"] = ["外来", "3"]
    assert _sort_staff_names_for_display(
        ["A", "B", "C"], _staff(), settings
    ) == ["B", "A", "C"]


def test_sync_and_display_order_direction_settings():
    """同期変数・表示順の向き設定が並びに反映される（#378・#379）。"""
    settings = dict(DEFAULT_SETTINGS)
    settings["display_order_ascending"] = False
    # 表示順の降順: B(30) → C(20) → A(10)
    assert _sort_staff_names_for_mode2(
        ["A", "B", "C"], _staff(), settings
    ) == ["B", "C", "A"]

    staff = _staff()
    staff["表示順"] = None
    settings = dict(DEFAULT_SETTINGS)
    settings["sync_descending"] = False
    # 同期変数の昇順: B(5) → C(9) → A(20)
    assert _sort_staff_names_for_mode2(
        ["A", "B", "C"], staff, settings
    ) == ["B", "C", "A"]
