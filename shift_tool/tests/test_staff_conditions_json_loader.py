"""スタッフ条件 JSON ローダ（#152 最適化接続）のテスト。

optimizer/method/staff_conditions.py の read_staff_conditions が、
JSON ファイルを選んだときに「対象月のレコードだけ」を
「xlsx 読み込みと同じ形の DataFrame」で返すことを確認する。

月の選び方は 2026-12-02 の決定どおり:
- 対象月のレコードだけを使う
- 年月未設定（None）や他月のレコードは使わない
- 対象月のレコードが無い場合は空の DataFrame（列だけある）を返し、
  スタッフ不在は後段の突合チェックでエラーとして表面化させる
"""
import pandas as pd
import pytest

from optimizer.method.staff_conditions import read_staff_conditions
from staff_conditions.staff_conditions_json import (
    COLUMN_NAMES,
    dummy_staff_list,
    save_staff_conditions,
)

EXPECTED_COLUMNS = [name for name in COLUMN_NAMES if name != "年月"]


@pytest.fixture()
def staff_json(tmp_path):
    """ダミーデータ（2026-12: 山田・佐藤、2027-01: 鈴木）の JSON。"""
    path = tmp_path / "staff_conditions.json"
    save_staff_conditions(path, dummy_staff_list())
    return path


def test_selects_only_target_month(staff_json):
    """対象月（2026-12）のレコードだけが返る。"""
    frame = read_staff_conditions(staff_json, 2026, 12)
    assert list(frame["Name"]) == ["山田　太郎", "佐藤　花子"]


def test_selects_other_month(staff_json):
    """別の月（2027-01）を指定すれば、その月のレコードが返る。"""
    frame = read_staff_conditions(staff_json, 2027, 1)
    assert list(frame["Name"]) == ["鈴木　一郎"]


def test_columns_match_xlsx_shape(staff_json):
    """列は年月を除いた定義順で、Name 列を含む（xlsx と同じ形）。"""
    frame = read_staff_conditions(staff_json, 2026, 12)
    assert list(frame.columns) == EXPECTED_COLUMNS


def test_values_keep_types(staff_json):
    """JSON の型が保持される（bool は bool のまま返る）。"""
    frame = read_staff_conditions(staff_json, 2026, 12)
    row = frame.set_index("Name").loc["佐藤　花子"]
    assert bool(row["当直"]) is True
    assert bool(row["休職"]) is False
    assert row["Floor"] == "化療"


def test_month_without_records_returns_empty_frame(staff_json):
    """レコードの無い月は、列だけを持つ空の DataFrame を返す。"""
    frame = read_staff_conditions(staff_json, 2027, 2)
    assert len(frame) == 0
    assert list(frame.columns) == EXPECTED_COLUMNS


def test_year_month_required_for_json(staff_json):
    """JSON の読み込みには年月の指定が必須（未指定はエラー）。"""
    with pytest.raises(ValueError):
        read_staff_conditions(staff_json)
    with pytest.raises(ValueError):
        read_staff_conditions(staff_json, 2026)


def test_unset_year_month_records_are_not_used(tmp_path):
    """年月未設定（None）のレコードは、どの月でも使われない。"""
    records = dummy_staff_list()
    for record in records:
        record["年月"] = None
    path = tmp_path / "staff_conditions.json"
    save_staff_conditions(path, records)
    frame = read_staff_conditions(path, 2026, 12)
    assert len(frame) == 0
