"""スタッフ条件編集アプリ（optimizer/mode4/app.py）の部品テスト。

画面（Streamlit）そのものではなく、画面から切り離せる処理
（セル値の型変換・編集内容の反映・絞り込み・並べ替え・保存前の
名前正規化）を検証する。画面全体の起動確認は、Streamlit の
AppTest を使ったスモークテストで行う。

編集アプリ本体のテストをここに置く理由:
    アプリの不具合で一番困るのは「絞り込み表示中に編集したら
    別の人のデータが書き換わった」という種類のもので、これは
    画面ではなく反映処理（apply_editor_changes）の正しさで決まる。
    そのため反映処理を画面から切り離して単体で検証できる形にし、
    ここで集中的に確認する。
"""

from pathlib import Path

import pytest

from optimizer.mode4.app import (
    apply_editor_changes,
    apply_preview_order,
    assign_display_order,
    build_column_config,
    floor_options,
    build_record,
    coerce_cell_value,
    filter_indices,
    month_options,
    prepare_records_for_save,
    preview_order,
    records_to_frame,
    sort_records,
)
from staff_conditions.staff_conditions_json import (
    COLUMN_NAMES,
    dummy_staff_list,
)

APP_PATH = (
    Path(__file__).resolve().parents[2] / "optimizer" / "mode4" / "app.py"
)


# ---------- coerce_cell_value（セル値の型変換） ----------


def test_coerce_empty_cells_become_none():
    """未入力の表れ方（None・NaN・空文字）はすべて None に統一される。"""
    assert coerce_cell_value("表示名", None) is None
    assert coerce_cell_value("同期変数", float("nan")) is None
    assert coerce_cell_value("Floor2", "") is None


def test_coerce_bool_and_str():
    assert coerce_cell_value("当直", True) is True
    assert coerce_cell_value("当直", 0) is False
    assert coerce_cell_value("Floor", "調剤") == "調剤"


def test_coerce_int_from_float_and_str():
    """pandas 経由で float（29.0）や文字列になった数値も整数に戻す。"""
    assert coerce_cell_value("同期変数", 29.0) == 29
    assert coerce_cell_value("RI優先度", "3") == 3
    assert coerce_cell_value("同期変数", 29) == 29


def test_coerce_int_rejects_fraction():
    """整数列に小数（1.5）が入っていたら、黙って切り捨てずエラーにする。"""
    with pytest.raises(ValueError, match="整数"):
        coerce_cell_value("同期変数", 1.5)


# ---------- build_record（追加行からレコードを作る） ----------


def test_build_record_fills_missing_columns_with_none():
    """追加行は触っていない列が欠けるため、None で埋めて列をそろえる。

    ただし bool 列は未チェック＝False として扱う（2026-12-09 修正）。
    """
    record = build_record({"Name": "高橋　五郎", "当直": True, "同期変数": 7.0})
    assert list(record.keys()) == COLUMN_NAMES
    assert record["Name"] == "高橋　五郎"
    assert record["当直"] is True
    assert record["同期変数"] == 7
    assert record["表示名"] is None
    assert record["休職"] is False
    assert record["主任以上"] is False


# ---------- apply_editor_changes（編集内容の反映） ----------


def test_apply_edit_delete_add_on_full_view():
    """全件表示でのセル編集・行削除・行追加が正しく反映される。"""
    records = dummy_staff_list()
    changes = {
        "edited_rows": {0: {"Floor": "外来"}},
        "deleted_rows": [1],
        "added_rows": [{"Name": "高橋　五郎", "Sex": "M", "Floor": "調剤"}],
    }
    result = apply_editor_changes(records, [0, 1, 2], changes)
    assert [r["Name"] for r in result] == ["山田　太郎", "鈴木　一郎", "高橋　五郎"]
    assert result[0]["Floor"] == "外来"
    # 元のレコード一覧は変更されていないこと。
    assert records[0]["Floor"] == "部長"
    assert len(records) == 3


def test_apply_edit_on_filtered_view_touches_only_shown_record():
    """絞り込み表示中の編集は、表示されている本人のレコードだけを変える。

    表示行番号（0始まり）と全体の行番号がずれるのが事故のもと
    なので、view_indices 経由で正しいレコードに届くことを確認する。
    """
    records = dummy_staff_list()
    changes = {"edited_rows": {0: {"当直": False}}, "deleted_rows": [], "added_rows": []}
    # 絞り込みで3番目（鈴木）だけが表示されている状態。
    result = apply_editor_changes(records, [2], changes)
    assert result[2]["当直"] is False
    assert result[0]["当直"] is False  # 山田は元々 False（変更されていない）
    assert result[1]["当直"] is True  # 佐藤は元のまま


def test_apply_delete_on_filtered_view():
    """絞り込み表示中の行削除は、表示されていた行だけを消す。"""
    records = dummy_staff_list()
    changes = {"edited_rows": {}, "deleted_rows": [1], "added_rows": []}
    # 1番目（山田）と3番目（鈴木）が表示され、その2行目（鈴木）を削除。
    result = apply_editor_changes(records, [0, 2], changes)
    assert [r["Name"] for r in result] == ["山田　太郎", "佐藤　花子"]


def test_apply_no_changes_returns_same_content():
    records = dummy_staff_list()
    changes = {"edited_rows": {}, "deleted_rows": [], "added_rows": []}
    result = apply_editor_changes(records, [0, 1, 2], changes)
    assert result == records


# ---------- filter_indices（絞り込み） ----------


def test_filter_by_keyword_matches_name_display_and_former():
    records = dummy_staff_list()
    assert filter_indices(records, "佐藤", "すべて") == [1]
    assert filter_indices(records, "鈴木", "すべて") == [2]
    assert filter_indices(records, "", "すべて") == [0, 1, 2]


def test_filter_by_floor_includes_sub_floors():
    """フロア絞り込みは Floor だけでなく Floor2・Floor3 も見る。

    ダミーデータでは調剤が、佐藤は Floor2、鈴木は Floor にある。
    """
    records = dummy_staff_list()
    assert filter_indices(records, "", "調剤") == [1, 2]
    assert filter_indices(records, "", "化療") == [1]


def test_filter_combines_keyword_and_floor():
    records = dummy_staff_list()
    assert filter_indices(records, "佐藤", "調剤") == [1]
    assert filter_indices(records, "佐藤", "部長") == []


# ---------- filter_indices（表示期間＝年月での絞り込み） ----------


def test_filter_by_month():
    """表示期間を選ぶと、その年月のレコードだけが表示対象になる。

    ダミーデータでは山田・佐藤が 2026-12、鈴木が 2027-01。
    """
    records = dummy_staff_list()
    assert filter_indices(records, "", "すべて", "2026-12") == [0, 1]
    assert filter_indices(records, "", "すべて", "2027-01") == [2]
    assert filter_indices(records, "", "すべて", "すべて") == [0, 1, 2]
    # 既定値（引数なし）は全月表示。
    assert filter_indices(records, "", "すべて") == [0, 1, 2]


def test_filter_by_month_unset():
    """年月の未設定レコードだけを表示する選択肢（"未設定"）も使える。"""
    records = dummy_staff_list()
    records[0]["年月"] = None
    assert filter_indices(records, "", "すべて", "未設定") == [0]
    assert filter_indices(records, "", "すべて", "2026-12") == [1]


def test_filter_combines_month_and_keyword():
    records = dummy_staff_list()
    assert filter_indices(records, "山田", "すべて", "2026-12") == [0]
    assert filter_indices(records, "山田", "すべて", "2027-01") == []


def test_month_options_lists_months_in_order():
    """選択肢は「すべて」→年月（新しい月が上）→「未設定」（あれば）の順。"""
    records = dummy_staff_list()
    assert month_options(records) == ["すべて", "2027-01", "2026-12"]
    records[0]["年月"] = None
    assert month_options(records) == [
        "すべて", "2027-01", "2026-12", "未設定",
    ]


# ---------- sort_records（並べ替え） ----------


def test_sort_records_puts_none_last_in_both_directions():
    """未設定（None）は昇順・降順どちらでも最後に残る。

    ダミーデータの同期変数は 山田=29, 佐藤=18, 鈴木=None。
    """
    records = dummy_staff_list()
    ascending = sort_records(records, "同期変数", True)
    assert [r["同期変数"] for r in ascending] == [18, 29, None]
    descending = sort_records(records, "同期変数", False)
    assert [r["同期変数"] for r in descending] == [29, 18, None]


def test_sort_records_by_name():
    records = dummy_staff_list()
    result = sort_records(records, "Name", True)
    assert [r["Name"] for r in result] == ["佐藤　花子", "山田　太郎", "鈴木　一郎"]


# ---------- prepare_records_for_save（保存前の正規化） ----------


def test_prepare_normalizes_name_only():
    """保存前に Name だけが正規化される（半角スペース→全角など）。

    元のレコードは変更しないこともあわせて確認する。
    """
    records = dummy_staff_list()
    records[0]["Name"] = "山田 太郎"  # 半角スペース
    prepared = prepare_records_for_save(records)
    assert prepared[0]["Name"] == "山田　太郎"
    assert records[0]["Name"] == "山田 太郎"


# ---------- 画面のスモークテスト ----------


def test_app_starts_and_shows_editor():
    """アプリが例外なく起動し、表が表示されることだけを確認する。

    読み込むJSONは、実データがあればそれ、無ければサンプルになる
    （どちらでも読み込みは読み取り専用で、保存は行わない）。
    """
    from streamlit.testing.v1 import AppTest

    app = AppTest.from_file(str(APP_PATH)).run()
    assert not app.exception
    assert len(app.data_editor) == 1


# ---------- records_to_frame（表示用 DataFrame の bool 列統一） ----------


def _frame_record(**overrides):
    """表示用フレーム確認のための最小レコードを作る。"""
    record = {name: None for name in COLUMN_NAMES}
    record.update({"Name": "山田", "年月": "2026-12"})
    record.update(overrides)
    return record


def test_records_to_frame_unifies_bool_columns():
    """bool 列は 1.0 / 0.0 / None / True が混ざっても bool 型になる。

    チェックボックス表示（CheckboxColumn）は列が bool 型でないと
    効かないため、表示用フレームでは必ず揃える。空白は False。
    """
    frame = records_to_frame(
        [
            _frame_record(緩和回診=1.0),
            _frame_record(緩和回診=0.0),
            _frame_record(緩和回診=None),
            _frame_record(緩和回診=True),
        ]
    )
    assert str(frame["緩和回診"].dtype) == "bool"
    assert frame["緩和回診"].tolist() == [True, False, False, True]


def test_records_to_frame_keeps_other_columns():
    """bool 列以外の列（int・str）は表示用変換の対象外。"""
    frame = records_to_frame([_frame_record(同期変数=3, Floor="調剤")])
    assert frame["同期変数"].tolist() == [3]
    assert frame["Floor"].tolist() == ["調剤"]


def test_records_to_frame_rejects_unknown_bool_value():
    """bool 列に変換できない値があれば黙って通さずエラーにする。"""
    with pytest.raises(ValueError):
        records_to_frame([_frame_record(緩和回診="yes")])


# ---------- filter_indices（フラグ・数値での複合絞り込み、#320） ----------


def test_filter_flag_columns_are_all_bool_columns():
    """絞り込み対象のフラグ列が、実在するbool列だけであることを確認する。

    RIはFloorで管理する仕様（#321）のため、フラグには含めない。
    """
    from optimizer.mode4.app import COLUMN_DEFS, FILTER_FLAG_COLUMNS

    assert len(FILTER_FLAG_COLUMNS) == 13
    for name in FILTER_FLAG_COLUMNS:
        assert COLUMN_DEFS[name]["type"] == "bool"
    assert "RI" not in FILTER_FLAG_COLUMNS


def test_filter_by_flags_uses_and():
    """フラグはAND条件: 選んだフラグすべてがオンの人だけが残る。

    ダミーデータでは、主任以上は山田・佐藤、日曜出勤は佐藤・鈴木、
    ポリファーマシーチームは佐藤のみ。
    """
    records = dummy_staff_list()
    assert filter_indices(records, "", "すべて", flags=["主任以上"]) == [0, 1]
    assert filter_indices(
        records, "", "すべて", flags=["主任以上", "日曜出勤"]
    ) == [1]
    assert filter_indices(
        records, "", "すべて", flags=["ポリファーマシーチーム"]
    ) == [1]
    # フラグ未選択なら絞らない
    assert filter_indices(records, "", "すべて", flags=[]) == [0, 1, 2]


def test_filter_by_sync_value():
    """同期変数は値の完全一致、未設定の選択もできる。

    ダミーデータでは同期変数は山田=29、佐藤=18、鈴木=未設定。
    """
    from optimizer.mode4.app import VALUE_UNSET

    records = dummy_staff_list()
    assert filter_indices(records, "", "すべて", sync_value=29) == [0]
    assert filter_indices(records, "", "すべて", sync_value=18) == [1]
    assert filter_indices(
        records, "", "すべて", sync_value=VALUE_UNSET
    ) == [2]


def test_filter_by_ri_priority_unset():
    """RI優先度も値・未設定で絞れる（ダミーは全員未設定）。"""
    from optimizer.mode4.app import VALUE_UNSET

    records = dummy_staff_list()
    assert filter_indices(
        records, "", "すべて", ri_priority=VALUE_UNSET
    ) == [0, 1, 2]
    assert filter_indices(records, "", "すべて", ri_priority=1) == []


def test_filter_combines_flags_and_values():
    """フラグ・数値・名前・フロアは組み合わせて使える。"""
    records = dummy_staff_list()
    assert filter_indices(
        records, "", "調剤", flags=["日曜出勤"], sync_value=18
    ) == [1]
    assert filter_indices(
        records, "佐藤", "すべて", flags=["主任以上"], sync_value=29
    ) == []


def test_value_options_lists_values_and_unset():
    """値の選択肢は「すべて＋値の昇順＋未設定（あれば）」になる。"""
    from optimizer.mode4.app import VALUE_ALL, VALUE_UNSET, value_options

    records = dummy_staff_list()
    assert value_options(records, "同期変数") == [
        VALUE_ALL, 18, 29, VALUE_UNSET,
    ]
    assert value_options(records, "RI優先度") == [VALUE_ALL, VALUE_UNSET]


# ---------- Floor列のドロップダウン化（#360） ----------


def test_floor_options_come_from_floor_mapping():
    """選択肢は FLOOR_MAPPING のキーそのままで、追加に自動追随する。"""
    from config.floor_mapping import FLOOR_MAPPING

    assert floor_options() == list(FLOOR_MAPPING)
    assert floor_options([]) == list(FLOOR_MAPPING)


def test_floor_options_keep_existing_variant_values():
    """既存レコードの表記ゆれは選択肢に残し、保存で消えないようにする。"""
    records = [{"Floor": "３階", "Floor2": None, "Floor3": "調剤室"}]
    options = floor_options(records)
    assert options[-2:] == ["３階", "調剤室"]
    # 正規の値は重複して増えない
    assert floor_options([{"Floor": "調剤"}]).count("調剤") == 1


def test_build_column_config_floor_columns_are_selectbox():
    """Floor系3列は選択式で、Floor2・Floor3は空欄（None）も選べる。"""
    config = build_column_config([{"Floor": "３階"}])
    for name in ("Floor", "Floor2", "Floor3"):
        column = config[name]
        assert column["type_config"]["type"] == "selectbox"
    floor_opts = config["Floor"]["type_config"]["options"]
    assert "調剤" in floor_opts and "３階" in floor_opts
    assert None not in floor_opts
    for name in ("Floor2", "Floor3"):
        assert config[name]["type_config"]["options"][0] is None


def test_sunday_column_help_explains_true_false():
    """日曜出勤列の案内でチェック有無とTrue/Falseの対応を示す（#354）。"""
    config = build_column_config([])
    help_text = config["日曜出勤"]["help"]
    assert "チェックがついていればTrue" in help_text
    assert "入っていなければFalse" in help_text


# ---------- 表示順の一括設定（#363） ----------


def _order_record(name, floor, senior=False, sync=None, month="2026-12"):
    """表示順一括設定テスト用の最小レコードを作る。"""
    return {
        "Name": name, "年月": month, "Floor": floor,
        "主任以上": senior, "同期変数": sync, "表示順": None,
    }


def test_assign_display_order_matches_mode1_rule():
    """Floorグループ順→主任優先→同期変数降順で10刻みに振る。"""
    records = [
        _order_record("一般・同期18", "3", sync=18),
        _order_record("主任・同期9", "3", senior=True, sync=9),
        _order_record("化療", "化療", sync=1),
        _order_record("部長", "部長", sync=29),
    ]
    result = assign_display_order(records, "2026-12")
    orders = {r["Name"]: r["表示順"] for r in result}
    assert orders == {
        "部長": 10, "化療": 20, "主任・同期9": 30, "一般・同期18": 40,
    }
    # 元のレコードは書き換えない
    assert all(r["表示順"] is None for r in records)


def test_assign_display_order_only_target_month():
    """表示中の年月だけが対象で、他月はそのまま。"""
    records = [
        _order_record("今月", "調剤", month="2026-12"),
        _order_record("来月", "調剤", month="2027-01"),
    ]
    result = assign_display_order(records, "2026-12")
    assert result[0]["表示順"] == 10
    assert result[1]["表示順"] is None


def test_assign_display_order_all_months_each():
    """「すべて」では年月ごとにそれぞれ10から振り直す。"""
    records = [
        _order_record("今月", "調剤", month="2026-12"),
        _order_record("来月", "調剤", month="2027-01"),
    ]
    result = assign_display_order(records, "すべて")
    assert [r["表示順"] for r in result] == [10, 10]


def test_preview_order_shows_mode1_and_mode2_orders():
    """プレビューはmode1とmode2の並びを順位ごとに返す（#371）。"""
    records = [
        {"Name": "一般・同期18", "年月": "2026-12", "Floor": "3",
         "主任以上": False, "同期変数": 18, "表示順": None},
        {"Name": "主任・同期9", "年月": "2026-12", "Floor": "3",
         "主任以上": True, "同期変数": 9, "表示順": None},
        {"Name": "外来・表示順1", "年月": "2026-12", "Floor": "外来",
         "主任以上": False, "同期変数": 30, "表示順": 1},
        {"Name": "別月", "年月": "2027-01", "Floor": "3",
         "主任以上": False, "同期変数": 99, "表示順": 1},
    ]
    frame = preview_order(records, "2026-12")
    # mode1: Floorグループ内は主任が先、外来は最後
    assert frame["mode1月間表の並び"].iloc[0].startswith("主任・同期9")
    assert frame["mode1月間表の並び"].iloc[2].startswith("外来・表示順1")
    # mode2: 表示順がある人が先頭
    assert frame["mode2月間表・週間表の並び"].iloc[0].startswith("外来・表示順1")
    assert list(frame["順位"]) == [1, 2, 3]


def test_apply_preview_order_renumbers_display_order():
    """決めた並びに合わせて表示順が10刻みで振り直される（#371）。"""
    records = [
        {"Name": "A", "年月": "2026-12", "表示順": 10},
        {"Name": "B", "年月": "2026-12", "表示順": 20},
        {"Name": "C", "年月": "2026-12", "表示順": 30},
        {"Name": "A", "年月": "2027-01", "表示順": 10},
    ]
    result = apply_preview_order(records, "2026-12", ["C", "A", "B"])
    assert [r["表示順"] for r in result] == [20, 30, 10, 10]
    # 元のレコードは書き換えない
    assert records[0]["表示順"] == 10
