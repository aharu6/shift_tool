r"""スタッフ条件 編集用Webアプリ（Streamlit）。

【このアプリの役割】
    スタッフ条件（staff_conditions.json）をブラウザ上の表で確認・編集するための
    ローカルWebアプリ。issue #152「スタッフ条件をローカルWebアプリで編集できる
    ようにする」の本体で、JSONを正式な保存形式として読み書きする。

【実装済みの機能】（#152 で求められた編集機能一式）
    - 表示期間（年月）の切り替え: JSON には全月分のレコードが入っており、
      画面上部の「表示期間」で対象の月を選んで表示・編集する
    - 初回起動時の Excel 取り込み: staff_conditions.json がまだ無い場合、
      読み込み用ファイル/スタッフ条件 フォルダにある過去の
      スタッフ条件.xlsx を可能な限りすべて読み込み、月ごとのレコードを
      作成する（ファイル名から年月が読めないものは取り込まない）
    - 表のセルを直接編集できる（型に合った入力欄: 真偽値はチェックボックス、
      数値は数値入力、Sex は M/F、Floor 系はフロア名の選択式）
    - 行の追加・削除（表の左端の操作から行える）
    - 列名を指定した並べ替え（未設定のセルは昇順・降順どちらでも最後に残る）
    - 名前（Name・表示名・旧姓）やフロアでの絞り込み表示。
      絞り込んだ状態でも編集でき、編集内容は全体の一覧へ正しく反映される
    - 保存: スタッフ名を正規化（NFC化・空白の統一・前後の空白除去）してから
      重複チェックを含む検証を通し、staff_conditions.json へ書き出す。
      検証で問題があれば保存せず、理由を画面に表示する

【編集の反映タイミングについて】
    表（データエディタ）での編集は、その場では内部の一覧へ取り込まず、
    次の操作（絞り込みの変更・並べ替え・保存・再読み込み）の直前に
    まとめて反映する。これは、絞り込み表示中の行番号と全体の行番号の
    対応を保ったまま、追加・削除・セル編集を正確に取り込むため。
    そのため、編集中にブラウザを閉じると未反映の編集は失われる。
    こまめに「ファイルに保存」を押すこと。

【残りの段階（未実装）】
    - 最適化（mode1/mode2）が JSON を直接読むための DataFrame 変換

【起動時の再作成について】
    main.py 起動時の xlsx→JSON 再作成は「xlsx の方が新しいときだけ」
    行われる（convert_staff_conditions.py 側で実装済み）ため、
    このアプリで編集した内容が main.py の起動で上書きされることはない。

【起動方法】リポジトリのルートで実行する
    （詳細は staff_conditions/requirements-app.txt）。
    .venv/bin/python -m streamlit run optimizer/mode4/app.py
    ※ Windows では .venv\Scripts\python.exe に読み替える。

【読み込むファイル】
    staff_conditions/ フォルダの staff_conditions.json（実データ）があればそれを、
    無ければ staff_conditions_sample.json（ダミー3名）を読み込む。
    保存は常に staff_conditions.json へ行う（サンプル表示中に保存すると、
    その内容で実データのファイルが作られる）。
    実データのJSONはGit管理対象外（.gitignore 済み）。
"""

import math
import sys
from pathlib import Path

import pandas as pd
import streamlit as st

# このファイルは optimizer/mode4/ にある。streamlit run では
# このファイルのあるフォルダが import の探索パスに入るため、
# リポジトリルートを明示的に追加して staff_conditions パッケージを
# import できるようにする。
REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from config.display_settings import (
    SECTION_CHOICES,
    load_display_settings,
    save_display_settings,
)
from config.floor_mapping import FLOOR_MAPPING
from staff_conditions.convert_staff_conditions import (
    DEFAULT_FOLDER as XLSX_FOLDER,
    append_missing_months_from_xlsx,
    create_staff_conditions_json_all_months,
)
from staff_conditions.staff_conditions_json import (
    COLUMNS,
    COLUMN_NAMES,
    MIN_RETENTION_MONTHS,
    ensure_next_month_records,
    load_retention_months,
    load_staff_conditions,
    normalize_name,
    prune_old_staff_records,
    save_retention_months,
    save_staff_conditions,
)

# 読み書き先のJSONは staff_conditions/ フォルダにある。
BASE_DIR = REPO_ROOT / "staff_conditions"
REAL_JSON_PATH = BASE_DIR / "staff_conditions.json"
SAMPLE_JSON_PATH = BASE_DIR / "staff_conditions_sample.json"

# 列名から列定義（型・任意かどうか）を引けるようにしておく。
COLUMN_DEFS = {column["name"]: column for column in COLUMNS}

# フロアでの絞り込みで見る列（主所属＋兼務）。
FLOOR_COLUMNS = ("Floor", "Floor2", "Floor3")

# 名前での絞り込みで見る列。
NAME_COLUMNS = ("Name", "表示名", "旧姓")

# 表示期間（年月）の選択肢で使う特殊な値。
MONTH_ALL = "すべて"  # 全月分を表示する
MONTH_UNSET = "未設定"  # 年月が未設定（None）のレコードだけを表示する

# 値での絞り込み（同期変数・RI優先度）の選択肢で使う特殊な値。
VALUE_ALL = "すべて"  # その列では絞らない
VALUE_UNSET = "未設定"  # その列が未設定（None）のレコードだけを表示する

# フラグでの絞り込み対象にする列（#320）。選んだフラグすべてに
# チェックが付いている（True）レコードだけに絞る。
# RIはFloorで管理する仕様（#321）のため、フラグには含めない。
FILTER_FLAG_COLUMNS = (
    "主任以上",
    "必須メンバー",
    "緩和回診",
    "心不全回診",
    "ポリファーマシーチーム",
    "実習",
    "NST",
    "マスター管理",
    "医薬品安全使用WG",
    "認知症せん妄ラウンド",
    "日曜出勤",
    "感染管理,AST",
    "ICT",
)


def pick_json_path() -> Path:
    """読み込むJSONファイルのパスを返す。

    実データ（staff_conditions.json）が存在すればそちらを優先し、
    無い場合はダミーのサンプル（staff_conditions_sample.json）を返す。
    初回起動や動作確認では、実データが無くてもサンプルで画面を確認できる。
    """
    if REAL_JSON_PATH.exists():
        return REAL_JSON_PATH
    return SAMPLE_JSON_PATH


def _is_empty_cell(value) -> bool:
    """エディタのセル値が「未入力」かどうかを返す。

    未入力の表れ方は入力方法によって違い、None（何も入っていない）、
    NaN（数値列の空欄が pandas 経由でこの形になる）、空文字の
    いずれかになる。ここでまとめて判定する。
    """
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    if isinstance(value, str) and value == "":
        return True
    return False


def coerce_cell_value(column_name, value):
    """エディタから返ったセル値を、その列の型に合わせて変換する。

    変換ルール:
        - 未入力（None・NaN・空文字）はすべて None に統一する
        - bool列: 真偽値に変換する
        - int列 : 整数に変換する。小数（例: 1.5）が入っていたら
          ValueError にする（黙って切り捨てない）
        - str列 : 文字列に変換する

    エディタの値は、表示のために pandas を経由する関係で、
    数値が float（例: 29.0）になっていたりする。その吸収もここで行う。
    """
    column = COLUMN_DEFS[column_name]
    if _is_empty_cell(value):
        return None
    if column["type"] == "bool":
        return bool(value)
    if column["type"] == "int":
        if isinstance(value, str):
            value = float(value)
        if isinstance(value, float):
            if not value.is_integer():
                raise ValueError(
                    f"{column_name} は整数で入力してください: {value}"
                )
            return int(value)
        return int(value)
    return str(value)


def build_record(cell_values):
    """エディタの1行分（列名→値の辞書）から、列がそろったレコードを作る。

    行の追加で作られた行は、触っていない列が辞書に含まれないことが
    あるため、不足する列は None（未設定）で埋める。

    ただし bool 列は例外で、未設定なら False にする。追加した行の
    チェックボックスはすべて未チェックの状態から始まるため、
    None のままでは「当直が未設定です」のような検証エラーになり、
    保存するために全てのチェックボックスを一度ずつクリックしなければ
    ならなくなってしまう。画面上の未チェックは False の意味なので、
    それに合わせる（2026-12-09 修正）。
    """
    record = {
        name: coerce_cell_value(name, cell_values.get(name))
        for name in COLUMN_NAMES
    }
    for column in COLUMNS:
        if column["type"] == "bool" and record[column["name"]] is None:
            record[column["name"]] = False
    return record


def apply_editor_changes(records, view_indices, changes):
    """データエディタの変更情報を、レコード一覧へ反映して返す。

    引数:
        records: 現在のレコード一覧（全体）。
        view_indices: エディタに表示していた行が、全体の何番目かを
            示す番号のリスト。絞り込み表示中は全体の一部だけが
            表示されるため、この対応表がないと編集先を取り違える。
        changes: st.session_state[エディタのキー] に入っている変更情報。
            {"edited_rows": {表示行番号: {列名: 値}},
             "added_rows": [{列名: 値, ...}],
             "deleted_rows": [表示行番号, ...]} の形。

    戻り値: 反映後の新しいレコード一覧。引数の records 自体は変更しない。

    反映の考え方:
        - 削除: 表示行番号→全体の番号に直して、そのレコードを除く
        - セル編集: 該当レコードのその列だけを、型変換した値で置き換える
        - 追加: 末尾に新しいレコードとして足す
    """
    deleted = {
        view_indices[int(position)]
        for position in changes.get("deleted_rows", [])
    }
    edited = {}
    for position, cells in changes.get("edited_rows", {}).items():
        position = int(position)
        if position < len(view_indices):
            edited[view_indices[position]] = cells

    result = []
    for index, record in enumerate(records):
        if index in deleted:
            continue
        if index in edited:
            record = dict(record)
            for column_name, value in edited[index].items():
                record[column_name] = coerce_cell_value(column_name, value)
        result.append(record)
    for added in changes.get("added_rows", []):
        result.append(build_record(added))
    return result


def _flag_is_on(value):
    """フラグ列の値が「オン（True）」かどうかを返す。

    JSONでは真偽値で保存されるが、文字列で入っている場合も
    オンとして扱う（読み込み直後の表記ゆれ対策）。
    """
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1"}
    return bool(value)


def _matches_value_filter(value, selected):
    """値での絞り込み（同期変数・RI優先度）の一致判定。

    - "すべて"（または未指定）なら常に一致（絞らない）
    - "未設定" なら、値が未設定（None）のレコードだけ一致
    - それ以外は、値が選択した値と完全一致するレコードだけ一致
    """
    if selected is None or selected == VALUE_ALL:
        return True
    if selected == VALUE_UNSET:
        return value is None
    return value == selected


def value_options(records, column_name):
    """値での絞り込みの選択肢一覧を返す。

    先頭は "すべて"、続いて設定済みの値（昇順）、
    未設定のレコードがあれば最後に "未設定"。
    """
    values = sorted(
        {record.get(column_name) for record in records
         if record.get(column_name) is not None}
    )
    options = [VALUE_ALL] + values
    if any(record.get(column_name) is None for record in records):
        options.append(VALUE_UNSET)
    return options


def filter_indices(records, keyword, floor, month=MONTH_ALL, flags=(),
                   sync_value=VALUE_ALL, ri_priority=VALUE_ALL):
    """絞り込み条件に合うレコードの番号（全体での位置）一覧を返す。

    - month: 表示期間（年月）。"すべて" なら全月分、"未設定" なら
      年月が未設定のレコードだけ、それ以外はその年月と一致する
      レコードだけに絞る
    - keyword: Name・表示名・旧姓のいずれかに含まれる文字列で絞る。
      空なら絞らない
    - floor: Floor・Floor2・Floor3 のいずれかが一致する行に絞る。
      "すべて" なら絞らない
    - flags: フラグ列名の並び（#320）。選んだフラグすべてが
      オン（True）のレコードだけに絞る（AND条件）
    - sync_value / ri_priority: 同期変数・RI優先度の値での絞り込み。
      "すべて" なら絞らず、"未設定" ならその列が未設定のレコード
      だけ、それ以外はその値と完全一致するレコードだけに絞る
    """
    keyword = (keyword or "").strip()
    result = []
    for index, record in enumerate(records):
        if month == MONTH_UNSET:
            if record.get("年月") is not None:
                continue
        elif month and month != MONTH_ALL:
            if record.get("年月") != month:
                continue
        if floor and floor != "すべて":
            floors = [record.get(name) for name in FLOOR_COLUMNS]
            if floor not in floors:
                continue
        if keyword:
            names = [record.get(name) or "" for name in NAME_COLUMNS]
            if not any(keyword in name for name in names):
                continue
        if any(not _flag_is_on(record.get(name)) for name in flags):
            continue
        if not _matches_value_filter(record.get("同期変数"), sync_value):
            continue
        if not _matches_value_filter(record.get("RI優先度"), ri_priority):
            continue
        result.append(index)
    return result


def month_options(records):
    """表示期間の選択肢一覧を返す。

    先頭は "すべて"、続いて設定済みの年月（新しい月が上）、
    年月が未設定のレコードがあれば最後に "未設定"。
    よく使う最新の月を選びやすいよう、年月は降順にする。
    """
    months = sorted(
        {record["年月"] for record in records if record.get("年月")},
        reverse=True,
    )
    options = [MONTH_ALL] + months
    if any(record.get("年月") is None for record in records):
        options.append(MONTH_UNSET)
    return options


def sort_records(records, column_name, ascending):
    """指定した列の値でレコード一覧を並べ替えて返す。

    未設定（None）のレコードは、昇順・降順のどちらでも最後に残す
    （「未設定かどうか」ではなく値の大小で並べたいため）。
    同じ値同士の順序は元の並びを保つ（安定ソート）。
    """
    with_value = [r for r in records if r.get(column_name) is not None]
    without_value = [r for r in records if r.get(column_name) is None]
    with_value.sort(
        key=lambda r: r[column_name], reverse=not ascending
    )
    return with_value + without_value


# 表示順一括設定で使うFloorグループ順（#363）。
# mode1月間表の並び（create_calender.py の _FLOOR_GROUP_ORDER）と
# 同じ順序を、フロア名で表したもの。
DISPLAY_ORDER_FLOOR_GROUPS = (
    "部長", "化療", "課長", "DI", "1-2", "3", "4", "5", "調剤", "外来",
)


def assign_display_order(records, month, settings=None):
    """表示順を一括設定した新しいレコード一覧を返す（#363）。

    対象は表示中の年月（month）のレコード。month が "すべて" の
    ときは年月ごとに、"未設定" のときは年月未設定のレコードに
    対して、それぞれ一括設定する。対象外のレコードはそのまま。

    並びは mode1 月間表と同じ規則:
        1. Floorグループ順（DISPLAY_ORDER_FLOOR_GROUPS）
        2. グループ内は主任以上が先頭
        3. 次いで同期変数の降順（空欄は後ろ）
        4. 同条件では元の並びを保つ
    この順に表示順を 10、20、30… と10刻みで全員通しに振る。
    10刻みなのは、後から間に人を差し込めるようにするため。
    フロアごとに振ると別フロア間で番号が被り、mode2月間表で
    フロアが混ざって見える恐れがあるため、全員通しにする。
    グループ順に無いFloorの人は最後に回す。
    既存の表示順は上書きする。
    """
    result = [dict(record) for record in records]
    if settings is None:
        settings = load_display_settings()
    floor_groups = tuple(settings.get("floor_order", [])) or \
        DISPLAY_ORDER_FLOOR_GROUPS
    sync_sign = -1 if settings.get("sync_descending", True) else 1

    def target_months():
        if month == MONTH_ALL:
            return sorted(
                {r.get("年月") for r in result if r.get("年月")}
            ) + ([None] if any(
                r.get("年月") is None for r in result
            ) else [])
        if month == MONTH_UNSET:
            return [None]
        return [month]

    def sort_key(item):
        position, record = item
        floor = record.get("Floor")
        group_rank = (
            floor_groups.index(floor)
            if floor in floor_groups
            else len(floor_groups)
        )
        senior_rank = 0 if record.get("主任以上") in (True, 1, 1.0) else 1
        sync = record.get("同期変数")
        sync_rank, sync_value = 1, 0.0
        if not isinstance(sync, bool):
            try:
                if sync is not None:
                    sync_rank, sync_value = 0, sync_sign * float(sync)
            except (TypeError, ValueError):
                pass
        return (group_rank, senior_rank, sync_rank, sync_value, position)

    for target in target_months():
        indices = [
            i for i, r in enumerate(result) if r.get("年月") == target
        ]
        ordered = sorted(
            ((i, result[i]) for i in indices), key=sort_key
        )
        for rank, (index, _record) in enumerate(ordered, start=1):
            result[index]["表示順"] = rank * 10
    return result


def preview_order(records, month):
    """指定年月の並び順プレビューを返す（#371）。

    mode1月間表の並びとmode2月間表・週間表の並びを、実際の
    書き出しと同じ並べ替え関数（create_calender）で計算し、
    順位ごとに並べたDataFrameを返す。名前の後ろに表示順と
    同期変数を併記し、なぜその位置なのか確認できるようにする。
    """
    from create_calender import (
        _sort_staff_names_for_display,
        _sort_staff_names_for_mode2,
    )

    target = [r for r in records if r.get("年月") == month and r.get("Name")]
    staff = pd.DataFrame(target).set_index("Name")
    names = [r["Name"] for r in target]
    by_name = {r["Name"]: r for r in target}

    def label(name):
        record = by_name[name]
        order = record.get("表示順")
        sync = record.get("同期変数")
        order_text = "未設定" if order is None else str(order)
        sync_text = "未設定" if sync is None else str(sync)
        floor = record.get("Floor") or "未設定"
        senior = "・主任以上" if record.get("主任以上") else ""
        return (
            f"{name}（{floor}{senior}、"
            f"表示順{order_text}、同期変数{sync_text}）"
        )

    mode1 = _sort_staff_names_for_display(names, staff)
    mode2 = _sort_staff_names_for_mode2(names, staff)
    frame = pd.DataFrame({
        "順位": list(range(1, len(names) + 1)),
        "mode1月間表の並び": [label(name) for name in mode1],
        "mode2月間表・週間表の並び": [label(name) for name in mode2],
    })
    # 並び替え決定時に使う素の名前（表示ラベルから復元しないため）
    frame.attrs["mode1_names"] = mode1
    return frame


def apply_preview_order(records, month, ordered_names):
    """プレビューで決めた並びに合わせて表示順を振り直す（#371）。

    ordered_names の順に、対象年月のレコードへ表示順を
    10、20、30…と10刻みで付ける。対象外の年月と、並びに
    含まれない人はそのまま。
    """
    result = [dict(record) for record in records]
    rank_by_name = {
        name: (index + 1) * 10
        for index, name in enumerate(ordered_names)
    }
    for record in result:
        if record.get("年月") == month and record.get("Name") in rank_by_name:
            record["表示順"] = rank_by_name[record["Name"]]
    return result


def prepare_records_for_save(records):
    """保存用にレコード一覧を整えて返す。

    スタッフ名（Name）を normalize_name で正規化する（#152の方針:
    保存時に正規化してから重複チェックする）。正規化そのものは
    staff_conditions_json.normalize_name が行い、重複チェックは
    保存処理（save_staff_conditions 内の検証）が正規化後の名前で行う。
    """
    prepared = []
    for record in records:
        record = dict(record)
        if isinstance(record.get("Name"), str):
            record["Name"] = normalize_name(record["Name"])
        prepared.append(record)
    return prepared


def records_to_frame(records):
    """レコード一覧を、エディタ表示用の DataFrame に変換する。

    列の並びは COLUMN_NAMES（スタッフ条件の正式な列定義の順）にそろえる。

    bool 列（当直・各種フラグ）は、表示の前に必ず bool 型へ揃える。
    JSON の値が None（未入力）だったり、Excel 取り込み由来の
    1.0 / 0.0 だったりすると、列が数値や混在型のままになり、
    build_column_config でチェックボックスを指定しても
    チェックボックスとして表示されないため。揃え方は読み込み側の
    型クリーニング（#47）と同じで、空白は False にする。
    """
    frame = pd.DataFrame(records, columns=COLUMN_NAMES)
    for column in COLUMNS:
        if column["type"] != "bool":
            continue
        name = column["name"]
        frame[name] = pd.Series(
            [_frame_bool_value(value) for value in frame[name]],
            index=frame.index,
            dtype=bool,
        )
    return frame


def _frame_bool_value(value):
    """表示用に、bool 列の1セルの値を True / False に揃える。

    対応する表記: True/False、1・0、1.0・0.0、"TRUE"・"FALSE"、
    "1"・"0"。空白（None・NaN・空文字）は False（対象でない）。
    それ以外の値は、黙って真偽を決めず ValueError にする。
    """
    if _is_empty_cell(value):
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if value == 1:
            return True
        if value == 0:
            return False
        raise ValueError(f"真偽値に変換できない値です: {value!r}")
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("true", "1"):
            return True
        if text in ("false", "0"):
            return False
    raise ValueError(f"真偽値に変換できない値です: {value!r}")


def floor_options(records=None):
    """Floor・Floor2・Floor3 のドロップダウン選択肢を返す（#360）。

    選択肢は config/floor_mapping.py の FLOOR_MAPPING のキーで、
    そこに追加すれば選択肢にも自動で増える。表記ゆれを防ぐため
    自由入力にはしない。

    ただし既存レコードに選択肢にない値（過去の表記ゆれ）が
    入っている場合は、その値も選択肢の末尾に含める。含めないと
    ドロップダウン化したときにそのセルが空欄表示になり、
    保存で値が消えてしまう恐れがあるため。表記ゆれは後から
    ドロップダウンで正しい表記に直せる。
    """
    options = list(FLOOR_MAPPING)
    for record in records or []:
        for name in FLOOR_COLUMNS:
            value = record.get(name)
            if value and value not in options:
                options.append(value)
    return options


def build_column_config(records=None):
    """データエディタの列ごとの入力欄設定を作る。

    列の型に合わせて、真偽値はチェックボックス、数値は数値入力、
    Sex は M/F の選択式、Floor・Floor2・Floor3 はフロア名の
    ドロップダウン（#360、表記ゆれ防止）、それ以外は文字列入力に
    する。型と違う値（例: 数値列への文字入力）が入りにくくなる。

    records は既存レコードの一覧で、Floor 系の選択肢に既存の
    表記ゆれを含めるために使う（floor_options 参照）。
    Floor2・Floor3 は兼務なし（空欄）も選べるよう None を含める。
    """
    config = {}
    floors = floor_options(records)
    for column in COLUMNS:
        name = column["name"]
        if column["type"] == "bool":
            # 日曜出勤は、チェックの有無がTrue/Falseのどちらを
            # 意味するか画面案内で明示する（#354）
            help_text = (
                "チェックがついていればTrue、"
                "入っていなければFalse"
                if name == "日曜出勤" else None
            )
            config[name] = st.column_config.CheckboxColumn(
                name, help=help_text
            )
        elif column["type"] == "int":
            config[name] = st.column_config.NumberColumn(
                name, format="%d", step=1
            )
        elif name == "Sex":
            config[name] = st.column_config.SelectboxColumn(
                name, options=["M", "F"]
            )
        elif name in FLOOR_COLUMNS:
            options = floors if name == "Floor" else [None, *floors]
            config[name] = st.column_config.SelectboxColumn(
                name, options=options
            )
        else:
            config[name] = st.column_config.TextColumn(name)
    return config


def _try_first_run_import():
    """初回起動時（実データJSONが無い場合）に、過去のExcelを取り込む。

    スタッフ条件フォルダ（convert_staff_conditions の定義では
    リポジトリ直下からの相対パスのため、ここではリポジトリ直下を
    基準に解決する）にあるスタッフ条件.xlsx を、可能な限りすべて
    取り込んで staff_conditions.json を作成する。

    戻り値: 取り込み結果を伝えるメッセージ。取り込みをしなかった
    （JSONが既にある・フォルダが無い・1件も取り込めなかった）
    場合は None。取り込みに失敗してもアプリ自体は止めず None を
    返す（サンプル表示にフォールバックする）。
    """
    if REAL_JSON_PATH.exists():
        return None
    folder = BASE_DIR.parent / XLSX_FOLDER
    if not folder.exists():
        return None
    try:
        _, imported, skipped = create_staff_conditions_json_all_months(
            folder, REAL_JSON_PATH
        )
    except Exception:
        return None
    if not imported:
        return None
    total = sum(count for _, _, count in imported)
    parts = [
        f"{year_month or '年月未設定'}: {count}名"
        for year_month, _, count in imported
    ]
    message = (
        "Excelファイルから初回取り込みをしました"
        f"（合計{total}名: " + "、".join(parts) + "）。"
    )
    if skipped:
        message += (
            "年月が分からない等の理由で取り込まなかったファイル: "
            + "、".join(skipped)
        )
    return message


def _create_next_month_records(records):
    """翌月分のレコードが無ければ、今月分をコピーして保存する（#231）。

    判定と複製は staff_conditions_json.ensure_next_month_records が
    行う（10日以降の起動で、翌月分がまだ無いときだけ作成する）。
    作成したらその場で実データJSONへ保存し、シフト作成（最適化）が
    すぐ読めるようにする。保存に失敗してもアプリ自体は止めず、
    元のレコードのまま続ける（次回起動時にまた試す）。

    戻り値: (レコードのリスト, 作成を伝えるメッセージまたは None)
    """
    new_records, created = ensure_next_month_records(records)
    if created is None:
        return records, None
    try:
        save_staff_conditions(REAL_JSON_PATH, new_records)
    except Exception:
        return records, None
    message = (
        f"{created['created']} のスタッフ条件が無かったため、"
        f"{created['source']} のレコードをコピーして "
        f"{created['count']} 名分を作成しました。"
    )
    if created.get("sync_increment"):
        message += (
            "年度更新のため、同期変数を"
            f"+{created['sync_increment']}しました。"
        )
    message += "内容を確認し、変更があれば編集して保存してください。"
    return new_records, message


def _try_append_import():
    """既存JSONに無い月を、過去のExcelから追記する（#232）。

    初回取り込みと違い、既にある月は上書きしない。追記した
    ときだけメッセージを返し、何もしなかった場合は None。
    """
    if not REAL_JSON_PATH.exists():
        return None
    folder = BASE_DIR.parent / XLSX_FOLDER
    if not folder.exists():
        return None
    try:
        _, imported, _ = append_missing_months_from_xlsx(
            folder, REAL_JSON_PATH
        )
    except Exception:
        return None
    if not imported:
        return None
    total = sum(count for _, _, count in imported)
    parts = [
        f"{year_month}: {count}名" for year_month, _, count in imported
    ]
    return (
        "Excelファイルから過去分を追記しました"
        f"（合計{total}名: " + "、".join(parts) + "）。"
        "既にある月のデータは上書きしていません。"
    )


def _try_prune():
    """保存期間を超えた古い月のレコードを削除する（#233）。

    保存期間はJSONの設定（編集アプリで変更可能、既定25か月）。
    削除したときだけメッセージを返し、何もしなかった場合は None。
    """
    if not REAL_JSON_PATH.exists():
        return None
    try:
        removed = prune_old_staff_records(REAL_JSON_PATH)
    except Exception:
        return None
    if not removed:
        return None
    total = sum(removed.values())
    parts = [
        f"{year_month}: {count}名" for year_month, count in removed.items()
    ]
    return (
        "保存期間を超えた古いスタッフ条件を削除しました"
        f"（合計{total}名: " + "、".join(parts) + "）。"
    )


def _init_session() -> None:
    """初回だけ、JSONを読み込んでセッションに初期値を入れる。

    実データのJSONがまだ無い場合は、先に初回取り込み
    （過去のExcelから全月分のレコードを作成）を試す。
    実データを読めた場合は、翌月分のレコードの自動作成（#231）も
    試す（サンプル表示のときは対象外）。
    """
    if "records" in st.session_state:
        return
    st.session_state["import_message"] = (
        _try_first_run_import() or _try_append_import()
    )
    # 追記の後、読み込みの前に古いレコードを削除する（#233）
    st.session_state["prune_message"] = _try_prune()
    st.session_state["next_month_message"] = None
    json_path = pick_json_path()
    st.session_state["source_name"] = json_path.name
    st.session_state["load_error"] = None
    try:
        st.session_state["records"] = load_staff_conditions(json_path)
    except Exception as exc:  # 検証エラーの内容を画面に出すため保持する
        st.session_state["records"] = []
        st.session_state["load_error"] = str(exc)
    if (
        st.session_state["load_error"] is None
        and json_path == REAL_JSON_PATH
    ):
        records, message = _create_next_month_records(
            st.session_state["records"]
        )
        st.session_state["records"] = records
        st.session_state["next_month_message"] = message
    st.session_state["editor_nonce"] = 0
    st.session_state["editor_key"] = None
    st.session_state["editor_view"] = []
    st.session_state["editor_sig"] = None


def _pending_changes():
    """エディタに未反映の変更があれば、その変更情報を返す。なければ None。"""
    key = st.session_state.get("editor_key")
    if not key:
        return None
    state = st.session_state.get(key)
    if not state:
        return None
    if (
        state.get("edited_rows")
        or state.get("added_rows")
        or state.get("deleted_rows")
    ):
        return state
    return None


def _reset_editor() -> None:
    """エディタの状態を破棄し、次回は今の一覧から作り直すようにする。

    エディタのキー（nonce付き）を変えることで、Streamlit に
    「別物の表」として扱わせ、古い変更情報が残らないようにする。
    """
    key = st.session_state.get("editor_key")
    if key and key in st.session_state:
        del st.session_state[key]
    st.session_state["editor_nonce"] += 1
    st.session_state["editor_key"] = None
    st.session_state["editor_view"] = []
    st.session_state["editor_sig"] = None


def _apply_pending() -> None:
    """エディタの未反映の変更があれば、一覧へ取り込んでエディタを作り直す。"""
    changes = _pending_changes()
    if changes is None:
        return
    st.session_state["records"] = apply_editor_changes(
        st.session_state["records"],
        st.session_state["editor_view"],
        changes,
    )
    _reset_editor()


def main() -> None:
    """アプリの画面を構築するメイン処理。

    処理の流れ:
        1. 初回はJSONを読み込む（実データが無ければ初回取り込みを
           試し、それも無ければサンプルを表示する）
        2. 表示期間・絞り込み・並べ替え・保存・再読み込みの操作欄を
           出す。表示条件が前回の表示と変わっていたら、その前に
           未反映の編集を一覧へ取り込む（編集先の取り違え防止）
        3. 表示条件に合うレコードをデータエディタで表示する
           （編集・追加・削除可）
        4. 表示した行と全体の行の対応をセッションに覚えておき、
           次回の反映で使う
    """
    st.set_page_config(page_title="スタッフ条件編集アプリ", layout="wide")
    st.title("スタッフ条件編集アプリ")

    _init_session()
    if st.session_state["load_error"]:
        st.error(
            "スタッフ条件JSONの読み込みに失敗しました: "
            f"{st.session_state['load_error']}"
        )
        return

    if st.session_state.get("import_message"):
        st.info(st.session_state["import_message"])

    if st.session_state.get("prune_message"):
        st.info(st.session_state["prune_message"])

    if st.session_state.get("next_month_message"):
        st.info(st.session_state["next_month_message"])

    if st.session_state["source_name"] == SAMPLE_JSON_PATH.name:
        st.caption(
            "読み込み中のファイル: "
            f"{st.session_state['source_name']}（ダミーデータ）。"
            "保存すると staff_conditions.json として書き出されます"
        )
    else:
        st.caption(
            f"読み込み中のファイル: {st.session_state['source_name']}"
        )

    # --- 保存期間の設定（#233、実データのときだけ） ---
    if st.session_state["source_name"] != SAMPLE_JSON_PATH.name:
        with st.expander("保存期間の設定"):
            st.caption(
                "保存期間を超えた古い月のスタッフ条件は、このアプリと"
                "main.pyの起動時に自動で削除されます。安全のため、"
                f"{MIN_RETENTION_MONTHS}か月より短くは設定できません"
                "（1月作成では前年12月・前年1月のスタッフ条件が"
                "必要なため）。"
            )
            retention = st.number_input(
                "保存期間（か月）",
                min_value=MIN_RETENTION_MONTHS,
                max_value=120,
                value=load_retention_months(REAL_JSON_PATH),
                step=1,
                key="retention_months",
            )
            if st.button("保存期間を保存する"):
                saved = save_retention_months(
                    REAL_JSON_PATH, int(retention)
                )
                st.success(f"保存期間を{saved}か月に設定しました。")

    records = st.session_state["records"]

    # --- 表示期間（年月）の切り替え ---
    month = st.selectbox(
        "表示期間（年月）",
        month_options(records),
        key="filter_month",
    )

    # --- 絞り込みの操作欄 ---
    filter_col, floor_col = st.columns(2)
    with filter_col:
        keyword = st.text_input(
            "名前で絞り込み（Name・表示名・旧姓）", key="filter_keyword"
        )
    floor_options = ["すべて"] + sorted(
        {
            record[name]
            for record in records
            for name in FLOOR_COLUMNS
            if record.get(name)
        }
    )
    with floor_col:
        floor = st.selectbox(
            "フロアで絞り込み", floor_options, key="filter_floor"
        )

    # --- 条件（フラグ・数値）での絞り込み（#320） ---
    flags = st.multiselect(
        "条件で絞り込み（選んだ条件すべてに当てはまる人だけ表示）",
        FILTER_FLAG_COLUMNS,
        key="filter_flags",
    )
    sync_col, ri_col = st.columns(2)
    with sync_col:
        sync_value = st.selectbox(
            "同期変数で絞り込み",
            value_options(records, "同期変数"),
            key="filter_sync",
        )
    with ri_col:
        ri_priority = st.selectbox(
            "RI優先度で絞り込み",
            value_options(records, "RI優先度"),
            key="filter_ri_priority",
        )

    # 絞り込み条件（表示期間を含む）が変わっていたら、未反映の編集を
    # 先に取り込む。（条件が変わると表示行と全体の対応がずれるため）
    sig = (month, keyword, floor, tuple(flags), sync_value, ri_priority)
    if (
        st.session_state["editor_sig"] is not None
        and sig != st.session_state["editor_sig"]
    ):
        _apply_pending()
        records = st.session_state["records"]

    # --- 並べ替え・保存・再読み込みの操作欄 ---
    sort_col, dir_col, button_col = st.columns([2, 1, 2])
    with sort_col:
        sort_column = st.selectbox(
            "並べ替え列", COLUMN_NAMES, key="sort_column"
        )
    with dir_col:
        sort_dir = st.radio(
            "向き", ["昇順", "降順"], horizontal=True, key="sort_dir"
        )
    with button_col:
        if st.button("並べ替える"):
            _apply_pending()
            st.session_state["records"] = sort_records(
                st.session_state["records"],
                sort_column,
                sort_dir == "昇順",
            )
            _reset_editor()
            records = st.session_state["records"]
        if st.button("表示順を一括設定"):
            _apply_pending()
            st.session_state["records"] = assign_display_order(
                st.session_state["records"], month
            )
            _reset_editor()
            records = st.session_state["records"]
            st.success(
                "表示順を一括設定しました"
                "（mode1と同じ並びで10刻み）。"
                "保存するには「ファイルに保存」を押してください"
            )
        if st.button("ファイルに保存"):
            _apply_pending()
            prepared = prepare_records_for_save(st.session_state["records"])
            try:
                save_staff_conditions(REAL_JSON_PATH, prepared)
            except ValueError as exc:
                st.error(f"保存できませんでした: {exc}")
            else:
                st.session_state["records"] = prepared
                st.session_state["source_name"] = REAL_JSON_PATH.name
                _reset_editor()
                records = prepared
                st.success(
                    f"{REAL_JSON_PATH.name} に保存しました"
                    f"（{len(prepared)}名）"
                )
        if st.button("ファイルから再読み込み"):
            json_path = pick_json_path()
            try:
                st.session_state["records"] = load_staff_conditions(json_path)
            except Exception as exc:
                st.error(f"再読み込みに失敗しました: {exc}")
            else:
                st.session_state["source_name"] = json_path.name
                _reset_editor()
                records = st.session_state["records"]
                st.success(f"{json_path.name} を読み込み直しました")

    # --- 表（データエディタ） ---
    st.caption(
        f"チェックボックスの扱いについて:   \n"
        f"・チェックが入っている=True   \n"
        f"・チェックが入っていない=False   \n"
            )
    view_indices = filter_indices(
        records, keyword, floor, month, flags, sync_value, ri_priority
    )
    st.write(
        f"スタッフ数: {len(records)}名"
        f"（表示中: {len(view_indices)}名）"
    )
    frame = records_to_frame([records[i] for i in view_indices])
    editor_key = f"staff_editor_{st.session_state['editor_nonce']}"
    st.data_editor(
        frame,
        key=editor_key,
        num_rows="dynamic",
        hide_index=True,
        width="stretch",
        column_config=build_column_config(records),
    )
    # 次回の反映で使うため、表示中の行と全体の対応を覚えておく。
    st.session_state["editor_key"] = editor_key
    st.session_state["editor_view"] = view_indices
    st.session_state["editor_sig"] = sig
    st.caption(
        "行の追加・削除は表の左端の操作から行えます。"
        "行を追加するときは「年月」（例: 2026-12）も入力してください。"
        "編集内容は、表示期間・絞り込みの変更・並べ替え・保存・"
        "再読み込みのタイミングで一覧に反映されます（保存するまでは"
        "ファイルに書き込まれません）。"
    )

    # --- 並び順プレビュー（#371） ---
    with st.expander("並び順プレビュー"):
        st.caption(
            "表示順を設定した結果、mode1月間表とmode2月間表・"
            "週間表で名前がどう並ぶかを確認できます。"
            "表の編集は「プレビューを更新」を押した時点で取り込みます。"
        )
        preview_months = sorted(
            {r.get("年月") for r in records if r.get("年月")},
            reverse=True,
        )
        if not preview_months:
            st.write("年月の入ったレコードがありません")
        else:
            preview_month = st.selectbox(
                "プレビューする年月", preview_months,
                key="preview_month",
            )
            if st.button("プレビューを更新"):
                _apply_pending()
                st.session_state["preview_frame"] = preview_order(
                    st.session_state["records"], preview_month
                )
                st.session_state["preview_month_value"] = preview_month
                st.session_state["preview_names"] = list(
                    st.session_state["preview_frame"]
                    .attrs.get("mode1_names", [])
                )
                _reset_editor()
                st.rerun()
            if st.session_state.get("preview_message"):
                st.success(st.session_state.pop("preview_message"))
            frame_preview = st.session_state.get("preview_frame")
            if frame_preview is not None:
                st.dataframe(
                    frame_preview, hide_index=True, width="stretch"
                )
                st.caption(
                    "並びを変えたいときは、各行の↑↓ボタンで"
                    "1つずつ動かして「この順番で決定」を押して"
                    "ください。その順番に合わせて表示順番号が"
                    "10刻みで振り直されます"
                    "（保存は「ファイルに保存」）。"
                )
                mode1_names = frame_preview.attrs.get("mode1_names", [])
                labels = dict(zip(
                    mode1_names, frame_preview["mode1月間表の並び"]
                ))
                if "preview_names" not in st.session_state:
                    st.session_state["preview_names"] = list(mode1_names)
                preview_names = st.session_state["preview_names"]
                for position, name in enumerate(preview_names):
                    name_col, up_col, down_col = st.columns([8, 1, 1])
                    with name_col:
                        st.write(
                            f"{position + 1}. "
                            f"{labels.get(name, name)}"
                        )
                    with up_col:
                        if st.button(
                            "↑", key=f"preview_up_{position}",
                            disabled=position == 0,
                        ):
                            preview_names[position - 1], \
                                preview_names[position] = (
                                    preview_names[position],
                                    preview_names[position - 1],
                                )
                            st.rerun()
                    with down_col:
                        if st.button(
                            "↓", key=f"preview_down_{position}",
                            disabled=(
                                position == len(preview_names) - 1
                            ),
                        ):
                            preview_names[position + 1], \
                                preview_names[position] = (
                                    preview_names[position],
                                    preview_names[position + 1],
                                )
                            st.rerun()
                if st.button("この順番で決定"):
                    st.session_state["records"] = apply_preview_order(
                        st.session_state["records"],
                        st.session_state["preview_month_value"],
                        preview_names,
                    )
                    st.session_state["preview_frame"] = preview_order(
                        st.session_state["records"],
                        st.session_state["preview_month_value"],
                    )
                    st.session_state["preview_names"] = list(
                        st.session_state["preview_frame"]
                        .attrs.get("mode1_names", [])
                    )
                    _reset_editor()
                    st.session_state["preview_message"] = (
                        "表示順を振り直しました。"
                        "保存するには「ファイルに保存」を押してください"
                    )
                    st.rerun()

    # --- 表示設定（#373・#377・#378・#379） ---
    with st.expander("表示設定"):
        st.caption(
            "週間表・月間表の表示方法を設定します。"
            "保存するとこのPCの設定ファイルに書き込まれ、"
            "mode1・mode2の書き出しと並び順プレビューに反映されます。"
        )
        current = load_display_settings()
        bottom = st.multiselect(
            "週間表の最下段にまとめる業務",
            SECTION_CHOICES,
            default=[
                s for s in current["bottom_sections"]
                if s in SECTION_CHOICES
            ],
            key="settings_bottom",
        )
        hidden = st.multiselect(
            "週間表に表示しない業務",
            SECTION_CHOICES,
            default=[
                s for s in current["hidden_sections"]
                if s in SECTION_CHOICES
            ],
            key="settings_hidden",
        )
        st.write("mode1月間表のFloor順番（↑↓で並び替え）")
        if "settings_floor_order" not in st.session_state:
            st.session_state["settings_floor_order"] = list(
                current["floor_order"]
            )
        floor_order = st.session_state["settings_floor_order"]
        for position, floor in enumerate(floor_order):
            floor_col, up_col, down_col = st.columns([8, 1, 1])
            with floor_col:
                st.write(f"{position + 1}. {floor}")
            with up_col:
                if st.button(
                    "↑", key=f"floor_up_{position}",
                    disabled=position == 0,
                ):
                    floor_order[position - 1], floor_order[position] = (
                        floor_order[position],
                        floor_order[position - 1],
                    )
                    st.rerun()
            with down_col:
                if st.button(
                    "↓", key=f"floor_down_{position}",
                    disabled=position == len(floor_order) - 1,
                ):
                    floor_order[position + 1], floor_order[position] = (
                        floor_order[position],
                        floor_order[position + 1],
                    )
                    st.rerun()
        sync_dir = st.radio(
            "同期変数の並び",
            ["降順（大きい人が上）", "昇順（小さい人が上）"],
            index=0 if current["sync_descending"] else 1,
            horizontal=True,
            key="settings_sync_dir",
        )
        order_dir = st.radio(
            "表示順の並び",
            ["昇順（小さい番号が上）", "降順（大きい番号が上）"],
            index=0 if current["display_order_ascending"] else 1,
            horizontal=True,
            key="settings_order_dir",
        )
        if st.button("表示設定を保存"):
            save_display_settings({
                "bottom_sections": bottom,
                "hidden_sections": hidden,
                "floor_order": list(floor_order),
                "sync_descending": sync_dir.startswith("降順"),
                "display_order_ascending": order_dir.startswith("昇順"),
            })
            st.success("表示設定を保存しました")


if __name__ == "__main__":
    main()
