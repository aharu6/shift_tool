import json

import pandas as pd
import pytest

from staff_conditions.convert_staff_conditions import (
    create_staff_conditions_json,
    create_staff_conditions_json_all_months,
    find_all_staff_conditions_xlsx,
    find_latest_staff_conditions_xlsx,
    staff_dataframe_to_records,
)
from staff_conditions.staff_conditions_json import (
    COLUMN_NAMES,
    dummy_staff_list,
    load_staff_conditions,
    normalize_name,
    save_staff_conditions,
    validate_staff_list,
)


def test_normalize_name_unifies_spaces():
    assert normalize_name("山田 太郎") == "山田　太郎"
    assert normalize_name("　山田　　太郎　") == "山田　太郎"


def test_validate_detects_duplicate_after_normalization():
    staff = dummy_staff_list()
    duplicate = dict(staff[0])
    duplicate["Name"] = "山田 太郎"  # 半角スペース版
    with pytest.raises(ValueError, match="重複"):
        validate_staff_list(staff + [duplicate])


def test_save_and_load_round_trip(tmp_path):
    path = tmp_path / "staff_conditions.json"
    save_staff_conditions(path, dummy_staff_list())
    assert load_staff_conditions(path) == dummy_staff_list()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["version"] == 3
    assert len(data["staff"]) == 3


def test_load_migrates_version2_dropping_ri(tmp_path):
    """バージョン2のファイルは、廃止したRI列を取り除いて読める（#321）。"""
    staff_v2 = []
    for record in dummy_staff_list():
        old = dict(record)
        old["RI"] = True
        staff_v2.append(old)
    path = tmp_path / "staff_conditions.json"
    path.write_text(
        json.dumps({"version": 2, "staff": staff_v2}, ensure_ascii=False),
        encoding="utf-8",
    )
    loaded = load_staff_conditions(path)
    assert loaded == dummy_staff_list()
    assert all("RI" not in record for record in loaded)


def test_columns_have_no_ri():
    """RI列は廃止され、列定義に含まれない（#321）。"""
    assert "RI" not in COLUMN_NAMES
    assert "RI優先度" in COLUMN_NAMES


def test_load_rejects_unknown_version(tmp_path):
    path = tmp_path / "staff_conditions.json"
    path.write_text('{"version": 99, "staff": []}', encoding="utf-8")
    with pytest.raises(ValueError, match="バージョン"):
        load_staff_conditions(path)


def test_validate_allows_same_name_in_different_months():
    """同じ名前でも年月が違えば別レコードとして許す（全月を1ファイル管理）。

    ダミーの山田（2026-12）にもう1件、2027-01 の山田を足しても
    重複エラーにならないことを確認する。
    """
    staff = dummy_staff_list()
    next_month = dict(staff[0])
    next_month["年月"] = "2027-01"
    validate_staff_list(staff + [next_month])


def test_validate_rejects_same_name_in_same_month():
    """同じ名前・同じ年月の組み合わせは従来どおり重複として検出する。"""
    staff = dummy_staff_list()
    duplicate = dict(staff[0])
    duplicate["表示名"] = "ヤマダ"  # 年月も名前も同じ（表示名だけ違う）
    with pytest.raises(ValueError, match="重複"):
        validate_staff_list(staff + [duplicate])


def test_validate_rejects_bad_year_month_format():
    """年月が "2026-12" の書式でないレコードはエラーにする。"""
    staff = dummy_staff_list()
    staff[0]["年月"] = "2026/12"
    with pytest.raises(ValueError, match="年月"):
        validate_staff_list(staff)
    staff[0]["年月"] = "2026-13"
    with pytest.raises(ValueError, match="年月"):
        validate_staff_list(staff)


def test_load_migrates_version1_file(tmp_path):
    """バージョン1（年月列が無い）のファイルは、年月=None で移行して読む。"""
    staff_v1 = [
        {key: value for key, value in record.items() if key != "年月"}
        for record in dummy_staff_list()
    ]
    path = tmp_path / "staff_conditions.json"
    path.write_text(
        json.dumps(
            {"version": 1, "staff": staff_v1}, ensure_ascii=False
        ),
        encoding="utf-8",
    )
    loaded = load_staff_conditions(path)
    assert len(loaded) == 3
    assert all(record["年月"] is None for record in loaded)
    assert list(loaded[0].keys()) == COLUMN_NAMES


def _write_staff_xlsx(folder, filename, frame, header_row=0):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / filename
    with pd.ExcelWriter(path) as writer:
        frame.to_excel(
            writer, sheet_name="member_list", index=False, startrow=header_row
        )
    return path


def test_find_latest_picks_newest_month(tmp_path):
    frame = pd.DataFrame({"Name": ["A"], "Floor": ["調剤"]})
    _write_staff_xlsx(tmp_path, "スタッフ条件_2025_12.xlsx", frame)
    latest = _write_staff_xlsx(tmp_path, "スタッフ条件_2026_12.xlsx", frame)
    _write_staff_xlsx(tmp_path, "希望リスト_2027_01.xlsx", frame)
    assert find_latest_staff_conditions_xlsx(tmp_path) == latest


def test_find_latest_returns_none_without_candidates(tmp_path):
    assert find_latest_staff_conditions_xlsx(tmp_path) is None


def test_dataframe_to_records_fills_missing_and_converts_types():
    frame = pd.DataFrame(
        {
            "Name": ["山田 太郎"],
            "当直": [True],
            "同期変数": [29.0],
            "Floor": ["調剤"],
        }
    )
    (record,) = staff_dataframe_to_records(frame)
    assert record["Name"] == "山田　太郎"  # 正規化される
    assert record["同期変数"] == 29
    assert record["当直"] is True
    assert record["休職"] is False  # bool列の空欄は False
    assert record["表示名"] is None  # 無い列は None で補完
    assert record["年月"] is None  # 年月を指定しなければ未設定
    assert list(record.keys()) == COLUMN_NAMES


def test_dataframe_to_records_sets_year_month():
    """year_month を渡すと、全レコードの年月がその月に設定される。"""
    frame = pd.DataFrame(
        {"Name": ["山田　太郎"], "Floor": ["調剤"]}
    )
    (record,) = staff_dataframe_to_records(frame, year_month=(2026, 12))
    assert record["年月"] == "2026-12"


def test_create_from_xlsx(tmp_path):
    frame = pd.DataFrame(
        {
            "Name": ["山田　太郎", "佐藤　花子"],
            "当直": [True, False],
            "休職": [False, False],
            "Sex": ["M", "F"],
            "Floor": ["調剤", "化療"],
            "主任以上": [False, True],
            "日曜出勤": [True, True],
        }
    )
    _write_staff_xlsx(tmp_path, "スタッフ条件_2026_12.xlsx", frame, header_row=1)
    output = tmp_path / "staff_conditions.json"
    _, source_name, count, created = create_staff_conditions_json(
        tmp_path, output
    )
    assert source_name == "スタッフ条件_2026_12.xlsx"
    assert count == 2
    assert created is True
    records = load_staff_conditions(output)
    assert len(records) == 2
    # ファイル名の年月がレコードの年月に設定される。
    assert all(record["年月"] == "2026-12" for record in records)


def test_create_empty_when_no_xlsx(tmp_path):
    output = tmp_path / "staff_conditions.json"
    _, source_name, count, created = create_staff_conditions_json(
        tmp_path, output
    )
    assert source_name is None
    assert count == 0
    assert created is True
    data = json.loads(output.read_text(encoding="utf-8"))
    assert data["columns"] == COLUMN_NAMES
    assert data["staff"] == []


def test_create_skips_regeneration_when_json_is_newer(tmp_path):
    """既存JSONの方が xlsx より新しければ、再作成せず既存を守る。

    Webアプリで編集した JSON が、main.py 起動時の再作成で
    上書きされないことの確認（再作成ポリシー）。
    """
    frame = pd.DataFrame(
        {
            "Name": ["山田　太郎"],
            "当直": [True],
            "休職": [False],
            "Sex": ["M"],
            "Floor": ["調剤"],
            "主任以上": [False],
        }
    )
    _write_staff_xlsx(tmp_path, "スタッフ条件_2026_12.xlsx", frame)
    output = tmp_path / "staff_conditions.json"
    create_staff_conditions_json(tmp_path, output)

    # アプリ側で編集した想定: 1名追加して保存し直す（JSONが新しくなる）。
    records = load_staff_conditions(output)
    added = dict(records[0])
    added["Name"] = "佐藤　花子"
    added["Sex"] = "F"
    save_staff_conditions(output, records + [added])

    _, source_name, count, created = create_staff_conditions_json(
        tmp_path, output
    )
    assert created is False
    assert count == 2
    names = [r["Name"] for r in load_staff_conditions(output)]
    assert names == ["山田　太郎", "佐藤　花子"]  # 追加した人が残っている


def test_find_all_groups_by_month(tmp_path):
    """年月ごとに1ファイルへまとめ、年月不明は別枠で返す。"""
    frame = pd.DataFrame({"Name": ["A"], "Floor": ["調剤"]})
    _write_staff_xlsx(tmp_path, "スタッフ条件_2026_11.xlsx", frame)
    _write_staff_xlsx(tmp_path, "スタッフ条件_2026_12.xlsx", frame)
    _write_staff_xlsx(tmp_path, "スタッフ条件.xlsx", frame)
    by_month, undated = find_all_staff_conditions_xlsx(tmp_path)
    assert sorted(by_month) == [(2026, 11), (2026, 12)]
    assert [path.name for path in undated] == ["スタッフ条件.xlsx"]


def test_create_all_months_merges_into_one_json(tmp_path):
    """全月取り込み: 月ごとのファイルが1つのJSONにまとまる。

    同じスタッフが複数月に登場しても（名前＋年月の組み合わせが
    違えば）重複エラーにならず、各レコードに年月が付く。
    """
    frame = pd.DataFrame(
        {
            "Name": ["山田　太郎", "佐藤　花子"],
            "当直": [True, False],
            "休職": [False, False],
            "Sex": ["M", "F"],
            "Floor": ["調剤", "化療"],
            "主任以上": [False, True],
        }
    )
    _write_staff_xlsx(tmp_path, "スタッフ条件_2026_11.xlsx", frame)
    _write_staff_xlsx(tmp_path, "スタッフ条件_2026_12.xlsx", frame)
    _write_staff_xlsx(tmp_path, "スタッフ条件_最新.xlsx", frame)
    output = tmp_path / "staff_conditions.json"
    _, imported, skipped = create_staff_conditions_json_all_months(
        tmp_path, output
    )
    assert imported == [
        ("2026-11", "スタッフ条件_2026_11.xlsx", 2),
        ("2026-12", "スタッフ条件_2026_12.xlsx", 2),
    ]
    assert skipped == ["スタッフ条件_最新.xlsx"]
    records = load_staff_conditions(output)
    assert len(records) == 4
    assert [r["年月"] for r in records] == [
        "2026-11", "2026-11", "2026-12", "2026-12",
    ]


def test_create_all_months_writes_nothing_without_candidates(tmp_path):
    """候補が無い場合はファイルを作らない（アプリが見本表示に進める）。"""
    output = tmp_path / "staff_conditions.json"
    _, imported, skipped = create_staff_conditions_json_all_months(
        tmp_path, output
    )
    assert imported == []
    assert skipped == []
    assert not output.exists()


def test_create_all_months_skips_unreadable_file(tmp_path):
    """読み込みに失敗したファイルは読み飛ばし、ファイルは作らない。"""
    broken = tmp_path / "スタッフ条件_2026_12.xlsx"
    broken.write_bytes(b"this is not an xlsx file")
    output = tmp_path / "staff_conditions.json"
    _, imported, skipped = create_staff_conditions_json_all_months(
        tmp_path, output
    )
    assert imported == []
    assert skipped == ["スタッフ条件_2026_12.xlsx"]
    assert not output.exists()


# --- 翌月レコードの自動作成（#231） ---

from datetime import date

from staff_conditions.staff_conditions_json import ensure_next_month_records


def _records(*months):
    """指定した年月のレコードを1名ずつ持つリストを作る。"""
    return [
        {"年月": month, "Name": f"スタッフ{index}"}
        for index, month in enumerate(months)
    ]


def test_next_month_not_created_before_12th():
    """11日までは翌月分を作成しない。"""
    records = _records("2026-12")
    result, created = ensure_next_month_records(records, date(2026, 12, 11))
    assert created is None
    assert result == records


def test_next_month_created_on_12th_from_current_month():
    """12日以降は今月分をコピーして翌月分を作る。"""
    records = _records("2026-12", "2026-12")
    result, created = ensure_next_month_records(records, date(2026, 12, 12))
    assert created == {
        "source": "2026-12", "created": "2027-01", "count": 2,
        "sync_increment": 0,
    }
    january = [r for r in result if r["年月"] == "2027-01"]
    assert [r["Name"] for r in january] == ["スタッフ0", "スタッフ1"]
    # 入力のリスト自体は変更しない
    assert records == _records("2026-12", "2026-12")


def test_next_month_not_created_when_already_exists():
    """翌月分が1件でもあれば作成しない（編集済みの内容を守る）。"""
    records = _records("2026-12", "2027-01")
    result, created = ensure_next_month_records(records, date(2026, 12, 20))
    assert created is None
    assert result == records


def test_next_month_falls_back_to_latest_month():
    """今月分が無ければ、いちばん新しい月をコピー元にする。"""
    records = _records("2026-10", "2026-11")
    result, created = ensure_next_month_records(records, date(2026, 12, 15))
    assert created == {
        "source": "2026-11", "created": "2027-01", "count": 1,
        "sync_increment": 0,
    }
    assert result[-1] == {"年月": "2027-01", "Name": "スタッフ1"}


def test_next_month_not_created_without_dated_records():
    """年月の設定されたレコードが無ければ作成しない。"""
    records = [{"年月": None, "Name": "スタッフ0"}]
    result, created = ensure_next_month_records(records, date(2026, 12, 15))
    assert created is None
    assert result == records


def test_sync_variable_incremented_for_april():
    """3月分から4月分を作るとき、同期変数が+1される（#240）。"""
    records = [
        {"年月": "2027-03", "Name": "スタッフ0", "同期変数": 2},
        {"年月": "2027-03", "Name": "スタッフ1", "同期変数": 0},
        {"年月": "2027-03", "Name": "スタッフ2", "同期変数": None},
    ]
    result, created = ensure_next_month_records(records, date(2027, 3, 12))
    assert created["created"] == "2027-04"
    assert created["sync_increment"] == 1
    april = [r for r in result if r["年月"] == "2027-04"]
    assert [r["同期変数"] for r in april] == [3, 1, None]
    # コピー元の3月分は変わらない
    assert [r["同期変数"] for r in records] == [2, 0, None]


def test_sync_variable_not_incremented_within_fiscal_year():
    """年度内のコピー（4月分から5月分）では同期変数を変えない。"""
    records = [{"年月": "2027-04", "Name": "スタッフ0", "同期変数": 3}]
    result, created = ensure_next_month_records(records, date(2027, 4, 12))
    assert created["sync_increment"] == 0
    assert result[-1]["同期変数"] == 3


def test_sync_variable_incremented_when_april_was_skipped():
    """3月に起動せず4月分が無いまま5月分を3月分から作っても+1される。"""
    records = [{"年月": "2027-03", "Name": "スタッフ0", "同期変数": 2}]
    result, created = ensure_next_month_records(records, date(2027, 4, 12))
    assert created["created"] == "2027-05"
    assert created["sync_increment"] == 1
    assert result[-1]["同期変数"] == 3


# --- Excel年月表記揺れと既存JSONへの追記（#232） ---

from staff_conditions.convert_staff_conditions import (
    append_missing_months_from_xlsx,
    parse_year_month_text,
)


@pytest.mark.parametrize("text,expected", [
    ("スタッフ条件_2026_12", (2026, 12)),
    ("スタッフ条件_２０２６年１２月", (2026, 12)),
    ("スタッフ条件202612", (2026, 12)),
    ("スタッフ条件_26年12月", (2026, 12)),
    ("スタッフ条件_令和8年12月", (2026, 12)),
    ("スタッフ条件_R8.12", (2026, 12)),
    ("スタッフ条件_平成31年4月", (2019, 4)),
    ("スタッフ条件_2026_13", None),
    ("スタッフ条件_最新", None),
])
def test_parse_year_month_text_variants(text, expected):
    """年月表記の揺れ（全角・2桁年・和暦・区切りなし）を読める。"""
    assert parse_year_month_text(text) == expected


def test_append_missing_months_only_adds_new_months(tmp_path):
    """既存JSONにある月は上書きせず、無い月だけ追記する。"""
    frame = pd.DataFrame(
        {"Name": ["山田　太郎"], "Floor": ["調剤"], "Sex": ["M"]}
    )
    _write_staff_xlsx(tmp_path, "スタッフ条件_2026_11.xlsx", frame)
    _write_staff_xlsx(tmp_path, "スタッフ条件_令和8年12月.xlsx", frame)
    output = tmp_path / "staff_conditions.json"
    existing = staff_dataframe_to_records(frame, year_month=(2026, 12))
    existing[0]["Floor"] = "化療"  # アプリで編集済みの想定
    save_staff_conditions(output, existing)

    _, imported, _ = append_missing_months_from_xlsx(tmp_path, output)

    assert imported == [("2026-11", "スタッフ条件_2026_11.xlsx", 1)]
    records = load_staff_conditions(output)
    assert [r["年月"] for r in records] == ["2026-12", "2026-11"]
    december = [r for r in records if r["年月"] == "2026-12"][0]
    assert december["Floor"] == "化療"
