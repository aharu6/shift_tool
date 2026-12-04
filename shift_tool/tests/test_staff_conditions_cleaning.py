"""スタッフ条件の型クリーニング（#47）のテスト。

読み込み口（read_staff_conditions）で列ごとの型が COLUMNS の定義に
統一されることを確認する。Excel では同じ意味の値でも int / str /
float のどれで保存されるかが入力のされ方で変わるため、混在した
データを xlsx に書いて読み戻し、型が揃うことを検証する。
"""
import pandas as pd
import pytest

from optimizer.method.staff_conditions import (
    _clean_staff_conditions,
    read_staff_conditions,
)

# COLUMNS の定義に含まれる列だけを使った最小のスタッフ条件。
# 型が混在するように、あえて表記をばらけさせる:
#   同期変数: "0"（文字列） / 3.0（float） / 空白
#   緩和回診: "FALSE"（文字列） / 1.0（float） / 空白
#   Floor   : 3（数値） / "調剤"（文字列）
BASE_ROWS = [
    {
        "Name": "山田", "同期変数": "0", "当直": True, "休職": False,
        "Sex": "M", "Floor": 3, "主任以上": 1.0,
        "緩和回診": "FALSE", "RI優先度": "2",
    },
    {
        "Name": "佐藤", "同期変数": 3.0, "当直": 1, "休職": 0,
        "Sex": "F", "Floor": "調剤", "主任以上": 0.0,
        "緩和回診": 1.0, "RI優先度": 1.0,
    },
    {
        "Name": "鈴木", "同期変数": None, "当直": False, "休職": False,
        "Sex": "F", "Floor": "外来", "主任以上": None,
        "緩和回診": None, "RI優先度": None,
    },
]


def _cleaned(rows=None):
    return _clean_staff_conditions(pd.DataFrame(rows or BASE_ROWS))


def test_int_columns_unified():
    """int 列は "0" / 3.0 が int になり、空白は None のまま。"""
    df = _cleaned().set_index("Name")
    assert df.loc["山田", "同期変数"] == 0
    assert isinstance(df.loc["山田", "同期変数"], int)
    assert df.loc["佐藤", "同期変数"] == 3
    assert df.loc["鈴木", "同期変数"] is None
    assert df.loc["山田", "RI優先度"] == 2
    assert df.loc["佐藤", "RI優先度"] == 1


def test_bool_columns_unified_to_bool_dtype():
    """bool 列は "FALSE" / 1.0 が bool になり、空白は False。

    列の dtype 自体も bool になる（フラグ類を True/False で扱う）。
    """
    df = _cleaned().set_index("Name")
    for column in ("当直", "休職", "主任以上", "緩和回診"):
        assert df[column].dtype == bool, column
    assert df.loc["山田", "緩和回診"] == False  # "FALSE"
    assert df.loc["佐藤", "緩和回診"] == True  # 1.0
    assert df.loc["鈴木", "緩和回診"] == False  # 空白は False
    assert df.loc["佐藤", "当直"] == True  # 1
    assert df.loc["山田", "主任以上"] == True  # 1.0


def test_str_columns_unified():
    """str 列は数値の 3 が "3" になる。"""
    df = _cleaned().set_index("Name")
    assert df.loc["山田", "Floor"] == "3"
    assert df.loc["佐藤", "Floor"] == "調剤"


def test_full_width_digit_int():
    """int 列の全角数字（"３"）も半角の int になる。"""
    rows = [dict(BASE_ROWS[0], 同期変数="３")]
    df = _cleaned(rows).set_index("Name")
    assert df.loc["山田", "同期変数"] == 3


def test_invalid_int_raises():
    """int 列に変換できない値があればエラーで止まる。"""
    rows = [dict(BASE_ROWS[0], 同期変数="abc")]
    with pytest.raises(ValueError, match="同期変数"):
        _cleaned(rows)


def test_invalid_bool_raises():
    """bool 列に変換できない値があればエラーで止まる。"""
    rows = [dict(BASE_ROWS[0], 緩和回診="yes")]
    with pytest.raises(ValueError, match="緩和回診"):
        _cleaned(rows)


def test_read_staff_conditions_xlsx_cleans_types(tmp_path):
    """xlsx を読み込む経路でも型が統一される（入口の統合確認）。"""
    path = tmp_path / "staff.xlsx"
    with pd.ExcelWriter(path) as writer:
        pd.DataFrame(BASE_ROWS).to_excel(
            writer, sheet_name="member_list", index=False
        )
    df = read_staff_conditions(path).set_index("Name")
    assert df.loc["山田", "同期変数"] == 0
    assert df.loc["山田", "緩和回診"] == False
    assert df["緩和回診"].dtype == bool
    assert df.loc["山田", "Floor"] == "3"
