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
"""
import pandas as pd

from staff_conditions.staff_conditions_json import (
    COLUMN_NAMES,
    load_staff_conditions,
)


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
    return pd.read_excel(path, sheet_name="member_list", header=header_rows[0])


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
    return pd.DataFrame(
        [{name: record[name] for name in columns} for record in records],
        columns=columns,
    )
