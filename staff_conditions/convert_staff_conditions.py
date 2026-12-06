"""スタッフ条件.xlsx からスタッフ条件 JSON を作成する（#152）。

【このモジュールの役割】
既存のスタッフ条件.xlsx を、新しい保存形式である JSON
（staff_conditions_json.py の形式）へ変換する橋渡し役。

main.py の起動時に create_staff_conditions_json() が呼ばれ、次の
流れで JSON が用意される:
1. スタッフ条件フォルダ（読み込み用ファイル/スタッフ条件）直下から、
   ファイル名に「スタッフ条件」を含む xlsx を探す
2. 候補があれば、ファイル名から読める年月が最新のものを取り込む。
   取り込んだレコードの「年月」には、ファイル名から読めた年月を入れる
3. 候補が無ければ、列名だけを記録した空の JSON を作成する
   （新規に使い始める PC でも、まず JSON の置き場所と形が用意される）

編集アプリ（app.py）の初回起動時は、代わりに
create_staff_conditions_json_all_months() が呼ばれ、過去の xlsx を
可能な限りすべて取り込む（月ごとに1ファイルずつ読み、各レコードに
そのファイルの年月を設定して、1つの JSON にまとめる）。

【取り込み時の変換ルール】
- xlsx の読み込みは既存の共通関数 read_staff_conditions を使う
  （見出し行が1行目・2行目のどちらでもよい自動判定もそのまま使う）
- xlsx に無い列（古いファイルの「表示名」「当直月1回」など）は
  None / False で補完する
- セルの空欄は、bool 列では False、それ以外では None とする
  （最適化側の従来の解釈「空欄 = 対象でない」に合わせる）
- 数値列（同期変数など）で 29.0 のように小数で読めた値は整数に直す
- スタッフ名は normalize_name で正規化してから保存する
- 保存時に検証（列の過不足・必須列・名前の重複）が走るので、
  xlsx 側に表記ゆれの同名などがあればここでエラーとして気づける

【出力先と Git の関係】
実データの JSON にはスタッフの実名が入るため、出力先
（staff_conditions/staff_conditions.json）は .gitignore で
Git 管理対象外にしている。見本の staff_conditions_sample.json
（ダミーデータ）だけは管理対象に含める。

【起動時の再作成ポリシー】（2026-11-21 合意・2026-12-01 実装）
Web アプリで JSON を直接編集するようになったため、main.py 起動時の
再作成は「xlsx が JSON より新しい場合だけ」行う。JSON の方が
新しければ、アプリ側の編集を守るため再作成しない
（create_staff_conditions_json の戻り値で判別できる）。
"""
import json
import math
import re
import sys
from pathlib import Path

# このファイルの2つ上の階層（リポジトリ直下）を import の探索先に加える。
# main.py からも単体実行でも同じように import できるようにするため。
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from optimizer.method.staff_conditions import read_staff_conditions
from staff_conditions.staff_conditions_json import (
    COLUMNS,
    COLUMN_NAMES,
    SCHEMA_VERSION,
    load_staff_conditions,
    normalize_name,
    save_staff_conditions,
)

# 取り込み元フォルダと出力先の既定値。
# フォルダは main.py の実行場所（リポジトリ直下）からの相対パス、
# 出力先はこのモジュールの置き場所を基準にした絶対パスにしている。
DEFAULT_FOLDER = Path("読み込み用ファイル") / "スタッフ条件"
DEFAULT_OUTPUT = Path(__file__).parent / "staff_conditions.json"


def parse_year_month_text(text):
    """文字列から (年, 月) を取り出す。読めなければ None（#232）。

    対応する表記揺れ:
    - 全角数字（２０２６年１２月）: NFKC で半角化してから読む
    - 西暦4桁＋月（2026年12月 / 2026_12 / 2026-12 / 202612）
    - 西暦2桁＋月（26年12月）: 2000年代として読む
    - 和暦（令和8年12月 / R8.12、平成31年4月 / H31.4）

    月としてあり得ない数（13 以上など）が読めた場合も None にする。
    """
    import unicodedata

    normalized = unicodedata.normalize("NFKC", str(text))
    candidates = []
    # 和暦は西暦より先に判定する（「令和8年」の 8 を年と誤読しない）
    for era_pattern, base_year in (
        (r"令和\s*(\d{1,2})", 2018),
        (r"平成\s*(\d{1,2})", 1988),
        (r"(?<![A-Za-z])R\s*(\d{1,2})", 2018),
        (r"(?<![A-Za-z])H\s*(\d{1,2})", 1988),
    ):
        match = re.search(
            era_pattern + r"\s*年?\s*[-/.]?\s*(\d{1,2})\s*月?",
            normalized,
            re.IGNORECASE,
        )
        if match:
            candidates.append(
                (base_year + int(match.group(1)), int(match.group(2)))
            )
    # 西暦4桁（区切りなし 202612 も含む）
    match = re.search(r"(\d{4})\s*年?\s*[-/_.]?\s*(\d{1,2})\s*月?", normalized)
    if match:
        candidates.append((int(match.group(1)), int(match.group(2))))
    # 西暦2桁は「年」が付く表記だけを対象にする
    match = re.search(r"(?<!\d)(\d{2})\s*年\s*(\d{1,2})\s*月", normalized)
    if match:
        candidates.append((2000 + int(match.group(1)), int(match.group(2))))
    for year, month in candidates:
        if 2000 <= year <= 2099 and 1 <= month <= 12:
            return year, month
    return None


def _parse_year_month(path):
    """ファイル名から (年, 月) を取り出す。読めなければ None。

    例: スタッフ条件_2026_12.xlsx → (2026, 12)。
    ファイル名で読めない場合は、シートの先頭付近（10行×10列）に
    書かれた年月表記も探す（#232）。
    """
    year_month = parse_year_month_text(path.stem)
    if year_month is not None:
        return year_month
    try:
        from openpyxl import load_workbook

        workbook = load_workbook(path, read_only=True, data_only=True)
        sheet = workbook.active
        for row in sheet.iter_rows(
            min_row=1, max_row=10, max_col=10, values_only=True
        ):
            for value in row:
                if isinstance(value, str):
                    year_month = parse_year_month_text(value)
                    if year_month is not None:
                        return year_month
    except Exception:
        return None
    return None


def _format_year_month(year_month):
    """(年, 月) を JSON の年月文字列（"2026-12"）に整える。None は None。"""
    if year_month is None:
        return None
    year, month = year_month
    return f"{year:04d}-{month:02d}"


def _staff_conditions_candidates(folder):
    """フォルダ直下の、取り込み対象の xlsx の一覧を返す。

    対象はファイル名に「スタッフ条件」を含むものだけ
    （希望表など別種の xlsx が同居していても誤って拾わないため）。
    """
    return sorted(
        path for path in Path(folder).glob("*.xlsx")
        if "スタッフ条件" in path.stem
    )


def find_latest_staff_conditions_xlsx(folder):
    """フォルダ直下の xlsx から、取り込み対象の最新ファイルを返す。

    「最新」の決め方:
    - ファイル名から年月（例: スタッフ条件_2026_12.xlsx → 2026年12月）
      が読めるものがあれば、その年月が最大のものを選ぶ。
      同じ年月が複数あれば、ファイルの更新日時が新しい方を選ぶ
    - 年月が読めるものが1つも無い場合に限り、更新日時の最新を使う
      （「スタッフ条件4月以降.xlsx」のような名前への保険）

    候補が無ければ None を返す。
    """
    candidates = _staff_conditions_candidates(folder)
    if not candidates:
        return None

    dated = [(_parse_year_month(path), path) for path in candidates]
    dated = [(ym, path) for ym, path in dated if ym is not None]
    if dated:
        latest_ym = max(ym for ym, _ in dated)
        same_month = [path for ym, path in dated if ym == latest_ym]
        return max(same_month, key=lambda path: path.stat().st_mtime)
    return max(candidates, key=lambda path: path.stat().st_mtime)


def find_all_staff_conditions_xlsx(folder):
    """フォルダ直下の xlsx を、年月ごとに1ファイルずつ拾って返す。

    編集アプリの初回取り込み（過去分を可能な限りすべて取り込む）
    のための関数。戻り値は (年月ごとの辞書, 年月不明の一覧):
    - 年月ごとの辞書: {(年, 月): パス}。同じ年月のファイルが複数
      あれば、更新日時が新しい方を採用する
    - 年月不明の一覧: ファイル名から年月が読めなかったファイル。
      どの月のデータか判断できないため、初回取り込みでは使わない
    """
    by_month = {}
    undated = []
    for path in _staff_conditions_candidates(folder):
        year_month = _parse_year_month(path)
        if year_month is None:
            undated.append(path)
            continue
        current = by_month.get(year_month)
        if (
            current is None
            or path.stat().st_mtime > current.stat().st_mtime
        ):
            by_month[year_month] = path
    return by_month, undated


def _convert_value(value, column):
    """xlsx のセル値1つを、JSON の型に合わせて変換する。

    変換ルール（モジュール冒頭の説明も参照）:
    - 空欄（None / NaN）: bool 列は False、それ以外は None
    - bool 列: 文字列で入っている場合は "true"/"1"/"1.0" を True と
      みなす。それ以外は通常の真偽値変換
    - int 列: 29.0 のような小数で読めた値を整数に直す
    - str 列: 文字列化する。Name 列だけは normalize_name で正規化する
    """
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return False if column["type"] == "bool" else None
    if column["type"] == "bool":
        if isinstance(value, str):
            return value.strip().lower() in ("true", "1", "1.0")
        return bool(value)
    if column["type"] == "int":
        return int(value)
    text = str(value)
    if column["name"] == "Name":
        return normalize_name(text)
    return text


def staff_dataframe_to_records(dataframe, year_month=None):
    """read_staff_conditions の DataFrame を JSON のレコード列に変換する。

    DataFrame に存在しない列は _convert_value に None が渡り、
    列定義に従って None / False で補完される。
    レコードのキー順は COLUMNS の定義順に揃える
    （JSON を目で読んだとき xlsx と同じ並びになるように）。

    year_month は (年, 月) の組で、その xlsx が対象とする月。
    全レコードの「年月」に "2026-12" の形で設定する
    （xlsx 自体には年月列が無いため、ファイル名などから決めた
    月をここで一括して付ける）。None なら年月は未設定のまま。
    """
    records = []
    for _, row in dataframe.iterrows():
        record = {}
        for column in COLUMNS:
            name = column["name"]
            value = row[name] if name in dataframe.columns else None
            record[name] = _convert_value(value, column)
        record["年月"] = _format_year_month(year_month)
        records.append(record)
    return records


def _write_empty_json(output):
    """列名だけを記録した空の JSON を作成する。

    取り込み対象の xlsx が無い場合や、取り込みに失敗した場合の
    受け皿。新規に使い始める PC でも、まず JSON の置き場所と
    形が用意されるようにするためのもの。
    """
    output = Path(output)
    data = {
        "version": SCHEMA_VERSION,
        "columns": COLUMN_NAMES,
        "staff": [],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return output


def _count_existing_records(output):
    """既存の JSON に入っているレコード数を返す。読めなければ None。"""
    try:
        data = json.loads(Path(output).read_text(encoding="utf-8"))
        return len(data.get("staff", []))
    except Exception:
        return None


def create_staff_conditions_json(folder=DEFAULT_FOLDER, output=DEFAULT_OUTPUT):
    """スタッフ条件 JSON を作成する（このモジュールの入口）。

    - フォルダに取り込み対象の xlsx があれば、最新月のものを変換して
      保存する（保存時に検証も走る）。レコードの「年月」には、
      ファイル名から読めた年月を設定する
    - 無ければ、列名だけを "columns" に記録した空の JSON
      （{"version": ..., "columns": [...], "staff": []}）を作成する
    - 既存の JSON が取り込み元 xlsx より新しければ、再作成しない
      （Web アプリ側の編集を上書きしないため。モジュール冒頭の
      「起動時の再作成ポリシー」参照）

    戻り値: (出力パス, 取り込み元ファイル名 or None, 件数, 作成したか)
    空 JSON を作った場合は (出力パス, None, 0, True)。
    再作成しなかった場合は (出力パス, ファイル名, 既存の件数, False)。
    """
    output = Path(output)
    source = find_latest_staff_conditions_xlsx(folder)
    if source is None:
        _write_empty_json(output)
        return output, None, 0, True
    if output.exists() and (
        output.stat().st_mtime >= source.stat().st_mtime
    ):
        existing = _count_existing_records(output)
        if existing is not None:
            return output, source.name, existing, False
    records = staff_dataframe_to_records(
        read_staff_conditions(source),
        year_month=_parse_year_month(source),
    )
    save_staff_conditions(output, records)
    return output, source.name, len(records), True


def create_staff_conditions_json_all_months(
    folder=DEFAULT_FOLDER, output=DEFAULT_OUTPUT
):
    """過去の xlsx を可能な限りすべて取り込み、1つの JSON を作る。

    編集アプリの初回起動時に使う。フォルダ内のスタッフ条件 xlsx を
    年月ごとに1ファイルずつ読み、各レコードにその年月を設定して、
    全月分をまとめて保存する。

    - ファイル名から年月が読めないファイルは、どの月のデータか
      判断できないため取り込まない（読み飛ばしとして返す）
    - 読み込みに失敗したファイルも、全体を止めずに読み飛ばす
    - 1件も取り込めなかった場合は、ファイルを作成しない
      （空の JSON を作ってしまうと、アプリ側で「実データあり」と
      誤認して見本表示に進めなくなるため。次回起動時に再挑戦できる）

    戻り値: (出力パス, 取り込み一覧, 読み飛ばし一覧)
    取り込み一覧は (年月文字列 or None, ファイル名, 件数) のリスト
    （年月順）。読み飛ばし一覧はファイル名のリスト。
    """
    output = Path(output)
    by_month, undated = find_all_staff_conditions_xlsx(folder)
    skipped = [path.name for path in undated]

    if not by_month:
        if not undated:
            return output, [], []
        # 年月が読めるファイルは無いが、年月不明のファイルだけがある
        # 場合は、最新の1つだけを年月未設定で取り込む（従来の保険）。
        # 取り込めたファイルは読み飛ばし一覧から除く。
        source = find_latest_staff_conditions_xlsx(folder)
        try:
            records = staff_dataframe_to_records(
                read_staff_conditions(source)
            )
            save_staff_conditions(output, records)
        except Exception:
            return output, [], skipped
        skipped = [name for name in skipped if name != source.name]
        return output, [(None, source.name, len(records))], skipped

    records = []
    imported = []
    for year_month in sorted(by_month):
        source = by_month[year_month]
        try:
            month_records = staff_dataframe_to_records(
                read_staff_conditions(source), year_month=year_month
            )
        except Exception:
            skipped.append(source.name)
            continue
        records.extend(month_records)
        imported.append(
            (_format_year_month(year_month), source.name, len(month_records))
        )
    if not imported:
        return output, [], skipped
    save_staff_conditions(output, records)
    return output, imported, skipped


def append_missing_months_from_xlsx(
    folder=DEFAULT_FOLDER, output=DEFAULT_OUTPUT
):
    """既存JSONに無い月だけを、フォルダ内の xlsx から追記する（#232）。

    編集アプリの起動時に使う。既にある月のレコードは一切
    上書きしない（アプリで編集済みのデータを守るため）。
    JSON が無い場合は何もしない（初回取り込みの担当）。

    戻り値: (出力パス, 追記一覧, 読み飛ばし一覧)
    追記一覧は (年月文字列, ファイル名, 件数) のリスト（年月順）。
    """
    output = Path(output)
    if not output.exists():
        return output, [], []
    existing = load_staff_conditions(output)
    existing_months = {
        record.get("年月") for record in existing if record.get("年月")
    }
    by_month, undated = find_all_staff_conditions_xlsx(folder)
    skipped = [path.name for path in undated]
    records = list(existing)
    imported = []
    for year_month in sorted(by_month):
        if _format_year_month(year_month) in existing_months:
            continue
        source = by_month[year_month]
        try:
            month_records = staff_dataframe_to_records(
                read_staff_conditions(source), year_month=year_month
            )
        except Exception:
            skipped.append(source.name)
            continue
        records.extend(month_records)
        imported.append(
            (_format_year_month(year_month), source.name, len(month_records))
        )
    if imported:
        save_staff_conditions(output, records)
    return output, imported, skipped


if __name__ == "__main__":
    # 単体実行時: 既定のフォルダ・出力先で JSON を作成し、結果を表示する。
    output_path, source_name, count, created = create_staff_conditions_json()
    if source_name is None:
        print(f"対象のxlsxが無いため、空のJSONを作成しました: {output_path}")
    elif not created:
        print(
            f"既存のJSONの方が新しいため、再作成しませんでした"
            f"（{count}名）: {output_path}"
        )
    else:
        print(f"{source_name} から {count}名を取り込みました: {output_path}")
