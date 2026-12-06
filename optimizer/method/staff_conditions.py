"""スタッフ条件ファイルの読み込み（xlsx / JSON 共通の入口）。

【このモジュールの役割】
最適化（mode1 / mode2）や関連ツールがスタッフ条件を読み込むときの
共通の入口。ファイルの拡張子で読み分けする:

- .xlsx : 従来どおり member_list シートを読み込む
- .json : スタッフ条件編集アプリ（#152）が保存する JSON 形式を読む。
  JSON は1ファイルに全月分のレコードが入る形式（スキーマ v2）のため、
  対象の年月（year / month）のレコードだけを選んで返す

【JSON の月の選び方】（2026-12-02 決定）
対象月のレコードだけを使う。「年月」が未設定（None）のレコードや
他月のレコードは使わない。対象月のレコードが無いスタッフは結果に
含まれないため、後段の希望リストとの突合チェック
（validate_name_alignment）で「スタッフ条件にいない」ことがエラーと
して表面化する。古い月の条件を黙って流用しないための仕様。

【戻り値の形】
どちらの形式でも、xlsx 読み込みと同じ形の DataFrame を返す
（Name 列を含む列構成。年月列だけは JSON 専用列なので含めない）。
呼び出し側は従来どおり normalize_name_index で Name を
インデックス化して使う。

【型のクリーニング】（#47）
どちらの形式で読んでも、返す前に列ごとの型を COLUMNS の定義に
合わせて統一する。Excel では同じ意味の値でも、セルの入力のされ方で
数値（int）になったり文字列（str）になったりするため、そのままだと
後段の比較（例: 同期変数 == 0）で取りこぼしが起きる。統一の内容は
_clean_staff_conditions の docstring を参照。
"""
from pathlib import Path

import pandas as pd

from staff_conditions.staff_conditions_json import (
    COLUMN_NAMES,
    load_staff_conditions,
)


def default_staff_conditions_json_path():
    """スタッフ条件JSON（編集アプリが管理する正本）の既定パスを返す。

    リポジトリ直下の staff_conditions/staff_conditions.json。
    mode1・mode2 はファイル選択ダイアログを使わず、この JSON を
    自動で使う（#291、2026-12-06 決定）。
    """
    return (
        Path(__file__).resolve().parents[2]
        / "staff_conditions"
        / "staff_conditions.json"
    )


def read_default_staff_conditions(year, month):
    """既定のスタッフ条件JSONから対象年月のレコードを読み込む（#291）。

    JSON が無い場合は、初回取り込み（main.py 起動時、または編集
    アプリの初回起動）で作成されるものなので、その旨を案内する
    エラーを出す。
    """
    path = default_staff_conditions_json_path()
    if not path.exists():
        raise FileNotFoundError(
            f"スタッフ条件JSONが見つかりません: {path}\n"
            "初回は main.py の起動時、またはスタッフ条件編集アプリの"
            "起動時に Excel から自動作成されます。"
        )
    return read_staff_conditions(path, year, month)


def read_staff_conditions(path, year=None, month=None):
    """スタッフ条件ファイルを読み込む。

    引数:
        path  : スタッフ条件ファイルのパス（.xlsx または .json）
        year  : 対象年（JSON の場合のみ必須。例: 2026）
        month : 対象月（JSON の場合のみ必須。例: 12）

    xlsx の場合は year / month は使わない（従来どおりの読み込み）。
    JSON の場合は year / month で対象月を指定し、その月のレコード
    だけを DataFrame 化して返す。
    """
    if str(path).lower().endswith(".json"):
        return _read_staff_conditions_json(path, year, month)
    first_rows = pd.read_excel(
        path, sheet_name="member_list", header=None, nrows=2
    )
    header_rows = [
        row for row in range(len(first_rows))
        if first_rows.iloc[row].eq("Name").any()
    ]
    if len(header_rows) != 1:
        raise ValueError(
            f"{path} の member_list シートの1行目または2行目に"
            "Name 列の見出しが1つ必要です"
        )
    return _clean_staff_conditions(
        pd.read_excel(path, sheet_name="member_list", header=header_rows[0])
    )


def _read_staff_conditions_json(path, year, month):
    """スタッフ条件 JSON から対象月のレコードを DataFrame で返す。

    JSON は列定義（COLUMNS）が固定のため、年月列を除いた列を
    定義順のまま DataFrame の列にする（xlsx 版のような見出し行の
    特定は不要）。

    対象月のレコードが1件も無い場合は、列だけを持つ空の DataFrame を
    返す（スタッフ不在は後段の突合チェックでエラーになる）。
    """
    if year is None or month is None:
        raise ValueError(
            "スタッフ条件 JSON を読み込むには対象の年（year）と月（month）"
            "の指定が必要です"
        )
    target = f"{year:04d}-{month:02d}"
    records = [
        record
        for record in load_staff_conditions(path)
        if record["年月"] == target
    ]
    columns = [name for name in COLUMN_NAMES if name != "年月"]
    return _clean_staff_conditions(
        pd.DataFrame(
            [{name: record[name] for name in columns} for record in records],
            columns=columns,
        )
    )


def _clean_staff_conditions(df):
    """スタッフ条件 DataFrame の各列の型を COLUMNS の定義に統一する（#47）。

    【なぜ必要か】
    Excel のセルは入力のされ方で型が変わる。たとえば「同期変数」に
    数値の 0 を入れたつもりでも、文字列の "0" として保存されることが
    ある。そのままだと後段の `同期変数 == 0` のような数値比較で
    一致せず、監査の除外判定などから静かに漏れてしまう。フラグ列も
    同様で、bool の True/False、数値の 1.0/0.0、文字列の "FALSE"
    などが混在しうる（文字列 "FALSE" は真偽判定で True 扱いに
    なってしまう）。読み込みの出口でここだけに統一処理を置けば、
    mode1 / mode2 のどちらから読んでも同じ型で渡せる。

    【統一ルール】（COLUMNS の type ごと）
    - int 列（同期変数・RI優先度）:
        3 / 3.0 / "3" / "３" → 3。空白は None のまま。
    - bool 列（当直・休職・各種フラグ）:
        True/False / 1・0 / 1.0・0.0 / "TRUE"・"FALSE" / "1"・"0"
        → True/False。空白は False にする（Excel ではフラグの空白は
        「対象でない」の意味で使われてきたため）。値が bool だけに
        なった列は DataFrame の dtype も bool に揃える。
    - str 列（Name・Floor・Sex など）:
        数値で入っていたら文字列化する（Floor の 3 → "3"、
        3.0 → "3"）。前後の空白は取り除く。空白は None のまま
        （Name など必須の列が空白かどうかは呼び出し側の検証に任せる）。

    変換できない値（int 列に "abc"、bool 列に "yes" など）があれば
    ValueError で止める。黙って通すと誤った条件で最適化が走って
    しまうため。エラー文には列名・スタッフ名・元の値を含める。

    COLUMNS に無い列（古い Excel の独自列など）と、DataFrame に
    無い列には触らない。
    """
    from staff_conditions.staff_conditions_json import COLUMNS

    cleaned = df.copy()
    for column in COLUMNS:
        name = column["name"]
        if name == "年月" or name not in cleaned.columns:
            continue
        values = [
            _clean_value(value, column, _staff_label(cleaned, row_index))
            for row_index, value in enumerate(cleaned[name])
        ]
        if column["type"] == "bool":
            # フラグ列は空白も False に統一済みなので、dtype ごと
            # bool にして「True/False の列」として後段に渡す
            cleaned[name] = pd.Series(
                values, index=cleaned.index, dtype=bool
            )
        else:
            # dtype=object で入れる: None（空白）と int が混ざる列を
            # そのまま代入すると float 列に化けて 0 が 0.0 になって
            # しまうため、Python の値のまま保持する
            cleaned[name] = pd.Series(
                values, index=cleaned.index, dtype=object
            )
    return cleaned


def _staff_label(df, row_index):
    """エラー表示用に、その行のスタッフ名（Name 列）を返す。

    Name 列が無い・空白の場合は行番号で表す。
    """
    if "Name" in df.columns:
        name = df["Name"].iloc[row_index]
        if not _is_empty_value(name):
            return str(name)
    return f"{row_index + 1}行目"


def _is_empty_value(value):
    """空白セル相当かどうかを返す（None / NaN / 空文字列）。"""
    if value is None:
        return True
    if isinstance(value, float) and pd.isna(value):
        return True
    if isinstance(value, str) and value.strip() == "":
        return True
    return False


def _clean_value(value, column, staff_label):
    """1セル分の値を COLUMNS の型定義に合わせて変換する。

    空白の扱いは型で異なる: int 列と str 列は None（未設定のまま）、
    bool 列は False（フラグの空白は「対象でない」の意味）。
    変換できない値は ValueError にして、どのスタッフのどの列が
    原因かを示す。
    """
    # pandas から取り出した値は numpy の型（numpy.bool_ など）に
    # なっていることがあるので、まず Python 標準の型に戻す
    import numpy as np

    if isinstance(value, np.generic):
        value = value.item()
    if _is_empty_value(value):
        return False if column["type"] == "bool" else None
    kind = column["type"]
    if kind == "int":
        return _clean_int(value, column, staff_label)
    if kind == "bool":
        return _clean_bool(value, column, staff_label)
    return _clean_str(value, column, staff_label)


def _clean_int(value, column, staff_label):
    """int 列の値を int に統一する（3.0 や "3" も 3 にする）。"""
    import unicodedata

    if isinstance(value, bool):
        # bool は int のサブクラスだが、数値列に True/False が
        # 入っているのは入力ミスなのでエラーにする
        raise _cleaning_error(column, staff_label, value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value.is_integer():
            return int(value)
        raise _cleaning_error(column, staff_label, value)
    if isinstance(value, str):
        # 全角数字（"３"）も半角に直してから解釈する
        text = unicodedata.normalize("NFKC", value).strip()
        try:
            return int(text)
        except ValueError:
            try:
                number = float(text)
            except ValueError:
                raise _cleaning_error(column, staff_label, value) from None
            if number.is_integer():
                return int(number)
            raise _cleaning_error(column, staff_label, value) from None
    raise _cleaning_error(column, staff_label, value)


def _clean_bool(value, column, staff_label):
    """bool 列の値を bool に統一する（1.0 や "FALSE" も変換する）。"""
    import unicodedata

    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if value == 1:
            return True
        if value == 0:
            return False
        raise _cleaning_error(column, staff_label, value)
    if isinstance(value, str):
        text = unicodedata.normalize("NFKC", value).strip().lower()
        if text in ("true", "1"):
            return True
        if text in ("false", "0"):
            return False
        raise _cleaning_error(column, staff_label, value)
    raise _cleaning_error(column, staff_label, value)


def _clean_str(value, column, staff_label):
    """str 列の値を文字列に統一する（数値の 3 は "3" にする）。"""
    if isinstance(value, bool):
        raise _cleaning_error(column, staff_label, value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, int):
        return str(value)
    return str(value).strip()


def _cleaning_error(column, staff_label, value):
    """型クリーニングで変換できなかったときのエラーを作る。"""
    return ValueError(
        f"スタッフ条件の「{column['name']}」列（{staff_label}）の値 "
        f"{value!r} を {column['type']} 型に変換できません"
    )
