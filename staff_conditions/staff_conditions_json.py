"""スタッフ条件を JSON ファイルで保持するためのモジュール（#152）。

【このモジュールの役割】
スタッフ条件（誰が・どのフロアに所属し・当直や各チームの対象か、といった
勤務表作成の前提データ）を、Excel ファイルではなく JSON ファイルで
保持するための読み書きを担当する。

【なぜ Excel ではなく JSON なのか】
スタッフ条件の保存形式は JSON を正とする（2026-11-21 方針決定）。
従来の運用は「Mac で作成したスタッフ条件.xlsx をコピーして Windows PC
で使う」というものだったが、Mac で作った Excel を Windows で編集して
から最適化に使うと「スタッフ名が重複している」というエラーが出ること
があった。原因は、Excel の往復で名前の中に目に見えない差異
（半角/全角スペースの違い、前後の空白、Unicode の正規化形の違いなど）
が混入し、見た目は同じ名前が別物として扱われることだと考えられる。

JSON であれば:
- テキスト形式で文字コードも UTF-8 に固定されるため、OS 間の差異が
  入り込みにくい
- 真偽値（true/false）や数値などの型が保持される（Excel から読み込むと
  文字列化されてしまい、正規化処理が各所で必要になっていた）
- ファイルの中身をそのまま目で確認でき、変更差分も追いやすい

【JSON ファイルの形式】
    {
      "version": 2,
      "staff": [
        {"年月": "2026-12", "Name": "山田　太郎", "表示名": "山田",
         "当直": false, ...},
        ...
      ]
    }
- "version" は形式の版数。形式を変更したら版数を上げる
- "staff" はスタッフ1名を1つの辞書（オブジェクト）とするリスト。
  各辞書のキー（列）は下記の COLUMNS 定義と過不足なく一致させる
- 空データ（スタッフ0名）のファイルは、変換モジュール
  （convert_staff_conditions.py）が "columns" キーを追加して列名だけを
  記録することがある。読み込み側は "columns" キーがあっても無視する

【年月と「1ファイルで全月を管理する」方針】（2026-12-01 決定）
    バージョン2で、各レコードに「年月」列（"2026-12" のような文字列）
    を追加した。スタッフ条件は月ごとにファイルへ分けるのではなく、
    1つの JSON ファイルに全月分のレコードを入れて管理する。
    編集アプリ（app.py）は年月で表示期間を切り替えて使う。
- 同じスタッフが月ごとに別のレコードとして存在してよい。
  そのため名前の重複チェックは「名前＋年月」の組み合わせで行う
- 年月が未設定（None）のレコードも許す（xlsx から取り込んだ直後など）。
  未設定同士では、同じ名前は従来どおり重複として扱う
- バージョン1のファイル（年月列が無い）は、読み込み時に年月=None を
  補って取り込む（移行）。保存するとバージョン2で書き出される

【名前の正規化について】
保存・検証の前に、スタッフ名は normalize_name() で正規化する。
重複チェックも正規化後の名前で行うため、「山田　太郎」と「山田 太郎」
（半角スペース）のような、見た目が同じで表記だけ違う名前が混入しても
重複として検出できる。これが Excel 運用で起きた問題への直接の対策。

【このモジュールの範囲】
ここでは JSON の読み書きと検証だけを行う。最適化（mode1/mode2）への
接続（対象月のレコードを選んで DataFrame に変換する処理）は
optimizer/method/staff_conditions.py の read_staff_conditions が担う。
xlsx からの取り込みは convert_staff_conditions.py を参照。
"""
import json
import re
import unicodedata
from datetime import date
from pathlib import Path

SCHEMA_VERSION = 3

# バージョン3（#321）: 「RI」列を廃止し、RI担当は所属フロア
# （Floor・Floor2・Floor3）で管理するよう統一した。
# バージョン2のファイルは読み込み時に RI キーを取り除いて移行する

# スタッフ条件JSONの保存期間（#233）。レコードは年月ごとに増え続ける
# ため、保存期間を超えた古い月のレコードを起動時に削除する。
# 既定値は25か月（今月＋過去24か月）。編集アプリで変更でき、設定は
# JSONの "settings" キー（{"retention_months": か月数}）に保存する。
DEFAULT_RETENTION_MONTHS = 25
# 安全側の下限。1月作成では前年12月・前年1月（13か月前まで）の
# スタッフ条件を参照するため、設定がこれより短くても、13か月前より
# 新しいレコードは削除しない。
MIN_RETENTION_MONTHS = 13

# 年月の書式（"2026-12"）。月は 01〜12 の2桁にそろえることで、
# 文字列のまま並べ替えれば時系列順になる。
YEAR_MONTH_PATTERN = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")

# スタッフ条件の列定義。
#
# 現行のスタッフ条件.xlsx（実ファイル）の列名と並び順に合わせている。
# ただし先頭の「年月」だけは JSON 専用の列で、xlsx には存在しない
# （xlsx から取り込むときは未設定（None）で補完される）。
# 各列は次の情報を持つ:
#   name     : 列名（xlsx の見出し・JSON のキーと一致させる）
#   type     : "str"（文字列） / "bool"（真偽値） / "int"（整数）
#   optional : True なら None（未設定）を許す。
#              False の列が None のレコードは検証エラーになる。
#
# 【列の意味メモ】
#   年月         : そのレコードが対象とする月（"2026-12" 形式の文字列）。
#                  JSON 専用の列（xlsx には無い）。1ファイルに全月分の
#                  レコードを入れて管理するための列で、未設定（None）も許す
#   Name         : 氏名（姓名の間は全角スペース）。スタッフの識別子
#   旧姓         : 結婚等で名字が変わった場合の旧姓（#130・#70）。
#                  過去のシフト表に旧姓で載っている人を現姓と同一人物として
#                  集計・照合するために使う。変更が無ければ None
#   表示名       : 出勤表などでの短い表示名（名字のみ等）
#   同期変数     : 前月データ引き継ぎ用の数値（未設定なら None）
#   当直         : 当直に入るかどうか
#   当直月1回    : True の人は当直を月1回までに制限する（#175 で追加）
#   休職         : 休職中かどうか
#   Sex          : "M" / "F"
#   Floor        : 主所属フロア（文字列ラベル。例: "調剤" "化療" "外来"）
#   Floor2/Floor3: 兼務フロア（無ければ None）
#   主任以上     : 役職者かどうか（当直の月回数制限の自動判定に使う）
#   必須メンバー : 会議等の必須メンバー指定（未設定なら None）
#   緩和回診〜ICT: 各種チーム・回診・当番への所属フラグ
#   RI           : 列は無い（#321で廃止）。RI担当かどうかは所属
#                  フロア（Floor・Floor2・Floor3 のいずれかが "RI"）で
#                  判定する。RI優先度は従来どおり専用の列で管理する
#   RI優先度     : RI 担当の優先度（数値。未設定なら None）
#   日曜出勤     : 日曜・祝日に出勤するかどうか
COLUMNS = [
    {"name": "年月", "type": "str", "optional": True},
    {"name": "Name", "type": "str", "optional": False},
    {"name": "旧姓", "type": "str", "optional": True},
    {"name": "表示名", "type": "str", "optional": True},
    {"name": "同期変数", "type": "int", "optional": True},
    {"name": "表示順", "type": "int", "optional": True},
    {"name": "当直", "type": "bool", "optional": False},
    {"name": "当直月1回", "type": "bool", "optional": True},
    {"name": "休職", "type": "bool", "optional": False},
    {"name": "時短", "type": "bool", "optional": True},
    {"name": "Sex", "type": "str", "optional": False},
    {"name": "Floor", "type": "str", "optional": False},
    {"name": "Floor2", "type": "str", "optional": True},
    {"name": "Floor3", "type": "str", "optional": True},
    {"name": "主任以上", "type": "bool", "optional": False},
    {"name": "必須メンバー", "type": "bool", "optional": True},
    {"name": "緩和回診", "type": "bool", "optional": False},
    {"name": "心不全回診", "type": "bool", "optional": False},
    {"name": "ポリファーマシーチーム", "type": "bool", "optional": False},
    {"name": "実習", "type": "bool", "optional": False},
    {"name": "NST", "type": "bool", "optional": False},
    {"name": "マスター管理", "type": "bool", "optional": False},
    {"name": "RI優先度", "type": "int", "optional": True},
    {"name": "医薬品安全使用WG", "type": "bool", "optional": False},
    {"name": "認知症せん妄ラウンド", "type": "bool", "optional": False},
    {"name": "日曜出勤", "type": "bool", "optional": False},
    {"name": "感染管理,AST", "type": "bool", "optional": False},
    {"name": "ICT", "type": "bool", "optional": False},
]

COLUMN_NAMES = [column["name"] for column in COLUMNS]


def normalize_name(name):
    """スタッフ名を正規化して返す。

    見た目が同じ名前の表記ゆれを吸収するための処理で、次の3つを行う:
    1. Unicode 正規化（NFC）: 合成済み文字に統一する
       （例: 「ガ」を「カ＋濁点」の分解形ではなく1文字の形にする）
    2. 空白の統一: 半角スペース・タブ・全角スペースなど、あらゆる空白の
       連続を全角スペース1つに置き換える
    3. 前後の空白を取り除く

    例:
        "山田 太郎"（半角スペース）   → "山田　太郎"
        "　山田　　太郎　"（余分な空白）→ "山田　太郎"

    この正規化を通してから比較することで、Excel の往復で混入した
    不可視の差異があっても同一人物を同一として扱える。
    """
    normalized = unicodedata.normalize("NFC", str(name))
    normalized = re.sub(r"\s+", "　", normalized)
    return normalized.strip("　")


def validate_staff_list(staff_list):
    """スタッフ一覧（レコードのリスト）を検証する。

    問題があれば ValueError を送出する。チェック内容:
    - 各レコードの列が COLUMNS と過不足なく一致すること
      （列が足りない・未知の列がある場合はエラー）
    - optional でない列が None になっていないこと
    - 年月が設定されている場合は "2026-12" の書式であること
    - 「正規化後のスタッフ名＋年月」の組み合わせが重複していないこと
      （表記ゆれだけが違う同名も重複として検出する。
      年月が違えば同じ名前でも別レコードとして許す）

    保存時（save_staff_conditions）と読み込み時
    （load_staff_conditions）の両方から呼ばれるので、手で編集した
    JSON を読み込んだ場合でも、不正なデータがそのまま使われる
    ことはない。
    """
    seen_keys = {}
    for index, staff in enumerate(staff_list):
        missing = [name for name in COLUMN_NAMES if name not in staff]
        if missing:
            raise ValueError(f"{index + 1}件目: 列が不足しています: {missing}")
        extra = [name for name in staff if name not in COLUMN_NAMES]
        if extra:
            raise ValueError(f"{index + 1}件目: 未知の列があります: {extra}")
        for column in COLUMNS:
            if not column["optional"] and staff[column["name"]] is None:
                raise ValueError(
                    f"{index + 1}件目: {column['name']} が未設定です"
                )
        year_month = staff["年月"]
        if year_month is not None and not YEAR_MONTH_PATTERN.match(
            str(year_month)
        ):
            raise ValueError(
                f"{index + 1}件目: 年月 の書式が不正です: {year_month} "
                "（\"2026-12\" のように西暦4桁-月2桁で入力してください）"
            )
        key = (normalize_name(staff["Name"]), year_month)
        if key in seen_keys:
            raise ValueError(
                f"スタッフ名が重複しています: {staff['Name']} "
                f"（年月: {year_month}、"
                f"{seen_keys[key] + 1}件目と正規化後に一致）"
            )
        seen_keys[key] = index


def _read_settings(path):
    """JSONに保存された設定（"settings" キー）を読む。無ければ None。

    設定は保存期間（#233）など、スタッフのレコードとは別の情報。
    ファイルが無い・壊れている・設定が無い場合は None を返し、
    呼び出し側で既定値にフォールバックする。
    """
    path = Path(path)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    settings = data.get("settings") if isinstance(data, dict) else None
    return settings if isinstance(settings, dict) else None


def save_staff_conditions(path, staff_list, settings=None):
    """スタッフ一覧を検証してから JSON ファイルに保存する。

    保存形式は {"version": 版数, "staff": [...]}。
    ensure_ascii=False で日本語をそのまま書き出す（\\uXXXX 形式に
    しない）ため、テキストエディタで開いて目視確認できる。
    保存先のフォルダが無ければ作成する。

    settings（保存期間などの設定、#233）は、引数で渡された場合は
    その値を使い、省略された場合は既存ファイルの設定を引き継ぐ
    （編集アプリの通常保存で設定が消えないようにするため）。

    戻り値: 保存したパス（Path）
    """
    validate_staff_list(staff_list)
    if settings is None:
        settings = _read_settings(path)
    data = {"version": SCHEMA_VERSION, "staff": staff_list}
    if settings:
        data["settings"] = settings
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return path


def load_retention_months(path):
    """保存期間（か月数）を返す（#233）。

    JSONの settings.retention_months を読み、未設定や不正な値の
    ときは既定値（DEFAULT_RETENTION_MONTHS）にする。安全側の
    下限（MIN_RETENTION_MONTHS）より短い設定は下限まで切り上げる。
    """
    settings = _read_settings(path) or {}
    value = settings.get("retention_months")
    if isinstance(value, bool) or not isinstance(value, int):
        return DEFAULT_RETENTION_MONTHS
    return max(value, MIN_RETENTION_MONTHS)


def save_retention_months(path, retention_months):
    """保存期間（か月数）をJSONの設定に保存する（#233）。

    スタッフのレコードはそのまま保持し、settings だけを差し替える。
    下限より短い値は下限に切り上げて保存する。
    戻り値: 実際に保存した保存期間（か月数）
    """
    retention_months = max(int(retention_months), MIN_RETENTION_MONTHS)
    staff_list = load_staff_conditions(path)
    save_staff_conditions(
        path, staff_list, settings={"retention_months": retention_months}
    )
    return retention_months


def _month_index(year_month):
    """年月 "2026-12" を通し月番号（年×12＋月）に変換する。

    書式が不正な場合と None の場合は None を返す。
    """
    if not isinstance(year_month, str):
        return None
    if not YEAR_MONTH_PATTERN.match(year_month):
        return None
    year, month = year_month.split("-")
    return int(year) * 12 + int(month)


def prune_old_staff_records(path, retention_months=None, today=None):
    """保存期間を超えた古い月のレコードを削除する（#233）。

    保持するのは「今月から数えて保存期間か月分」のレコード。
    安全のため、次のレコードは保存期間の設定にかかわらず残す:
    - MIN_RETENTION_MONTHS か月分より新しいレコード（1月作成で
      必要な前年12月・前年1月の参照を守るため）
    - 今月・翌月など未来のレコード
    - 年月が未設定（None）や書式不正のレコード（古さを判定できない）

    retention_months を省略すると、JSONの設定（無ければ既定値）を
    使う。today はテスト用に「今月」を差し替えるためのもので、
    省略時は実行日の年月を使う。

    戻り値: 削除した件数を年月ごとにまとめた辞書
    （{"2024-11": 52, ...} の形。削除が無ければ空の辞書）
    """
    path = Path(path)
    if not path.exists():
        return {}
    if retention_months is None:
        retention_months = load_retention_months(path)
    effective = max(int(retention_months), MIN_RETENTION_MONTHS)
    if today is None:
        today = date.today()
    current_index = today.year * 12 + today.month
    cutoff_index = current_index - (effective - 1)

    staff_list = load_staff_conditions(path)
    kept = []
    removed = {}
    for record in staff_list:
        index = _month_index(record.get("年月"))
        if index is not None and index < cutoff_index:
            removed[record["年月"]] = removed.get(record["年月"], 0) + 1
        else:
            kept.append(record)
    if removed:
        save_staff_conditions(path, kept)
    return dict(sorted(removed.items()))


def _migrate_version1(staff_list):
    """バージョン1のレコード列を、バージョン2の形に移行して返す。

    バージョン1には「年月」列が無いため、年月=None を補い、
    キーの並びを COLUMNS の定義順にそろえる。
    年月は後から編集アプリ等で設定する想定で、ここでは値を
    推測して入れない（どの月のデータかはファイル名などからは
    確実には決められないため）。
    """
    migrated = []
    for staff in staff_list:
        record = {"年月": None}
        record.update(staff)
        migrated.append(
            {name: record[name] for name in COLUMN_NAMES}
        )
    return migrated


def _migrate_version2(staff_list):
    """バージョン2のレコード列を、バージョン3の形に移行して返す。

    バージョン3では「RI」列を廃止した（#321: RI担当は所属フロアで
    管理する）。RI キーを取り除き、キーの並びを COLUMNS の定義順に
    そろえる。RI の値は移行先では使わない（フロア側の登録が正）。
    """
    migrated = []
    for staff in staff_list:
        record = {name: value for name, value in staff.items()
                  if name != "RI"}
        migrated.append(
            {name: record[name] for name in COLUMN_NAMES
             if name in record}
        )
    return migrated


def load_staff_conditions(path):
    """JSON ファイルからスタッフ一覧を読み込んで返す。

    - "version" が SCHEMA_VERSION（現行版）のファイルはそのまま読む
    - バージョン1のファイルは、年月=None を補って移行してから読む
      （_migrate_version1）
    - バージョン2のファイルは、廃止した「RI」列を取り除いて移行
      してから読む（_migrate_version2、#321）
    - それ以外の版数はエラーにする
      （形式変更に追随していない新しすぎるファイルの誤用防止）
    - 読み込んだ内容は validate_staff_list で検証する
    - 空データ用ファイルに付いている "columns" キーは無視する

    戻り値: スタッフ1名を表す辞書のリスト
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    version = data.get("version")
    if version == 1:
        staff_list = _migrate_version1(data["staff"])
    elif version == 2:
        staff_list = _migrate_version2(data["staff"])
    elif version == SCHEMA_VERSION:
        staff_list = data["staff"]
    else:
        raise ValueError(
            f"未対応のバージョンです: {version} "
            f"（対応バージョン: {SCHEMA_VERSION}）"
        )
    staff_list = _fill_missing_optional_columns(staff_list)
    validate_staff_list(staff_list)
    return staff_list


def _fill_missing_optional_columns(staff_list):
    """任意列（optional）のキーが無いレコードに None を補って返す（#241）。

    「時短」のような任意列を後から追加しても、列の無い既存JSONを
    そのまま読み込めるようにするための互換処理。任意列は
    「無くてもよい」列なので、不足は None（未設定）として扱う。
    必須列の不足はここでは補わず、validate_staff_list のエラーに
    任せる。キーの並びは COLUMNS の定義順にそろえる。
    """
    optional_names = [
        column["name"] for column in COLUMNS if column["optional"]
    ]
    filled = []
    for staff in staff_list:
        record = dict(staff)
        for name in optional_names:
            record.setdefault(name, None)
        ordered = {
            name: record[name] for name in COLUMN_NAMES if name in record
        }
        for name, value in record.items():
            if name not in ordered:
                ordered[name] = value
        filled.append(ordered)
    return filled


def _next_year_month(year_month):
    """「2026-12」の翌月「2027-01」を返す（年月文字列の繰り上げ）。"""
    year, month = (int(part) for part in year_month.split("-"))
    if month == 12:
        return f"{year + 1:04d}-01"
    return f"{year:04d}-{month + 1:02d}"


def _fiscal_year(year_month):
    """年月文字列「2026-12」の年度（4月始まり）を返す。

    例: 2026-04〜2027-03 は 2026 年度。同期変数は年度が
    替わるごとに+1されるため、コピー元とコピー先の年度差を
    数えるのに使う（#240）。
    """
    year, month = (int(part) for part in year_month.split("-"))
    return year if month >= 4 else year - 1


def _increment_sync_variable(record, increment):
    """レコードの同期変数に increment を足した複製を返す（#240）。

    同期変数が空欄・読めない値の場合はそのままにする
    （勝手に数値を埋めない）。整数として読める値は整数のまま
    返す（JSONに 3.0 のような小数を残さないため）。
    """
    copied = dict(record)
    sync = copied.get("同期変数")
    if isinstance(sync, bool) or sync is None:
        return copied
    try:
        value = float(sync)
    except (TypeError, ValueError):
        return copied
    value += increment
    copied["同期変数"] = int(value) if value.is_integer() else value
    return copied


def ensure_next_month_records(staff_list, today=None):
    """翌月分のレコードが無ければ、今月分をコピーして用意する（#231）。

    【背景】
    シフト作成（最適化）は対象月のレコードが無いとエラーになるため、
    翌月分のレコードは毎月手作業で用意する必要があった。シフト作成の
    準備は毎月12日ごろから始まるので、それ以降に編集アプリが起動
    したら、翌月分を自動で用意して手作業をなくす。

    【動作】
    - today（省略時は今日）の日が 12 日より前なら何もしない
    - 翌月のレコードが1件でもあれば何もしない（編集済みの内容を
      上書きしないため）
    - コピー元は今月のレコード。今月分が無ければ、年月が設定された
      レコードの中でいちばん新しい月を使う。年月の設定された
      レコードが1件も無ければ何もしない
    - コピーは年月を翌月に差し替えた複製で、元のリストの末尾に
      追加する（入力のリスト自体は変更しない）
    - コピー先がコピー元より後の年度になる場合（通常は3月分から
      4月分を作るとき）は、同期変数に年度差の分だけ+1する（#240）。
      3月に起動しなかった場合でも、4月分が無いまま5月分を
      3月分から作るときに+1が漏れないよう、コピー先が4月か
      どうかではなく年度差で判定する。同期変数が空欄の人は
      空欄のままにする

    戻り値: (レコードのリスト, 作成情報)。
    作成情報は作成した場合のみ
    {"source": コピー元の年月, "created": 作成した翌月,
     "count": 作成した件数, "sync_increment": 同期変数への加算分}
    で、作成しなかった場合は None。
    """
    if today is None:
        today = date.today()
    if today.day < 12:
        return staff_list, None
    current = f"{today.year:04d}-{today.month:02d}"
    next_month = _next_year_month(current)
    if any(record.get("年月") == next_month for record in staff_list):
        return staff_list, None
    dated_months = sorted(
        {record.get("年月") for record in staff_list if record.get("年月")}
    )
    if not dated_months:
        return staff_list, None
    source = current if current in dated_months else dated_months[-1]
    sync_increment = max(
        0, _fiscal_year(next_month) - _fiscal_year(source)
    )
    copied = [
        {
            **_increment_sync_variable(record, sync_increment),
            "年月": next_month,
        }
        for record in staff_list
        if record.get("年月") == source
    ]
    if not copied:
        return staff_list, None
    created = {
        "source": source,
        "created": next_month,
        "count": len(copied),
        "sync_increment": sync_increment,
    }
    return [*staff_list, *copied], created


def dummy_staff_list():
    """動作確認用のダミーデータ（架空のスタッフ3名）を返す。

    実在のスタッフとは無関係の名前・所属で、列の使い方の見本も兼ねる:
    - 山田　太郎: 部長（主任以上）。当直なし
    - 佐藤　花子: 化療フロア所属、ポリファーマシーチーム、当直あり
    - 鈴木　一郎: 調剤フロア所属、当直月1回=True の例
      （#175 の制限対象）

    年月は、複数月を1ファイルで管理する使い方の見本として、
    山田・佐藤を 2026-12、鈴木を 2027-01 にしてある
    （編集アプリの表示期間の切り替えを確認できる）。

    未指定の列は、bool 列は False、それ以外は None で埋める。
    """
    base = {column["name"]: None for column in COLUMNS}
    for column in COLUMNS:
        if column["type"] == "bool" and not column["optional"]:
            base[column["name"]] = False

    def make(**values):
        staff = dict(base)
        staff.update(values)
        return staff

    return [
        make(
            年月="2026-12",
            Name="山田　太郎", 表示名="山田", 同期変数=29,
            当直=False, 休職=False, Sex="M",
            Floor="部長", Floor2="医療安全・感染管理",
            主任以上=True, 医薬品安全使用WG=True,
        ),
        make(
            年月="2026-12",
            Name="佐藤　花子", 表示名="佐藤", 同期変数=18,
            当直=True, 休職=False, Sex="F",
            Floor="化療", Floor2="調剤",
            主任以上=True, 日曜出勤=True,
            ポリファーマシーチーム=True,
        ),
        make(
            年月="2027-01",
            Name="鈴木　一郎", 表示名="鈴木", 同期変数=None,
            当直=True, 当直月1回=True, 休職=False, Sex="M",
            Floor="調剤",
            主任以上=False, 日曜出勤=True,
        ),
    ]


if __name__ == "__main__":
    # 単体実行時の動作確認: ダミーデータでサンプル JSON を作成し、
    # そのまま読み戻して件数を表示する。
    # サンプルは見本として Git 管理対象に含める（実データは含めない）。
    sample_path = Path(__file__).parent / "staff_conditions_sample.json"
    save_staff_conditions(sample_path, dummy_staff_list())
    print(f"ダミーデータを保存しました: {sample_path}")
    loaded = load_staff_conditions(sample_path)
    print(f"読み込み確認: {len(loaded)}名")
