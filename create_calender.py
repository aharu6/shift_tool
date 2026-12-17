#カレンダー作成用のスクリプト
#mainから処理を分岐
#日付を横長に展開したcsvファイルを保存
#変形・整形・保存処理を担う
from pathlib import Path
from typing import List, Union
import calendar

import jpholiday
import pandas as pd
from pandas.api.types import is_integer

from optimizer.method.staff_name_matching import normalize_staff_name
from optimizer.method.calendar_dates import date_from_day_number
from optimizer.method.hope_dates import build_hope_day_column_map
from optimizer.method.half_day import parse_half_day
from config.hope_mapping import HOPE_MAPPING, normalize_hope_string


def _is_truthy_flag(value):
    """スタッフ条件の真偽値らしい値を bool に寄せて判定する。

    読み込み時の型統一（#47）を通ったスタッフ条件では bool に
    なっているが、テストなどから直接渡される場合に備えて、
    1・"TRUE"・"1" なども True として扱う。
    """
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().upper() in {"TRUE", "1"}
    try:
        return bool(value) and not pd.isna(value)
    except (TypeError, ValueError):
        return False


def _sort_weekly_names_by_display_order(week_df, staff_info):
    """週間表の各セル内の名前をmode2の表示順に並べ替える（#181）。

    セル内の名前は表示名に変換され、装飾（「(時短)」、半休、
    「AM」「PM」接頭辞など）が付いているため、装飾を取り除いた
    名前でスタッフ条件を引き、_mode2_display_sort_key の規則で
    並べ替える。スタッフ条件に無い名前は最後に元の並びで残す。
    staff_info が無い場合は何もしない。
    """
    if staff_info is None:
        return week_df
    lookup = {}
    for name, row in staff_info.iterrows():
        lookup[str(name)] = row
        display = row.get('表示名')
        if isinstance(display, str) and display.strip():
            lookup[display.strip()] = row

    def cell_key(item):
        position, line = item
        row = lookup.get(_weekly_base_name(line))
        return _mode2_display_sort_key(row, position)

    week_df = week_df.copy()
    for row_label in week_df.index:
        for column in week_df.columns:
            cell = week_df.loc[row_label, column]
            if pd.isna(cell) or "\n" not in str(cell):
                continue
            lines = str(cell).split("\n")
            week_df.loc[row_label, column] = "\n".join(
                line for _, line in sorted(enumerate(lines), key=cell_key)
            )
    return week_df


def _weekly_base_name(name):
    """週間表の表示名から、同一人物の判定に使う素の名前を取り出す（#311）。

    週間表の名前には、調剤室行の「AM」「PM」接頭辞（監査に入る人の
    残り半日の表示）、「(時短)」、半休の「（AM休）」「（PM休）」、
    当直の「 ◎」などの装飾が付く。補充者の候補判定では、これらを
    取り除いた名前で同一人物かどうかを比べる。
    """
    text = str(name).strip()
    for prefix in ("AM", "PM"):
        if text.startswith(prefix) and len(text) > len(prefix):
            text = text[len(prefix):]
            break
    text = text.replace(" ◎", "")
    if text.endswith("◎"):
        # 時短者が当直の日の「Name◎」表記（#344）
        text = text[:-1]
    for decoration in ("（AM休）", "（PM休）", "(時短)"):
        text = text.replace(decoration, "")
    return text.strip()


def _oncall_display_name(name):
    """当直担当・当直相方の行の表示名に二重丸を付ける（#344）。

    通常は「Name ◎」と空白を挟んで付ける。時短スタッフは当直の日は
    夜まで残るため「(時短)」の注記を外し、「Name◎」と表示する。
    半休の装飾（「（AM休）」など）が付いている場合は、注記だけを
    外して「Name（AM休） ◎」とする。
    """
    text = str(name)
    if "(時短)" not in text:
        return f"{text} ◎"
    text = text.replace("(時短)", "")
    if text.endswith("）"):
        return f"{text} ◎"
    return f"{text}◎"


def _add_jitan_audit_supplements(week_df):
    """時短の監査者に補充者を併記する（#311）。

    時短者の勤務は9:00〜16:00で、監査の時間帯のうち8:30〜9:00と
    16:00〜17:00が空くため、その不足時間帯だけを担う補充者を、
    その日の調剤室担当者から選んで監査欄に併記する。

    - 対象は監査AM・監査PMの両方で、監査者が時短者（名前に
      「(時短)」が付いている）のときだけ付ける
    - 補充者の候補は、その日の調剤室担当者のうち非時短の人。
      時短者本人と、もう一方の監査担当者は除く。対象の時間帯が
      半休の人も除く（午前監査なら（AM休）、午後監査なら（PM休））
    - 優先順位は、その週の補充回数が少ない順。同数なら調剤室欄の
      並び順
    - 補充できる人がいない日は、時短者の名前だけのままにする
    - 表記は、午前監査は「補充者 → 時短者」、午後監査は
      「時短者 → 補充者」（補充者が担う時間帯側に置く）
    - 補充者の名前は調剤室欄にも残る（この関数は監査欄だけを書き換える）

    引数はピボット済みの週間表（行=専属業務、列=日付）。
    書き換えた表を返す。
    """
    if "調剤室" not in week_df.index:
        return week_df
    audit_rows = [row for row in ("監査_AM", "監査_PM") if row in week_df.index]
    if not audit_rows:
        return week_df
    week_df = week_df.copy()
    supplement_counts = {}
    for column in week_df.columns:
        dispensing_cell = week_df.loc["調剤室", column]
        if pd.isna(dispensing_cell):
            continue
        dispensing_names = [
            line.strip()
            for line in str(dispensing_cell).split("\n")
            if line.strip()
        ]
        auditor_bases = {}
        for row in audit_rows:
            cell = week_df.loc[row, column]
            if pd.isna(cell) or not str(cell).strip():
                continue
            auditor_bases[row] = _weekly_base_name(str(cell).split("\n")[0])
        for row in audit_rows:
            cell = week_df.loc[row, column]
            if pd.isna(cell) or "(時短)" not in str(cell):
                continue
            auditor_text = str(cell).strip()
            auditor_base = auditor_bases.get(row, "")
            other_auditor = next(
                (
                    base
                    for other_row, base in auditor_bases.items()
                    if other_row != row
                ),
                "",
            )
            half_off = "（AM休）" if row == "監査_AM" else "（PM休）"
            candidates = []
            for line in dispensing_names:
                if half_off in line:
                    continue
                base = _weekly_base_name(line)
                if not base or base in (auditor_base, other_auditor):
                    continue
                if "(時短)" in line:
                    continue
                if base not in candidates:
                    candidates.append(base)
            if not candidates:
                continue
            chosen = min(
                candidates,
                key=lambda base: (
                    supplement_counts.get(base, 0),
                    candidates.index(base),
                ),
            )
            supplement_counts[chosen] = supplement_counts.get(chosen, 0) + 1
            if row == "監査_AM":
                week_df.loc[row, column] = f"{chosen} → {auditor_text}"
            else:
                week_df.loc[row, column] = f"{auditor_text} → {chosen}"
    return week_df


def _hope_codes(value):
    """希望文字列（正規化済み）に対応する希望コードのリストを返す。"""
    code = HOPE_MAPPING.get(value)
    if code is None:
        return []
    return code if isinstance(code, list) else [code]


def _full_day_display_hope(value, work_status):
    """終日希望の転記可否と表示文字列を決める（#170、表示統一は#35）。

    - 当直不可のみ（×・当×・当直不可）、当直希望のみ（◎・当・当直）、
      希望なし（なし）は転記しない。当直不可を出勤した日に書くと
      mode2 が休みと誤読するためで、当直希望は実際の当直と
      区別がつかなくなるため
    - 出勤希望（出・出勤とその複合）は実際に出勤した日だけ転記し、
      出×・×出・出当×・出◎は「出」に統一する
    - 休暇種別は1文字に統一する（#35）: 休み（コード0）は「休」、
      育休（コード3）は「育」、慶弔休暇（コード5）は「慶」、
      指定休（コード14）は「指」。希望表に「指定休」と書かれた場合も
      「指」に統一する
    - 研修（コード6）は「研」、学会（コード11）は「学会」に統一する
    - それ以外の希望（有・産・特・夏など）はそのまま転記する
    """
    if value is None or not isinstance(value, str):
        return ' '
    normalized = normalize_hope_string(value)
    if not isinstance(normalized, str) or normalized == '':
        return ' '
    if normalized == '指定休':
        return '指'
    codes = _hope_codes(normalized)
    if codes in ([2], [7], [8]):
        return ' '
    if 1 in codes:
        if work_status != '出勤':
            return ' '
        return normalized if codes == [1] else '出'
    if codes == [0]:
        return '休'
    if codes == [3]:
        return '育'
    if codes == [5]:
        return '慶'
    if codes == [14]:
        return '指'
    if codes == [6]:
        return '研'
    if codes == [11]:
        return '学会'
    if 17 in codes and normalized.endswith('可'):
        # 明け許容（#301）の「可」は申請時の注記なので、確定した
        # 休みの表示からは外し、休みの種類だけを出す
        return normalized[:-1]
    return normalized


def _period_display_mark(am_work, pm_work, raw_hope):
    """AM勤務/PM勤務が分かれる日に出勤表へ出す半日の印を組み立てる。

    休む側の時間帯は希望の休暇種別（有・夏など）を使い、
    希望に種別がない場合は「指」とする。半日でない日は None を返す。
    """
    if am_work is None or pm_work is None or am_work == pm_work:
        return None
    half = parse_half_day(raw_hope)
    kinds = half[1] if half is not None else {}
    if am_work:
        return f"AM出PM{kinds.get('PM', '指')}"
    return f"AM{kinds.get('AM', '指')}PM出"


def _half_day_red_parts(mark, raw_hope):
    """半日の印のうち、希望で指定された時間帯の部分を返す。

    例: 希望「PM出」で印が「AM出PM出」なら ['PM出']。
    希望・印のどちらかが半日形式でなければ None を返す。
    """
    if not isinstance(mark, str) or not mark:
        return None
    try:
        if parse_half_day(mark) is None or parse_half_day(raw_hope) is None:
            return None
    except (ValueError, TypeError):
        return None
    hope_text = normalize_hope_string(raw_hope)
    if not isinstance(hope_text, str):
        return None
    idx = mark.find('PM', 2)
    if idx < 0:
        return None
    parts = []
    if 'AM' in hope_text:
        parts.append(mark[:idx])
    if 'PM' in hope_text:
        parts.append(mark[idx:])
    return parts or None


def _rich_text_with_red(value, red_parts):
    """文字列の一部だけを赤字にしたリッチテキストを作る。

    red_parts が表示順に見つからない場合は None（全体を赤字にする）。
    """
    from openpyxl.cell.rich_text import CellRichText, TextBlock
    from openpyxl.cell.text import InlineFont

    blocks = []
    rest = value
    for part in red_parts:
        idx = rest.find(part)
        if idx < 0:
            return None
        if idx > 0:
            blocks.append(TextBlock(InlineFont(), rest[:idx]))
        blocks.append(TextBlock(InlineFont(color='FFFF0000'), part))
        rest = rest[idx + len(part):]
    if rest:
        blocks.append(TextBlock(InlineFont(), rest))
    return CellRichText(*blocks)


def _apply_weekly_appearance(excel_path, holidays=()):
    """週間予定表の見た目を実物の週間表に合わせる。

    セル内の複数名は改行で連結されているため折り返しを付ける
    （#218）。フォントはＭＳ Ｐゴシック11pt、
    名前は中央揃え、日曜・祝日の見出しだけをグレーにする。
    病棟行は1人1行に展開済みで、見出しセルを縦に結合し、
    行間を点線、セクションの区切りを二重線にする。
    ファイルが存在しない場合は何もしない。
    """
    if not Path(excel_path).exists():
        return
    import datetime
    import re

    from openpyxl import load_workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    holiday_month_days = set()
    for holiday in holidays or []:
        value = holiday[0] if isinstance(holiday, tuple) and holiday else holiday
        if isinstance(value, (datetime.date, datetime.datetime)):
            holiday_month_days.add((value.month, value.day))

    workbook = load_workbook(excel_path, rich_text=True)
    for sheet in workbook.worksheets:
        _apply_weekly_appearance_sheet(sheet, holiday_month_days)
    workbook.save(excel_path)


def _apply_weekly_appearance_sheet(sheet, holiday_month_days):
    """週間表1シート分の見た目を整える（#381で複数シート対応）。"""
    import re

    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    max_row = sheet.max_row
    max_column = sheet.max_column
    # A1の「専属業務」は実物では空欄
    sheet.cell(row=1, column=1).value = None

    sheet.column_dimensions['A'].width = 20
    for column in range(2, max_column + 1):
        sheet.column_dimensions[get_column_letter(column)].width = 15

    # 病棟行の見出し（空欄が続く行）を縦に結合する
    row = 2
    while row <= max_row:
        if sheet.cell(row=row, column=1).value:
            end = row
            while (
                end + 1 <= max_row
                and not sheet.cell(row=end + 1, column=1).value
            ):
                end += 1
            if end > row:
                sheet.merge_cells(
                    start_row=row, start_column=1, end_row=end, end_column=1
                )
            row = end + 1
        else:
            row += 1

    grey_fill = PatternFill(fill_type='solid', fgColor='FFBFBFBF')
    grey_columns = set()
    for column in range(2, max_column + 1):
        header = str(sheet.cell(row=1, column=column).value or '')
        match = re.match(r'(\d{1,2})月(\d{1,2})日', header)
        month_day = (
            (int(match.group(1)), int(match.group(2))) if match else None
        )
        if '（日）' in header or month_day in holiday_month_days:
            grey_columns.add(column)

    thin = Side(style='thin')
    medium = Side(style='medium')
    double = Side(style='double')
    dashed = Side(style='dashed')
    for row in range(1, max_row + 1):
        label = str(sheet.cell(row=row, column=1).value or '')
        max_lines = 1
        for column in range(2, max_column + 1):
            value = sheet.cell(row=row, column=column).value
            if value is not None:
                max_lines = max(max_lines, str(value).count('\n') + 1)
        if row == 1:
            sheet.row_dimensions[row].height = 18
        elif label.startswith('監査'):
            sheet.row_dimensions[row].height = 15
        elif label == 'その他':
            # 最下段のまとめ行は小さいフォントに合わせる（#372）
            sheet.row_dimensions[row].height = max(15, max_lines * 12)
        elif not label:
            # 病棟の1人1行
            sheet.row_dimensions[row].height = 15
        else:
            sheet.row_dimensions[row].height = max(18, max_lines * 15)
        # 次の行が見出し空欄なら病棟の途中行で、下罫線は点線
        next_label = (
            str(sheet.cell(row=row + 1, column=1).value or '')
            if row < max_row else None
        )
        in_ward = row > 1 and (not label or next_label == '')
        for column in range(1, max_column + 1):
            cell = sheet.cell(row=row, column=column)
            if label == 'その他':
                # 最下段のまとめ行はフォントを小さくする（#372）。
                # 中央揃えは全セル共通の設定で付く
                font_size = 9
            elif column == 1:
                font_size = 10
            else:
                font_size = 11
            cell.font = Font(name='ＭＳ Ｐゴシック', size=font_size)
            cell.alignment = Alignment(
                horizontal='center', vertical='center', wrap_text=True
            )
            if row == 1:
                bottom = thin
            elif row == max_row:
                bottom = medium
            elif in_ward and next_label == '':
                bottom = dashed
            else:
                bottom = double
            cell.border = Border(
                left=medium if column == 1 else thin,
                right=medium if column in (1, max_column) else thin,
                top=medium if row == 1 else thin,
                bottom=bottom,
            )
            if row == 1 and column in grey_columns:
                cell.fill = grey_fill

    sheet.page_setup.orientation = 'landscape'
    sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 1
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_margins.left = 0.25
    sheet.page_margins.right = 0.25
    sheet.page_margins.top = 0.4
    sheet.page_margins.bottom = 0.4


def _apply_weekly_wrap_text(excel_path):
    """週間予定表の見た目調整（旧名、互換用）。"""
    _apply_weekly_appearance(excel_path)


def _day_to_column(sheet, columns=None):
    """日番号（通し番号）→列番号の対応を作る。

    columns（書き出される表の列ラベルを並び順どおりに並べたリスト）が
    渡された場合は、列の位置から対応付ける。表示ラベルは翌月分が
    1・2・3 のように当月の日と重複するうえ（#247）、月間表では
    集計列が日付列の途中に挟まるため（#263）、ラベルの値からは
    対応付けできない。
    columns が無い場合は、1行目の整数ラベルをそのまま通し番号と
    みなす（従来形式のファイル用）。
    """
    if columns is not None:
        # 表示ラベルは翌月分が当月と重複するので、整数ラベルの
        # 並び順から通し番号を振る（ラベル値をキーにすると
        # 当月1〜3日の列が翌月分に上書きされてしまう）
        result = {}
        day = 1
        for position, label in enumerate(columns):
            if is_integer(label):
                result[day] = position + 1
                day += 1
        return result
    return {
        cell.value: cell.column
        for cell in sheet[1]
        if isinstance(cell.value, int)
    }


def _apply_weekend_fills(excel_path, year, month, holidays, columns=None):
    """土曜列に青、日曜・祝日列にピンクの背景色を付ける（#78）。

    職場の決定済み勤務表の色付けに合わせる:
    - 土曜日: 67D5EB（青）
    - 日曜日と祝日: FF97C1（ピンク）
    - 年末年始（12月30日〜1月3日）は病院の休業日のため、
      祝日リストに無くてもピンクにする
    - 土曜日が祝日・年末年始と重なる場合はピンクを優先する
    （例: 年末年始の1月2日が土曜日でもピンクになる）

    1行目が日番号行、2行目が曜日行、3行目以降がスタッフ行という
    出勤表の形式を前提とし、日列は全行に色を付ける。
    holidays は optimizer.holidays と同じ形式
    （datetime.date のリスト、または (date, 名称) タプル混在）を受ける。
    """
    if not Path(excel_path).exists():
        return
    import datetime

    from openpyxl import load_workbook
    from openpyxl.styles import PatternFill

    holiday_dates = set()
    for holiday in holidays or []:
        value = holiday[0] if isinstance(holiday, tuple) and holiday else holiday
        if isinstance(value, datetime.datetime):
            value = value.date()
        if isinstance(value, datetime.date):
            holiday_dates.add(value)

    saturday_fill = PatternFill(fill_type="solid", fgColor="FF67D5EB")
    holiday_fill = PatternFill(fill_type="solid", fgColor="FFFF97C1")

    # rich_text=True が必須。_apply_hope_red_font が作った半日希望の
    # リッチテキスト（赤字部分）を、読み込み直しで消さないため。
    workbook = load_workbook(excel_path, rich_text=True)
    sheet = workbook.active
    day_to_column = _day_to_column(sheet, columns)
    for day, column in day_to_column.items():
        target_date = date_from_day_number(year, month, day)
        is_year_end_closure = (
            (target_date.month == 12 and target_date.day >= 30)
            or (target_date.month == 1 and target_date.day <= 3)
        )
        if (
            target_date in holiday_dates
            or is_year_end_closure
            or target_date.weekday() == 6
        ):
            fill = holiday_fill
        elif target_date.weekday() == 5:
            fill = saturday_fill
        else:
            continue
        for row in sheet.iter_rows(min_col=column, max_col=column):
            row[0].fill = fill
    workbook.save(excel_path)


def _apply_hope_red_font(
    excel_path, red_cells, red_parts=None, columns=None, name_column=1
):
    """希望由来の表示セルに赤フォントを付ける（#176）。

    red_cells は (スタッフ名, 日番号) の集合で、セル全体を赤くする。
    red_parts は (スタッフ名, 日番号) → 赤くする部分文字列のリストで、
    半日希望のうち希望で指定された時間帯だけを赤くする場合に使う。
    1行目が日番号行、2行目が曜日行、3行目以降がスタッフ行という
    出勤表の形式を前提とする。name_column はスタッフ名の列番号で、
    先頭に空白列があるmode1月間表では2になる（#243）。
    """
    if not red_cells and not red_parts:
        return
    red_parts = red_parts or {}
    from openpyxl import load_workbook
    from openpyxl.styles import Font

    workbook = load_workbook(excel_path)
    sheet = workbook.active
    day_to_column = _day_to_column(sheet, columns)
    red_font = Font(color='FFFF0000')
    for row in sheet.iter_rows(min_row=3):
        if len(row) < name_column:
            continue
        name_cell = row[name_column - 1]
        name = name_cell.value
        if name is None:
            continue
        for day, column in day_to_column.items():
            key = (str(name), day)
            cell = sheet.cell(row=name_cell.row, column=column)
            if key in red_parts and isinstance(cell.value, str):
                rich = _rich_text_with_red(cell.value, red_parts[key])
                if rich is not None:
                    cell.value = rich
                    continue
                # 部分指定が合わなければ全体を赤くする
                cell.font = red_font
            elif key in red_cells:
                cell.font = red_font
    workbook.save(excel_path)


def _offrequest_label(offrequest_day):
    """指定休日数を「指定休：10日」の表示文字列にする。"""
    if offrequest_day is None:
        return None
    text = f'{float(offrequest_day):f}'.rstrip('0').rstrip('.')
    return f'指定休：{text}日'


def _mode1_mark_font_size(value):
    """mode1月間表の日付セルの印に付けるフォントサイズを返す（#235）。

    職場の決定済み勤務表では、1文字の印は11pt、「学会」「研修」
    「AM有」のような表示幅4の印は7pt、2行の「AM指\nPM有」は
    6ptだった。表示幅は全角を2、半角を1として数え、改行がある
    場合は最も長い行で判定する。対応は次のとおり。

    - 表示幅2以下: 11pt
    - 表示幅3〜4: 7pt（2行以上なら6pt）
    - 表示幅5〜6: 6pt
    - 表示幅7〜8: 5pt（例「AM出PM出」）
    - 表示幅9以上: 4pt（例「AM出PM出◎」）
    """
    import unicodedata

    text = '' if value is None else str(value)
    lines = text.splitlines() or ['']
    width = max(
        sum(
            2 if unicodedata.east_asian_width(char) in ('W', 'F') else 1
            for char in line
        )
        for line in lines
    )
    if width <= 2:
        return 11
    if width <= 4:
        return 6 if len(lines) > 1 else 7
    if width <= 6:
        return 6
    if width <= 8:
        return 5
    return 4


def _apply_monthly_appearance(excel_path, year, month, columns, count_columns=(), staff_floors=()):
    """月間表の見た目を職場の決定済み勤務表に合わせる（#243）。

    前提の表形式は、先頭が空白列、次がスタッフ名列、その後ろに
    日付列が並び、スタッフ行の下に空行を挟んで日付・曜日行を
    繰り返す形。フォントはＭＳ Ｐゴシック11pt（B1の月表示だけ
    太字）、行高は21pt（区切りの空行は8pt）、日付列幅は3.58で
    日付セルをほぼ正方形にし、名前列の両側など要所の罫線を
    太線（medium）にする。ただしA列の罫線は右側だけにする。
    日付セルの印は文字の表示幅に応じてフォントを小さくする
    （#235、_mode1_mark_font_size）。staff_floors（スタッフ行の
    並び順どおりのFloor ID）を渡すと、Floor所属が変わる境目の
    下罫線を太線にし、5F担当者の上に日付・曜日の行を繰り返す。
    赤字（#176）と土日色付け（#78）は
    先に付けておき、この関数では色を保ったまま書式だけ整える。
    """
    if not Path(excel_path).exists():
        return
    from copy import copy

    from openpyxl import load_workbook
    from openpyxl.cell.rich_text import CellRichText
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    workbook = load_workbook(excel_path, rich_text=True)
    sheet = workbook.active
    max_column = sheet.max_column
    day_to_column = _day_to_column(sheet, columns)

    # 5F担当者の上に日付・曜日の行を繰り返す（表の途中でも
    # 日付が分かるようにするため）。既に入っている場合は入れない。
    header_repeat_row = None
    if 5 in staff_floors:
        first_5f_row = 3 + list(staff_floors).index(5)
        already = (
            sheet.cell(row=first_5f_row, column=2).value is None
            and sheet.cell(row=first_5f_row, column=3).value == 1
        )
        if first_5f_row > 3 and not already:
            sheet.insert_rows(first_5f_row, 2)
            for column in day_to_column.values():
                for offset, source_row in enumerate((1, 2)):
                    source = sheet.cell(row=source_row, column=column)
                    target = sheet.cell(
                        row=first_5f_row + offset, column=column
                    )
                    target.value = source.value
                    target.fill = copy(source.fill)
            header_repeat_row = first_5f_row
        elif already:
            header_repeat_row = first_5f_row

    max_row = sheet.max_row
    separator_row = max_row - 2
    footer_date_row = max_row - 1
    footer_weekday_row = max_row
    staff_last_row = separator_row - 1
    # Floor所属の境目（次のスタッフとFloorが違う行）の下罫線を太くする。
    # 5Fの上に見出し行を入れた分、境目の行番号をずらす。
    floor_boundary_rows = set()
    for index in range(len(staff_floors) - 1):
        if staff_floors[index] != staff_floors[index + 1]:
            row = 3 + index
            if header_repeat_row is not None and row >= header_repeat_row:
                row += 2
            floor_boundary_rows.add(row)
    month_last_day = calendar.monthrange(year, month)[1]
    spillover_columns = [
        column for day, column in day_to_column.items() if day > month_last_day
    ]
    spillover_start = min(spillover_columns) if spillover_columns else None

    count_positions = [
        position + 1
        for position, label in enumerate(columns)
        if label in count_columns
    ]
    sheet.column_dimensions['A'].width = 2.87
    sheet.column_dimensions['B'].width = 12.87
    for column in day_to_column.values():
        sheet.column_dimensions[get_column_letter(column)].width = 3.58
    for column in count_positions:
        # 集計列も日付列と同じ幅にする
        sheet.column_dimensions[get_column_letter(column)].width = 3.58
    for row in range(1, max_row + 1):
        sheet.row_dimensions[row].height = 8 if row == separator_row else 21

    thin = Side(style='thin')
    medium = Side(style='medium')

    def border_for(row, column):
        # A列は右側の罫線だけを残す。
        if column == 1:
            return Border(right=medium)
        left = thin
        right = thin
        top = thin
        bottom = thin
        # 名前列（B列）の両側は太線。区切り行と下部見出しでは
        # 実物に合わせて左側・区切り行の右側を細線に戻す。
        if column == 2 and row <= staff_last_row:
            left = medium
            right = medium
        elif column == 2 and row >= footer_date_row:
            right = medium
        if column == 3 and row != separator_row:
            left = medium
        if spillover_start is not None and row != separator_row:
            if column == spillover_start:
                left = medium
            if column == spillover_start - 1:
                right = medium
        if count_positions and row != separator_row:
            if column == count_positions[0]:
                left = medium
            if column == count_positions[-1]:
                right = medium
        if row == 1 and column >= 2:
            top = medium
        if row == 2 and column >= 2:
            bottom = medium
        if header_repeat_row is not None and column >= 2:
            if row == header_repeat_row:
                top = medium
            if row == header_repeat_row + 1:
                bottom = medium
        if row == staff_last_row and column >= 2:
            bottom = medium
        if row in floor_boundary_rows and column >= 2:
            bottom = medium
        if row == separator_row and column >= 3:
            top = medium
            bottom = medium
        if row == footer_date_row and column >= 3:
            top = medium
        if row == footer_weekday_row and column >= 3:
            bottom = medium
        return Border(left=left, right=right, top=top, bottom=bottom)

    day_columns = set(day_to_column.values())
    for row in sheet.iter_rows(min_row=1, max_row=max_row, max_col=max_column):
        for cell in row:
            color = copy(cell.font.color) if cell.font else None
            if 3 <= cell.row <= staff_last_row and cell.column in day_columns:
                font_size = _mode1_mark_font_size(cell.value)
            elif cell.row == 1 and cell.column in count_positions:
                # 集計列は日付列と同じ幅なので見出しは小さくする
                font_size = 7
            else:
                font_size = 11
            cell.font = Font(
                name='ＭＳ Ｐゴシック',
                size=font_size,
                bold=(cell.row == 1 and cell.column == 2),
                color=color,
            )
            if isinstance(cell.value, CellRichText):
                for block in cell.value:
                    font = getattr(block, 'font', None)
                    if font is not None:
                        font.rFont = 'ＭＳ Ｐゴシック'
                        font.sz = font_size
            if cell.row == 1 and cell.column == 2:
                # B1の作成月（「12月」）はセルの中央に置く
                cell.alignment = Alignment(
                    horizontal='center', vertical='center'
                )
            elif cell.column <= 2:
                cell.alignment = Alignment(vertical='center')
            elif cell.row == 1 and cell.column in count_positions:
                cell.alignment = Alignment(
                    horizontal='center', vertical='center', wrap_text=True
                )
            else:
                cell.alignment = Alignment(horizontal='center', vertical='bottom')
            cell.border = border_for(cell.row, cell.column)
            if cell.row == separator_row:
                cell.fill = PatternFill(fill_type=None)

    sheet.page_setup.orientation = 'portrait'
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 1
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_margins.left = 0.25
    sheet.page_margins.right = 0.25
    sheet.page_margins.top = 0.75
    sheet.page_margins.bottom = 0.75
    workbook.save(excel_path)


def _apply_mode1_monthly_appearance(
    excel_path, year, month, columns, staff_floors=()
):
    """mode1月間表の見た目調整（集計列なし）。"""
    _apply_monthly_appearance(
        excel_path, year, month, columns, staff_floors=staff_floors
    )


def _calendar_dates_from_days(days: pd.Series, year: int, month: int) -> pd.Series:
    """対象月の通し日番号を実際の日付に変換する。"""
    numbers = pd.to_numeric(days, errors="raise")
    # 12月は出力用に翌1月5日（通し番号36）まで許す（#277）
    max_day = 36 if month == 12 else calendar.monthrange(year, month)[1]
    if numbers.isna().any() or ((numbers % 1) != 0).any() or not numbers.between(1, max_day).all():
        raise ValueError(f"{year}年{month}月の日付が不正です")
    return pd.Timestamp(year=year, month=month, day=1) + pd.to_timedelta(
        numbers.astype(int) - 1, unit="D"
    )


# mode1書き出し時のFloorグループ順（#244）:
# 部長 → 化療 → 課長 → DI → 1-2F → 3F → 4F → 5F → 調剤室 → 外来
_FLOOR_GROUP_ORDER = [10, 6, 13, 2, 1, 3, 4, 5, 8, 9]


def _staff_floor_ids(names, staff):
    """スタッフ名の並び順どおりにFloor IDのリストを返す。

    staff に無い名前やFloorが読めない人は None にする。
    月間表でFloor所属の境目に太線を引くために使う。
    """
    from config.floor_mapping import FLOOR_MAPPING

    floors = []
    for name in names:
        floor_id = None
        if staff is not None and name in staff.index:
            floor = staff.loc[name].get('Floor')
            if isinstance(floor, str):
                floor = FLOOR_MAPPING.get(floor.strip())
            try:
                floor_id = int(floor)
            except (TypeError, ValueError):
                floor_id = None
        floors.append(floor_id)
    return floors


def _sort_staff_names_for_display(names, staff, settings=None):
    """書き出し時の並び順にスタッフ名を並べ替える（#244）。

    Floorグループ順（_FLOOR_GROUP_ORDER）に並べ、グループ内は
    表示順が設定されていれば表示順の昇順を優先する（#369）。
    表示順が未設定の人はグループ内の後ろに、主任以上を先頭に、
    次いで同期変数の降順で並べる。同期変数が空欄の人はさらに
    後ろに回し、同条件では元の並びを保つ。
    グループ順に無いFloorの人は最後に元の並びで付け、staff に
    無い名前も最後に元の並びで付ける（欠けを出さないため）。
    """
    from config.display_settings import load_display_settings
    from config.floor_mapping import FLOOR_MAPPING

    if settings is None:
        settings = load_display_settings()
    floor_order = [
        FLOOR_MAPPING[name]
        for name in settings.get("floor_order", [])
        if name in FLOOR_MAPPING
    ] or list(_FLOOR_GROUP_ORDER)
    order_sign = 1 if settings.get("display_order_ascending", True) else -1
    sync_sign = -1 if settings.get("sync_descending", True) else 1

    def sort_key(item):
        position, name = item
        unknown = (
            len(floor_order) + 1, 1, 0.0, 0, 0, 0.0, position,
        )
        if staff is None or name not in staff.index:
            return unknown
        row = staff.loc[name]
        floor = row.get('Floor')
        if isinstance(floor, str):
            floor = FLOOR_MAPPING.get(floor.strip())
        try:
            floor_id = int(floor)
        except (TypeError, ValueError):
            floor_id = None
        group_rank = (
            floor_order.index(floor_id)
            if floor_id in floor_order
            else len(floor_order)
        )
        order = row.get('表示順')
        order_rank, order_value = 1, 0.0
        if not isinstance(order, bool):
            try:
                if order is not None and not pd.isna(order):
                    order_rank, order_value = 0, order_sign * float(order)
            except (TypeError, ValueError):
                pass
        senior_rank = 0 if row.get('主任以上') in (True, 1, 1.0) else 1
        sync = row.get('同期変数')
        sync_rank, sync_value = 1, 0.0
        if not isinstance(sync, bool):
            try:
                if sync is not None and not pd.isna(sync):
                    sync_rank, sync_value = 0, sync_sign * float(sync)
            except (TypeError, ValueError):
                pass
        return (
            group_rank, order_rank, order_value,
            senior_rank, sync_rank, sync_value, position,
        )

    return [name for _, name in sorted(enumerate(names), key=sort_key)]


def _sort_staff_names_by_sync(names, staff):
    """スタッフ名を全体で同期変数の降順に並べ替える。

    mode2月間表用（2026-12-05 本人指定）。Floor順や主任優先は
    付けず、同期変数が大きい人から並べる。同期変数が空欄・
    読めない人と staff に無い名前は最後に回し、同条件では
    元の並びを保つ。
    """
    def sort_key(item):
        position, name = item
        if staff is None or name not in staff.index:
            return (1, 0.0, position)
        sync = staff.loc[name].get('同期変数')
        if isinstance(sync, bool):
            return (1, 0.0, position)
        try:
            if sync is None or pd.isna(sync):
                return (1, 0.0, position)
            return (0, -float(sync), position)
        except (TypeError, ValueError):
            return (1, 0.0, position)

    return [name for _, name in sorted(enumerate(names), key=sort_key)]


def _mode2_display_sort_key(row, position, settings=None):
    """mode2表示順の並びキーを返す（#181）。

    並び規則（2026-12-09 本人決定）:
    1. スタッフ条件に「表示順」がある人は、表示順の昇順
    2. 表示順がない人は、その後ろに同期変数の降順（空欄は最後）
    3. それも同じなら、元の並び（position）を保つ

    row はスタッフ条件の1行（Series）。None の場合は「表示順も
    同期変数も無い」ものとして最後に回す。
    表示順・同期変数の向きは表示設定で変えられる（#378・#379）。
    """
    if settings is None:
        from config.display_settings import load_display_settings
        settings = load_display_settings()
    order_sign = 1 if settings.get("display_order_ascending", True) else -1
    sync_sign = -1 if settings.get("sync_descending", True) else 1
    if row is not None:
        order = row.get('表示順')
        if not isinstance(order, bool):
            try:
                if order is not None and not pd.isna(order):
                    return (0, order_sign * float(order), position)
            except (TypeError, ValueError):
                pass
        sync = row.get('同期変数')
        if not isinstance(sync, bool):
            try:
                if sync is not None and not pd.isna(sync):
                    return (1, 0, sync_sign * float(sync), position)
            except (TypeError, ValueError):
                pass
    return (1, 1, 0.0, position)


def _sort_staff_names_for_mode2(names, staff, settings=None):
    """スタッフ名をmode2の表示順に並べ替える（#181）。

    表示順がある人は表示順の昇順、ない人はその後ろに同期変数の
    降順で並べる。staff に無い名前は最後に元の並びで付ける。
    mode2月間表で使う（mode1月間表の並びは #244 のままで変えない）。
    """
    def sort_key(item):
        position, name = item
        row = None
        if staff is not None and name in staff.index:
            row = staff.loc[name]
        return _mode2_display_sort_key(row, position, settings)

    return [name for _, name in sorted(enumerate(names), key=sort_key)]


def _pivot_staff_day_wide(
    df: pd.DataFrame,
    value_column: Union[str, List[str]],
    fill_value: str,
) -> pd.DataFrame:
    """スタッフの入力順を維持したまま日付横持ちに変換する。"""
    name_column = 'Name' if 'Name' in df.columns else 'スタッフ'
    if name_column not in df.columns:
        raise KeyError("Nameまたはスタッフ列が必要です")

    staff_order = pd.Index(df[name_column].drop_duplicates())
    wide = df.pivot_table(
        index=name_column,
        columns='日付',
        values=value_column,
        aggfunc='first',
        fill_value=fill_value,
        sort=False,
    )
    min_day = int(df['日付'].min())
    max_day = int(df['日付'].max())
    wide = wide.reindex(index=staff_order, columns=range(min_day, max_day + 1), fill_value=fill_value)
    wide.index.name = 'Name'
    return wide


def _add_calendar_header_rows(
    wide: pd.DataFrame,
    weekdays: pd.Series,
    year: int = None,
    month: int = None,
    leading_blank_column: bool = False,
    month_label=None,
    offrequest_label=None,
    footer: bool = False,
) -> pd.DataFrame:
    """日付行・曜日行をスタッフ行の前に追加する。

    日付行のラベルは、year/month が渡された場合は実際の日付の「日」に
    する。12月のように翌月へはみ出す列（通し番号32以降）は翌月の
    日付として 32→1、33→2、34→3 のように表示する（#247）。
    year/month が省略された場合は通し番号のまま表示する。

    leading_blank_column が真の場合は先頭に空白列を足し、名前列の
    見出しを month_label（例「12月」）と offrequest_label
    （例「指定休：10日」）にする（#243）。footer が真の場合は
    スタッフ行の下に空行を挟んで日付・曜日行を繰り返す。
    """
    weekday_row = weekdays.reindex(wide.columns)
    if weekday_row.isna().any():
        missing_days = weekday_row[weekday_row.isna()].index.tolist()
        raise ValueError(f"曜日が設定されていない日付があります: {missing_days}")

    if year is not None and month is not None:
        day_labels = _calendar_dates_from_days(
            pd.Series(list(wide.columns)), year, month
        ).dt.day.tolist()
    else:
        day_labels = wide.columns.tolist()

    staff_rows = wide.reset_index()
    if leading_blank_column:
        staff_rows.insert(0, '', None)
        header_values = [
            [None, month_label, *day_labels],
            [None, offrequest_label, *weekday_row.tolist()],
        ]
    else:
        header_values = [
            ['Name', *day_labels],
            ['曜日', *weekday_row.tolist()],
        ]
    header_rows = pd.DataFrame(header_values, columns=staff_rows.columns)
    frame = pd.concat([header_rows, staff_rows], ignore_index=True)
    if footer:
        prefix = [None, None] if leading_blank_column else [None]
        footer_rows = pd.DataFrame(
            [
                [None] * len(staff_rows.columns),
                [*prefix, *day_labels],
                [*prefix, *weekday_row.tolist()],
            ],
            columns=staff_rows.columns,
        )
        frame = pd.concat([frame, footer_rows], ignore_index=True)
    return frame


class CalendarCreator:
    def save_results(
        self,
        df_result: pd.DataFrame,
        hope_list: pd.DataFrame,
        optimizer,
        year: int,
        month: int,
    ) -> None:
        _calendar_dates_from_days(df_result['日付'], year, month)
        result_days = pd.to_numeric(df_result['日付'], errors="raise").astype(int)
        max_day = int(result_days.max())
        hope_day_columns = build_hope_day_column_map(
            hope_list.columns, year, month, max_day
        )
        if month == 12:
            for day in sorted(day for day in set(result_days) if day > 31):
                if day not in hope_day_columns:
                    raise ValueError(f"希望表に対象期間の日付列がありません: 日付番号 {day}")

        result_dir = Path("result")
        result_dir.mkdir(exist_ok=True)# 結果保存用ディレクトリを作成
        result_dir_degug = result_dir / "debug"
        result_dir_degug.mkdir(exist_ok=True)# デバッグ用ディレクトリを作成
        #縦長データを保存 デバッグフォルダに保存
        df_result.to_csv(
            result_dir_degug / f'Shift_{year}_{month:02d}.csv',
            index=False,
            encoding='utf-8-sig',
        )
        
        #日付を横長に展開　デバッグフォルダに保存
        df_result_long = _pivot_staff_day_wide(
            df_result,
            value_column='当直',
            fill_value=' ',
        )
        df_result_long.to_csv(
            result_dir_degug / f'Shift_wide_{year}_{month:02d}.csv',
            index=True,
            encoding='utf-8-sig',
        )
        
        #当直を◎に変換
        df_result_cleaned = df_result.copy()
        df_result_cleaned['当直'] = df_result_cleaned.apply(
            lambda row: '◎' if '当直' in row['当直'] else ' ',
            axis=1,
        )
        #当直翌日に明け（○）を付与
        df_result_cleaned['明け'] = (
            df_result_cleaned.groupby('Name')['当直']
            .shift(1)
            .apply(lambda value: '○' if value == '◎' else ' ')
        )
        #前月最終日の当直者は今月1日も当直明け（○）とする（#114）
        #前日の当直が前月末で今月の結果に現れないため、上のshiftでは1日に○が付かない。
        #最適化側では1日は出勤不可になっているので、表示も明けに合わせる。
        prev_month_oncall_staff = getattr(
            optimizer, 'prev_month_oncall_staff_ids', set()
        ) or set()
        if prev_month_oncall_staff:
            def _oncall_name_key(value):
                """前月末当直者リストと結果の名前を突き合わせるキーを作る。"""
                return normalize_staff_name(value).removesuffix("(◎のみ)").strip()
            prev_month_oncall_keys = {
                _oncall_name_key(name) for name in prev_month_oncall_staff
            }
            day_one_mask = (
                pd.to_numeric(df_result_cleaned['日付'], errors='coerce') == 1
            ) & df_result_cleaned['Name'].map(_oncall_name_key).isin(
                prev_month_oncall_keys
            )
            df_result_cleaned.loc[day_one_mask, '明け'] = '○'
        #希望リストを縦長に変換
        #後に結合する用
        normalized_hope = hope_list[['Name', *hope_day_columns.values()]].rename(
            columns={column: day for day, column in hope_day_columns.items()}
        )
        df_hope = normalized_hope.melt(
            id_vars=['Name'],
            var_name='日付',
            value_name='希望内容',
        )

        #シフト結果と希望リストを結合するためのキーを作成
        #希望表の外来スタッフは「(◎のみ)」付きで記載されるため、
        #最適化側の normalize_name_index と同じく末尾の表記を取り除く
        def _name_key(value):
            return normalize_staff_name(value).removesuffix("(◎のみ)")

        shift_for_merge = df_result_cleaned.copy()
        shift_for_merge["_name_key"] = shift_for_merge["Name"].map(_name_key)
        shift_for_merge["_day_key"] = pd.to_numeric(
            shift_for_merge["日付"], errors="coerce"
        ).astype("Int64")

        #希望リストにも同様のキーを作成
        df_hope["_name_key"] = df_hope["Name"].map(_name_key)
        df_hope["_day_key"] = pd.to_numeric(
            df_hope["日付"], errors="coerce"
        ).astype("Int64")

        #シフト結果と希望リストをキーで結合
        df_merged = shift_for_merge.merge(
            df_hope[["_name_key", "_day_key", "希望内容"]],
            how="left",
            on=["_name_key", "_day_key"],
            validate="one_to_one",
        ).drop(columns=["_name_key", "_day_key"])

        #希望リストの内容を転記用に整える（#170）
        #転記前の希望は、当直希望が通った◎を赤くする判定（#176）に使う
        raw_hope_by_key = {}
        for _, merged_row in df_merged.iterrows():
            day_number = pd.to_numeric(merged_row['日付'], errors='coerce')
            if pd.isna(day_number):
                continue
            raw_hope_by_key[
                (str(merged_row['Name']), int(day_number))
            ] = merged_row['希望内容']
        def display_hope(row):
            value = row['希望内容']
            half_day = parse_half_day(value)
            if half_day is None:
                return _full_day_display_hope(value, row.get('勤務状態'))
            status = row.get('勤務状態')
            if status in {'出勤', '非出勤'}:
                works = any(half_day[0].values())
                if works != (status == '出勤'):
                    return ' '
            return value

        df_merged['希望内容'] = df_merged.apply(display_hope, axis=1)

        #各フロア情報を結合
        for floor_column in ['Floor', 'Floor2', 'Floor3']:
            df_result_cleaned = df_result_cleaned.merge(
                optimizer.staff[[floor_column]],
                how='left',
                left_on='Name',
                right_index=True,
            )
        #外来に所属するかのキーを設定
        df_result_cleaned['外来有無'] = df_result_cleaned.apply(
            lambda row: 9 in [
                floor for floor in [row['Floor'], row['Floor2'], row['Floor3']]
                if pd.notna(floor)
            ],
            axis=1,
        )
        #外来所属者の当直を制限
        df_result_cleaned['当直'] = df_result_cleaned.apply(
            lambda row: (
                row['当直']
                if not row['外来有無'] or row['当直'] in ['◎']
                else ''
            ),
            axis=1,
        )
        #シフト結果と希望リストを結合して縦長形式にする
        df_long = df_result_cleaned.merge(
            df_merged[['Name', '日付', '希望内容']],
            how='left',
            on=['Name', '日付'],
        )

        if '勤務状態' in df_merged.columns:
            df_merged['統合結果'] = df_merged.apply(
                lambda row: (
                    '◎' if row['当直'] == '◎' else
                    '1' if row['勤務状態'] == '出勤' else
                    '0' if row['勤務状態'] == '非出勤' else
                    ''
                ),
                axis=1,
            )
        else:
            df_merged['統合結果'] = df_merged.apply(
                lambda row: (
                    '◎' if row['当直'] == '◎' else
                    '1' if row['専属業務'] == 1 else
                    '0'
                ),
                axis=1,
            )
        
        #縦長形式の当直結果を保存
        oncall_columns = [
            'Name', '日付', '統合結果', '当直', '明け', '希望内容'
        ]
        if '勤務状態' in df_merged.columns:
            oncall_columns.append('勤務状態')
        else:
            oncall_columns.extend(['専属業務', '兼務業務'])
        oncall_result = df_merged[oncall_columns]
        oncall_result.to_csv(
            result_dir_degug / f'oncall_shift_long_{year}_{month:02d}.csv',
            index=False,
            encoding='utf-8-sig',
        )

        #希望由来の表示になるセル（#176で赤フォントを付ける）
        hope_red_cells = set()
        hope_red_parts = {}
        def format_oncall_display(row):
            hope = str(row.get('希望内容', '')).strip()
            time_value = row.get('勤務時間', '')
            time_mark = '' if pd.isna(time_value) else str(time_value).strip()
            day_number = pd.to_numeric(row.get('日付'), errors='coerce')
            name_day = (
                str(row.get('Name')),
                None if pd.isna(day_number) else int(day_number),
            )
            raw_codes = _hope_codes(
                normalize_hope_string(raw_hope_by_key.get(name_day))
            )
            #AM勤務/PM勤務が分かれる日は、その内訳を印にする（半日出力）
            am_value = row.get('AM勤務')
            pm_value = row.get('PM勤務')
            period_mark = _period_display_mark(
                None if am_value is None or pd.isna(am_value) else bool(am_value),
                None if pm_value is None or pd.isna(pm_value) else bool(pm_value),
                raw_hope_by_key.get(name_day),
            )
            effective_time_mark = (
                period_mark if period_mark is not None else time_mark
            )
            if str(row.get('当直', '')).strip() == '◎':
                half = parse_half_day(hope)
                if effective_time_mark:
                    #半日の印は希望で指定された時間帯だけを赤くする。
                    #当直希望が通った◎も赤くする（#176）
                    parts = _half_day_red_parts(
                        effective_time_mark, raw_hope_by_key.get(name_day)
                    )
                    red = list(parts) if parts is not None else []
                    if 8 in raw_codes:
                        red.append('◎')
                    if parts is not None and len(parts) == 2 and 8 in raw_codes:
                        hope_red_cells.add(name_day)
                    elif parts is None and 8 in raw_codes:
                        hope_red_cells.add(name_day)
                    elif red:
                        hope_red_parts[name_day] = red
                    elif period_mark is not None:
                        hope_red_cells.add(name_day)
                    return f'{effective_time_mark}◎'
                if half is not None and sum(half[0].values()) == 1:
                    hope_red_cells.add(name_day)
                    return f'{hope}◎'
                #当直希望が通った日の◎は赤くする（#176）
                if 8 in raw_codes:
                    hope_red_cells.add(name_day)
                return '◎'
            # 外来スタッフは当直のみ記載で、明け（○）は表示しない（#285）
            is_outpatient = row.get('外来有無') is True
            if str(row.get('明け', '')).strip() == '○':
                if is_outpatient:
                    return ''
                return '○'
            if hope == '○':
                if is_outpatient:
                    return ''
                # 希望表の当直明け（○）は、前日の当直が前月末で結果に現れない場合でも明けとして表示する
                hope_red_cells.add(name_day)
                return '○'
            if effective_time_mark:
                #半日の印は希望で指定された時間帯だけを赤くする
                parts = _half_day_red_parts(
                    effective_time_mark, raw_hope_by_key.get(name_day)
                )
                if parts is not None:
                    if len(parts) == 2:
                        hope_red_cells.add(name_day)
                    else:
                        hope_red_parts[name_day] = parts
                elif period_mark is not None:
                    hope_red_cells.add(name_day)
                return effective_time_mark
            if hope:
                hope_red_cells.add(name_day)
                return hope
            if str(row.get('勤務状態', '')).strip() == '非出勤':
                return '指'
            return ''
        #縦長形式の当直結果を横長に変換して表示用に整形
        df_long['統合結果'] = df_long.apply(format_oncall_display, axis=1)
        on_call_result = _pivot_staff_day_wide(
            df_long[['Name', '日付', '統合結果']],
            value_column='統合結果',
            fill_value='',
        )
        #横長形式の当直結果に当直回数を追加
        current_month_end = calendar.monthrange(year, month)[1]
        current_month_columns = [day for day in on_call_result.columns if day <= current_month_end]
        next_month_columns = [day for day in on_call_result.columns if day > current_month_end]
        on_call_result['当直回数'] = on_call_result[current_month_columns].apply(
            lambda row: sum(1 for value in row if '◎' in str(value)),
            axis=1,
        )
        if next_month_columns:
            on_call_result['翌1月当直回数'] = on_call_result[next_month_columns].apply(
                lambda row: sum(1 for value in row if '◎' in str(value)),
                axis=1,
            )
        on_call_result.to_csv(
            result_dir_degug / f'oncall_shift_wide_{year}_{month:02d}.csv',
            index=True,
            encoding='utf-8-sig',
        )

        # 勤務状態の横長形式を作成して保存
        # 月間のシフト提出用
        #　当直、希望休、外来有無情報を反映
        #df_long columns['Name', '日付', '統合結果', '当直', '明け', '希望内容', '勤務状態']
        #曜日列を追加 月・火・水・木・金・土・日
        df_long['曜日'] = _calendar_dates_from_days(df_long['日付'], year, month).dt.strftime('%a')
        # 日本語の曜日に変換
        df_long['曜日'] = df_long['曜日'].map({
            'Mon': '月',
            'Tue': '火',
            'Wed': '水',
            'Thu': '木',
            'Fri': '金',
            'Sat': '土',
            'Sun': '日'
        })
        if '勤務状態' in df_long.columns:
            work_status_wide = _pivot_staff_day_wide(
                df_long,
                value_column='統合結果',
                fill_value='未判定',
            )
            # 書き出し時の並び順（Floor順・主任先頭・同期変数降順、#244）
            work_status_wide = work_status_wide.reindex(
                _sort_staff_names_for_display(
                    list(work_status_wide.index), optimizer.staff
                )
            )
            # 外来スタッフ（Floor・Floor2・Floor3 のいずれかが外来=9）の
            # 名前集合。月間表での (◎のみ) 表記と明け除外に使う（#285）
            outpatient_names = set(
                df_result_cleaned.loc[
                    df_result_cleaned['外来有無'] == True, 'Name'  # noqa: E712
                ].astype(str)
            )
            # 12月作成時は翌1月4日・5日の列も出す（#277）。
            # 配置計算は1月3日までで、4日・5日は希望と、
            # 当直明け（○）・明けの休み（指）だけを入れる。
            extra_weekdays = {}
            if month == 12:
                extra_hope_columns = build_hope_day_column_map(
                    hope_list.columns, year, month, 36
                )
                hope_by_name = {}
                if 'Name' in hope_list.columns:
                    for _, hope_row in hope_list.iterrows():
                        hope_by_name[
                            normalize_staff_name(hope_row['Name'])
                            .removesuffix("(◎のみ)")
                        ] = hope_row
                weekday_names = ['月', '火', '水', '木', '金', '土', '日']
                for extra_day in (35, 36):
                    if extra_day in work_status_wide.columns:
                        continue
                    column = extra_hope_columns.get(extra_day)
                    marks = []
                    for name in work_status_wide.index:
                        previous = str(
                            work_status_wide.loc[name, extra_day - 1]
                        ).strip()
                        if '◎' in previous:
                            # 外来スタッフは明け（○）を表示しない（#285）
                            marks.append(
                                '' if str(name) in outpatient_names else '○'
                            )
                            continue
                        if previous == '○':
                            marks.append('指')
                            continue
                        hope_row = hope_by_name.get(
                            normalize_staff_name(name)
                            .removesuffix("(◎のみ)")
                        )
                        hope = ''
                        if hope_row is not None and column is not None:
                            value = hope_row.get(column)
                            if value is not None and not pd.isna(value):
                                hope = str(value).strip()
                        if hope in ('', 'なし', 'nan', 'None'):
                            marks.append('')
                        else:
                            marks.append(hope)
                            hope_red_cells.add((str(name), extra_day))
                    work_status_wide[extra_day] = marks
                    extra_date = _calendar_dates_from_days(
                        pd.Series([extra_day]), year, month
                    ).iloc[0]
                    extra_weekdays[extra_day] = weekday_names[
                        extra_date.weekday()
                    ]
            # 外来スタッフの名前には「(◎のみ)」を付ける（#285、mode2の
            # #261 と同じ）。希望由来の赤字セルも表示名に合わせて付け替える
            if outpatient_names:
                suffix = {
                    name: f"{name}(◎のみ)"
                    for name in work_status_wide.index
                    if str(name) in outpatient_names
                }
                if suffix:
                    work_status_wide = work_status_wide.rename(index=suffix)
                    hope_red_cells = {
                        (suffix.get(name, name), day)
                        for name, day in hope_red_cells
                    }
                    hope_red_parts = {
                        (suffix.get(name, name), day): parts
                        for (name, day), parts in hope_red_parts.items()
                    }
            # 曜日情報を抽出
            weekday = (
                df_long.drop_duplicates('日付')
                .set_index('日付')['曜日']
            )
            for extra_day, extra_weekday in extra_weekdays.items():
                weekday.loc[extra_day] = extra_weekday
            work_status_calendar = _add_calendar_header_rows(
                work_status_wide,
                weekday,
                year,
                month,
            )
        
            work_status_calendar.to_csv(
                result_dir_degug / f'work_status_wide_{year}_{month:02d}.csv',
                index=False,
                header=False,
                encoding='utf-8-sig',
            )
            # Excelは職場の決定済み勤務表の形式で書き出す（#243）。
            # 先頭は空白列、B1に作成月、B2に指定休数、末尾に見出しを繰り返す。
            offrequest_label = _offrequest_label(
                getattr(optimizer, 'offrequest_day', None)
            )
            work_status_display = _add_calendar_header_rows(
                work_status_wide,
                weekday,
                year,
                month,
                leading_blank_column=True,
                month_label=f'{month}月',
                offrequest_label=offrequest_label,
                footer=True,
            )
            work_status_wide_excel_path = result_dir / f'work_status_wide_{year}_{month:02d}.xlsx'
            with pd.ExcelWriter(work_status_wide_excel_path, engine='openpyxl') as writer:
                work_status_display.to_excel(
                    writer,
                    sheet_name='Sheet1',
                    index=False,
                    header=False,
                )
            _apply_hope_red_font(
                work_status_wide_excel_path,
                hope_red_cells,
                hope_red_parts,
                columns=list(work_status_display.columns),
                name_column=2,
            )
            _apply_weekend_fills(
                work_status_wide_excel_path,
                year,
                month,
                getattr(optimizer, "holidays", []),
                columns=list(work_status_display.columns),
            )
            _apply_mode1_monthly_appearance(
                work_status_wide_excel_path,
                year,
                month,
                columns=list(work_status_display.columns),
                staff_floors=_staff_floor_ids(
                    list(work_status_wide.index), optimizer.staff
                ),
            )

    def _cleanup_weekly_df(week_df: pd.DataFrame, staff_info=None,year:int=None,month:int=None,) -> pd.DataFrame:
        """週ごとのシフト結果を整形する。
        - 外来行は当直者のみ表示
        - 当直者名の末尾に◎を付与する
        - 兼務業務内容を反映する
        - 監査AMの記載があるスタッフは専属業務名を「監査AM」に変更する
        - 監査AMに入っている調剤室スタッフは、調剤室にいるのがPMのみのため名前の先頭に「PM」を付与する
        - 監査PMに入っている調剤室スタッフは、調剤室にいるのがAMのみのため名前の先頭に「AM」を付与する
        week_df:
            index: 専属業務
            columns: 日付（曜日）
            values: スタッフ名
        staff_info:Shiftoptimizer.staff
        week_df_original:改行編集前の元データ
        """
        source_df = week_df.copy()
        # 緩和回診のAM担当を「専属業務」列に反映する
        palliative_care_mask = source_df['兼務業務'].str.contains('緩和回診', na=False)
        dates = source_df["日付_datetime"]
        thursday = dates.dt.weekday == 3
        half_day = source_df['半休'] if '半休' in source_df.columns else pd.Series(
            '', index=source_df.index
        )
        palliative_primary_absent = palliative_care_mask & (
            (thursday & (half_day == 'PM休'))
            | (~thursday & (half_day == 'AM休'))
        )
        week_df = week_df.loc[~palliative_primary_absent].copy()
        palliative_primary = palliative_care_mask & ~palliative_primary_absent
        week_df.loc[palliative_primary, 'Name'] = (
            thursday.map({True: 'PM', False: 'AM'})[palliative_primary]
            + source_df.loc[palliative_primary, 'Name'].astype(str)
        )
        saturday_chemo = (
            (dates.dt.weekday == 5)
            & source_df['兼務業務'].str.contains('化療', na=False)
        )
        week_df.loc[saturday_chemo, 'Name'] = (
            'AM' + source_df.loc[saturday_chemo, 'Name'].astype(str)
        )
        chemo_rows = source_df.loc[saturday_chemo].copy()
        chemo_rows['専属業務'] = '化療'
        chemo_rows['Name'] = 'PM' + chemo_rows['Name'].astype(str)
        saturday_admission = (
            (dates.dt.weekday == 5)
            & ~dates.map(lambda value: jpholiday.is_holiday(value.date()))
            & (source_df['専属業務'] == '入退院センター')
        )
        admission_am = saturday_admission & (half_day != 'AM休')
        admission_pm_only = saturday_admission & (half_day == 'AM休')
        week_df.loc[admission_am, 'Name'] = (
            'AM' + source_df.loc[admission_am, 'Name'].astype(str)
        )
        week_df.loc[admission_pm_only, '専属業務'] = '調剤室'
        week_df.loc[admission_pm_only, 'Name'] = (
            'PM' + source_df.loc[admission_pm_only, 'Name'].astype(str)
        )
        admission_rows = source_df.loc[saturday_admission & (half_day == '')].copy()
        admission_rows['専属業務'] = '調剤室'
        admission_rows['Name'] = 'PM' + admission_rows['Name'].astype(str)
        # 監査AMに入っている調剤室スタッフは、調剤室にいるのがPMのみのため名前の先頭にPMを付与する
        audit_am_dispensing = (
            (source_df['専属業務'] == '調剤室')
            & source_df['兼務業務'].str.contains('監査_AM', na=False)
        )
        week_df.loc[audit_am_dispensing, 'Name'] = (
            'PM' + source_df.loc[audit_am_dispensing, 'Name'].astype(str)
        )
        # 監査PMに入っている調剤室スタッフは、調剤室にいるのがAMのみのため名前の先頭にAMを付与する
        audit_pm_dispensing = (
            (source_df['専属業務'] == '調剤室')
            & source_df['兼務業務'].str.contains('監査_PM', na=False)
        )
        week_df.loc[audit_pm_dispensing, 'Name'] = (
            'AM' + source_df.loc[audit_pm_dispensing, 'Name'].astype(str)
        )
        week_df = pd.concat([week_df, chemo_rows, admission_rows], ignore_index=True)
        
        #専属業務列に[休み、明け]を含むデータは除外する
        #監査があるスタッフを専属業務名に反映する
        audit_am_rows = source_df[source_df['兼務業務'].str.contains('監査_AM',na=False)].copy()
        audit_am_rows['専属業務'] = '監査_AM'
        week_df = pd.concat([week_df, audit_am_rows], ignore_index=True)
        audit_pm_rows = source_df[source_df['兼務業務'].str.contains('監査_PM',na=False)].copy()
        audit_pm_rows['専属業務'] = '監査_PM'
        week_df = pd.concat([week_df, audit_pm_rows], ignore_index=True)
        
        ###兼務業務名の反映
        #RI兼務業務があるスタッフは専属業務　RI行を追加作成、書き換えではなく、RI行を追加する
        ri_rows = source_df[source_df['兼務業務'].str.contains('RI',na=False)].copy()
        ri_rows['専属業務'] = 'RI'
        week_df = pd.concat([week_df, ri_rows], ignore_index=True)
        #心不全回診
        heart_team_rows = source_df[source_df['兼務業務'].str.contains('心不全回診',na=False)].copy()
        heart_team_rows['専属業務'] = '心不全回診'
        week_df = pd.concat([week_df, heart_team_rows], ignore_index=True)
        nst_rows = source_df[source_df['兼務業務'].str.contains('NST回診', na=False)].copy()
        nst_rows['専属業務'] = 'NST回診'
        week_df = pd.concat([week_df, nst_rows], ignore_index=True)
        ict_rows = source_df[source_df['兼務業務'].str.contains('ICT回診', na=False)].copy()
        ict_rows['専属業務'] = 'ICT回診'
        week_df = pd.concat([week_df, ict_rows], ignore_index=True)
        if 'マスター時間帯' in source_df.columns:
            master_periods = source_df['マスター時間帯'].fillna('')
            has_am = master_periods.str.contains('AM', na=False)
            has_pm = master_periods.str.contains('PM', na=False)
            # 終日（AM・PM両方）の希望は、名前を2回出さず
            # 「終日＋名前」で1行だけ出す（実習も同じ扱い）
            full_day_rows = source_df[has_am & has_pm].copy()
            full_day_rows['専属業務'] = 'マスター管理'
            full_day_rows['Name'] = '終日' + full_day_rows['Name'].astype(str)
            week_df = pd.concat([week_df, full_day_rows], ignore_index=True)
            for period, period_mask in (('AM', has_am), ('PM', has_pm)):
                master_rows = source_df[period_mask & ~(has_am & has_pm)].copy()
                master_rows['専属業務'] = 'マスター管理'
                master_rows['Name'] = period + master_rows['Name'].astype(str)
                week_df = pd.concat([week_df, master_rows], ignore_index=True)
        # 実習もマスター管理と同じ経路で専用の行に出す（#255）
        # ただし終日（AM・PM両方）の希望は、名前を2回出さず
        # 「終日＋名前」で1行だけ出す
        if '実習時間帯' in source_df.columns:
            jisshu_periods = source_df['実習時間帯'].fillna('')
            has_am = jisshu_periods.str.contains('AM', na=False)
            has_pm = jisshu_periods.str.contains('PM', na=False)
            full_day_rows = source_df[has_am & has_pm].copy()
            full_day_rows['専属業務'] = '実習'
            full_day_rows['Name'] = '終日' + full_day_rows['Name'].astype(str)
            week_df = pd.concat([week_df, full_day_rows], ignore_index=True)
            for period, period_mask in (('AM', has_am), ('PM', has_pm)):
                jisshu_rows = source_df[period_mask & ~(has_am & has_pm)].copy()
                jisshu_rows['専属業務'] = '実習'
                jisshu_rows['Name'] = period + jisshu_rows['Name'].astype(str)
                week_df = pd.concat([week_df, jisshu_rows], ignore_index=True)
        yakushin_rows = source_df[source_df['兼務業務'].str.contains('薬審', na=False)].copy()
        yakushin_rows['専属業務'] = '薬審'
        week_df = pd.concat([week_df, yakushin_rows], ignore_index=True)
        #役職者会議
        exective_meeting_rows = source_df[source_df['兼務業務'].str.contains('役職者会議',na=False)].copy()
        exective_meeting_rows['専属業務'] = '役職者会議'
        week_df = pd.concat([week_df, exective_meeting_rows], ignore_index=True)
        #医薬品安全使用WG
        safety_wg_rows = source_df[source_df['兼務業務'].str.contains('医薬品安全使用WG',na=False)].copy()
        safety_wg_rows['専属業務'] = '医薬品安全使用WG'
        week_df = pd.concat([week_df, safety_wg_rows], ignore_index=True)
        
        #緩和回診の午後担当を「緩和回診」表示用の行として追加
        palliative_care_rows = source_df.loc[palliative_care_mask].copy()
        palliative_care_rows['専属業務'] = '緩和回診'
        palliative_care_rows['兼務業務'] = '緩和回診'
        palliative_care_rows['Name'] = (
            thursday.map({True: 'AM', False: 'PM'})[palliative_care_mask]
            + palliative_care_rows['Name'].astype(str)
        )
        week_df = pd.concat([week_df, palliative_care_rows], ignore_index=True)
        
        
        #認知症せん妄ラウンド
        dementia_round_rows = source_df[source_df['兼務業務'].str.contains('認知症せん妄ラウンド',na=False)].copy()
        dementia_round_rows['専属業務'] = '認知症せん妄ラウンド'
        week_df = pd.concat([week_df, dementia_round_rows], ignore_index=True)
        #感染管理,AST
        infection_control_rows = source_df[source_df['兼務業務'].str.contains('感染管理,AST',na=False)].copy()
        infection_control_rows['専属業務'] = '感染管理,AST'
        week_df = pd.concat([week_df, infection_control_rows], ignore_index=True)
        #金曜日のポリファーマシー
        friday_rows = source_df[
            source_df["兼務業務"].str.contains("ポリファーマシー", na=False)
            & (dates.dt.weekday == 4)
        ].copy()
        friday_rows['専属業務'] = 'ポリファーマシーチーム'
        week_df = pd.concat([week_df, friday_rows], ignore_index=True)
        return week_df


    def change_porifa(df_result: pd.DataFrame, year: int,month: int):
        """ポリファーマシー（火曜日）を専任に変更する"""
        # ポリファーマシー（火曜日）は専任
        # 対象の火曜日日付を抽出,month,year情報から
        dates = _calendar_dates_from_days(df_result['日付'], year, month)
        df_result.loc[
            (dates.dt.weekday == 1) & df_result['兼務業務'].str.contains('ポリファーマシー', na=False),
            '専属業務'
        ] = 'ポリファーマシーチーム'
        return df_result


    @staticmethod
    def _format_weekly_layout(week_df):
        """週間表の行構成を実物のレイアウトに合わせる。

        化療と病棟（1-2階・3階・4階・5階）は1人1行の縦長表示で、
        点線で区切られる（化療は #347 でAM・PM2行の「・」連結から
        変更）。行数は病棟と同じ固定枠（化療は平日4名のため4行）
        で、多い日があればその分だけ増やす。半休の人は全セクション
        共通で、出勤する時間帯を名前の先頭に付ける（AM休なら
        「PM＋名前」、PM休なら「AM＋名前」）。セクション見出しには
        人数などの注記が付く。
        2行目以降は見出しを空欄にし、書式付けの段階で見出しセルを
        縦に結合する。
        """
        def lines(cell):
            if pd.isna(cell):
                return []
            return [line for line in str(cell).split("\n") if line.strip()]

        # AST専属と感染管理,AST兼務は実物では「感染管理 AST」1行
        if "AST" in week_df.index or "感染管理,AST" in week_df.index:
            combined = {}
            for column in week_df.columns:
                names = []
                for label in ("AST", "感染管理,AST"):
                    if label in week_df.index:
                        for name in lines(week_df.loc[label, column]):
                            if name not in names:
                                names.append(name)
                combined[column] = "\n".join(names) if names else None
            position = min(
                week_df.index.get_loc(label)
                for label in ("AST", "感染管理,AST")
                if label in week_df.index
            )
            week_df = week_df.drop(
                index=[label for label in ("AST", "感染管理,AST")
                       if label in week_df.index]
            )
            week_df.loc["感染管理 AST"] = pd.Series(combined)
            order = list(week_df.index)
            order.remove("感染管理 AST")
            order.insert(position, "感染管理 AST")
            week_df = week_df.reindex(order)

        labels = {
            "調剤室": "調剤室\n（月-木6名監査含）\n（金は隔週で6名/AM6名PM5名）\n（土AM7名PM6名監査含）",
            "監査_AM": "監査AM",
            "監査_PM": "監査PM",
            "1-2階": "1-2階\n救急、OR、ICU、1E",
            "3階": "3階\n火5名、それ以外4名",
            "4階": "4階\n月5名、火～土4名",
            "5階": "5階\n月・水5名、火・木～土4名",
            "RI": "RI（納品、発注）",
            "DI": "DI等",
        }
        ward_slots = {"化療": 4, "1-2階": 3, "3階": 5, "4階": 5, "5階": 5}

        def half_day_display_name(name):
            """半休の名前表示を全セクション共通で整える（#347）。

            半休の人は出勤する時間帯を先頭に付ける。AM休は午後だけ
            出勤するので「PM＋名前」、PM休は「AM＋名前」。すでに
            AM/PM が付いている名前（土曜の化療・緩和回診など）は
            二重に付けず、半休の注記だけ外す。
            """
            for half_off, period in (("（AM休）", "PM"), ("（PM休）", "AM")):
                if half_off in name:
                    cleaned = name.replace(half_off, "")
                    if cleaned.startswith(("AM", "PM")):
                        return cleaned
                    return period + cleaned
            return name

        def convert_cell(cell):
            """セル内の名前（改行連結）すべてに半休表示を適用する。"""
            names = lines(cell)
            if not names:
                return cell
            return "\n".join(half_day_display_name(name) for name in names)

        rows = []
        index = []
        for label in week_df.index:
            if label in ward_slots:
                split = {}
                for column in week_df.columns:
                    names = []
                    for name in lines(week_df.loc[label, column]):
                        display = half_day_display_name(name)
                        if display not in names:
                            names.append(display)
                    split[column] = names
                slot_count = max(
                    [ward_slots[label]] + [len(v) for v in split.values()]
                )
                for slot in range(slot_count):
                    rows.append([
                        split[column][slot] if slot < len(split[column]) else None
                        for column in week_df.columns
                    ])
                    index.append(
                        labels.get(label, label) if slot == 0 else ""
                    )
            else:
                rows.append([
                    convert_cell(week_df.loc[label, column])
                    for column in week_df.columns
                ])
                index.append(labels.get(label, label))
        return pd.DataFrame(rows, index=index, columns=week_df.columns)

    def mk_weekly_shift_schedule(df_result: pd.DataFrame, year: int, month: int, weekly_dir: Path,staff_info=None,holidays=()):
        """週ごとのシフト結果をまとめたxlsxファイルを作成する。

        ``df_result`` の日付を表示用の ``M月D日（曜）`` 形式に整え、
        後続処理で週単位に集計・保存できる形に変換する。元のDataFrameを
        直接更新するため、この関数の呼び出し後は日付列が文字列になる点に注意する。
        """
        files = []
        # 週間表は1ファイルにまとめ、週ごとにシートを分ける（#381）
        week_sheets = []

        # ポリファーマシー（火曜日）は専任にコピーする
        df_result = CalendarCreator.change_porifa(df_result, year, month)
        
        # 年をまたいでも実際の日付を保持し、曜日判定や週単位の集計に使う。
        df_result['日付_datetime'] = _calendar_dates_from_days(df_result['日付'], year, month)
        df_result['日付'] = df_result['日付_datetime']
        # 日付から日本語の曜日名を作成し、Excelで見やすい表示用文字列を組み立てる。
        df_result['曜日'] = df_result['日付'].dt.weekday.map(
            {0: '月', 1: '火', 2: '水', 3: '木', 4: '金', 5: '土', 6: '日'}
        )
        # 実物の週間表と同じ「12月7日（月）」形式にする
        df_result['日付_曜日'] = (
            df_result['日付'].dt.month.astype(str)
            + '月'
            + df_result['日付'].dt.day.astype(str)
            + '日（'
            + df_result['曜日']
            + '）'
        )
        df_result['日付'] = df_result['日付'].dt.strftime('%m/%d')
        
        # 名前を週間表示用の名前に変換する
        if staff_info is not None and '表示名' in staff_info.columns:
            display_names = staff_info['表示名'].to_dict()
            df_result['Name'] = df_result['Name'].map(
                lambda name: display_names.get(name)
                if pd.notna(display_names.get(name)) and str(display_names.get(name)).strip()
                else name
            )
        # 時短スタッフは名前の末尾に「(時短)」を付ける（#241）。
        # 半休・当直などの装飾より先に付ける。ただし当直の日は
        # 後段で注記を外して「Name◎」にする（#344）。表示名が
        # 設定されているスタッフは、変換後の表示名の方に付ける。
        if staff_info is not None and '時短' in staff_info.columns:
            jitan_display_names = set()
            for staff_name, row in staff_info.iterrows():
                if not _is_truthy_flag(row.get('時短')):
                    continue
                display = row.get('表示名')
                if pd.notna(display) and str(display).strip():
                    jitan_display_names.add(str(display).strip())
                else:
                    jitan_display_names.add(staff_name)
            df_result['Name'] = df_result['Name'].map(
                lambda name: f"{name}(時短)"
                if name in jitan_display_names
                else name
            )
        if '半休' in df_result.columns:
            df_result['Name'] = df_result.apply(
                lambda row: f"{row['Name']}（{row['半休']}）"
                if row['半休'] in {'AM休', 'PM休'} else row['Name'],
                axis=1,
            )
        
        # 当直担当または当直相方の行だけ、表示名の末尾に二重丸を付加する。
        # 時短スタッフは当直の日は「(時短)」を外して「Name◎」にする（#344）。
        df_result['Name'] = df_result.apply(
            lambda row: (
                _oncall_display_name(row['Name'])
                if pd.notna(row['Name'])
                and str(row['Name']).strip()
                and any(role in str(row.get('当直', '')) for role in ('当直担当', '当直相方'))
                else row['Name']
            ),
            axis=1,
        )
        
        #「外来」部門は当直者だけ週間予定表に名前を記載するので、専属業務＝＝外来　& 当直担当または当直相方でない場合は名前を空にする。
        df_result.loc[
            (df_result['専属業務'] == '外来') &
            (~df_result['当直'].str.contains('当直担当|当直相方', na=False)),
            'Name'
        ] = ''

        # 専属業務が休みの場合は兼務業務も休みに統一し、週間表では休みのみが残るようにする。
        df_result['専属業務'] = df_result['専属業務'].fillna('').astype(str).str.strip()
        df_result['兼務業務'] = df_result.apply(
            lambda row: '休み' if str(row['専属業務']).strip() in {'休み', '休'} else row['兼務業務'],
            axis=1,
        )
        
        # 週ごとに分割して保存する　週間予定表の作成
        iso_calendar = df_result['日付_datetime'].dt.isocalendar()
        df_result['週年'] = iso_calendar.year
        df_result['週番号'] = iso_calendar.week
        for (_, week_num), week_df in df_result.groupby(['週年', '週番号'], sort=True):
            date_columns = (
                week_df.sort_values('日付_datetime')['日付_曜日'].drop_duplicates().tolist()
            )
            # シフト表のクリーニングと整形
            week_df = CalendarCreator._cleanup_weekly_df(week_df = week_df,staff_info=staff_info,year=year,month=month)
            #書き出し用に整形する
            #　行：調剤室、監査AM、監査PM、化療、1-2階、３階、４階、５階、入退院センター、RI、医療安全・感染管理、DI等
            # 列：日付（曜日）
            #　セル内：スタッフ名
            week_df = week_df.pivot_table(
                index='専属業務',
                columns='日付_曜日',
                values='Name',
                aggfunc=lambda x: '\n'.join(x)  # 同じ専属業務に複数のスタッフがいる場合は改行して表示,最後に編集したい
            )
            week_df = week_df.reindex(columns=date_columns)

            # 下記のセクションは専用の行を作らず、最下段の「その他」行に
            # 「業務名:Name1,Name2」の形でまとめて表示する（#372）。
            # 対象業務と表示しない業務は表示設定で選べる（#373）。
            # 既定では「臨床薬剤課会議」と「役職者会議」は表示しない
            from config.display_settings import load_display_settings
            display_settings = load_display_settings()
            hidden_sections = set(
                display_settings.get("hidden_sections", [])
            )
            other_sections = [
                section
                for section in display_settings.get("bottom_sections", [])
                if section not in hidden_sections
            ]

            # 「外来」行は当直者の名前のみ記載されるため、表示名にその旨を補足する
            week_df = week_df.rename(index={'外来': '外来（当直記載のみ）'})

            #行の順番を固定
            #指定した行だけ出力されるので、「休み」や「明け」は出力されない
            #末尾には other_sections のうち表に存在するセクションを並べ、
            #書き出し前に最下段の「その他」行へまとめる（#372）
            row_order = ['調剤室','監査_AM','監査_PM','化療','1-2階','3階','4階','5階','入退院センター','RI','医療安全・感染管理','AST','DI','課長業務','課長','感染管理,AST','外来（当直記載のみ）']
            row_order += [
                section for section in other_sections
                if section in week_df.index
            ]
            # 日曜・祝日に希望（出・AM出・PM出）で出勤し、配置先が
            # 既存セクションに無い場合は、配置先ごとに行を足す（#351）。
            # 既存セクションへの配置はその行にだけ記載し、足す行には
            # 書かない。当直希望だけの人は名前末尾の◎で分かるため対象外。
            extra_sections = []
            source_week = df_result[
                df_result['日付_曜日'].isin(date_columns)
            ]
            holiday_dates = {
                holiday[0] if isinstance(holiday, tuple) and holiday
                else holiday
                for holiday in holidays or []
            }
            if '希望出勤' in source_week.columns:
                for _, row in source_week.iterrows():
                    section = str(row['専属業務']).strip()
                    if (
                        not row['希望出勤']
                        or section in row_order
                        or section in other_sections
                        or section in {'休み', '休', '明け', '外来', ''}
                        or section in hidden_sections
                    ):
                        continue
                    date = row['日付_datetime']
                    if (
                        date.weekday() != 6
                        and date.date() not in holiday_dates
                    ):
                        continue
                    if section not in extra_sections:
                        extra_sections.append(section)
            row_order += extra_sections
            week_df = week_df.reindex(row_order)
            # 足した行は日曜・祝日の希望出勤者だけを表示する（#351）。
            # 同じ配置先でも希望でない人や平日の名前は表示しないため、
            # セルを希望出勤者の名前だけで作り直す
            if extra_sections:
                for section in extra_sections:
                    for column in week_df.columns:
                        names = source_week[
                            (source_week['専属業務'] == section)
                            & (source_week['日付_曜日'] == column)
                            & (source_week['希望出勤'])
                            & (
                                (source_week['日付_datetime'].dt.weekday == 6)
                                | source_week['日付_datetime'].dt.date.isin(
                                    holiday_dates
                                )
                            )
                        ]['Name'].tolist()
                        week_df.loc[section, column] = (
                            '\n'.join(names) if names else None
                        )

            # 「課長業務」は、その週に担当者がいなければ行自体を出さない（#212）
            if '課長業務' in week_df.index and week_df.loc['課長業務'].apply(
                lambda cell: pd.isna(cell) or not str(cell).strip()
            ).all():
                week_df = week_df.drop(index='課長業務')
            # セル内の名前を表示順に並べ替える（#181）。補充者の
            # 候補順もこの並びに合わせるため、補充者併記の前に行う
            week_df = _sort_weekly_names_by_display_order(week_df, staff_info)
            # 時短の監査者には補充者を併記する（#311）
            week_df = _add_jitan_audit_supplements(week_df)
            week_df = CalendarCreator._format_weekly_layout(week_df)
            # other_sections は専用行にせず、最下段の「その他」行に
            # 「業務名:Name1,Name2」の形でまとめる（#372）。
            # 名前同士は「,」でつなぎ、業務が変わるごとに改行する。
            # 半休表示（AM/PM接頭辞）を済ませてからまとめるため、
            # 行構成の整形の後に行う
            present_others = [
                section for section in other_sections
                if section in week_df.index
            ]
            if present_others:
                summary = {}
                for column in week_df.columns:
                    entries = []
                    for section in present_others:
                        cell = week_df.loc[section, column]
                        names = [
                            line for line in str(cell).split('\n')
                            if not pd.isna(cell) and line.strip()
                        ]
                        if names:
                            entries.append(f"{section}:{','.join(names)}")
                    summary[column] = '\n'.join(entries) if entries else None
                week_df = week_df.drop(index=present_others)
                week_df.loc['その他'] = pd.Series(summary)
            week_sheets.append((week_num, week_df))
        if week_sheets:
            week_file = weekly_dir / f"Shift_week_{year}_{month:02d}.xlsx"
            with pd.ExcelWriter(week_file) as writer:
                for week_num, week_df in week_sheets:
                    week_df.to_excel(
                        writer, sheet_name=f"第{week_num}週", index=True
                    )
            # 折り返し（#218）に加え、フォント・列幅・罫線などを整える
            _apply_weekly_appearance(week_file, holidays=holidays)
            files.append(week_file)
        return files


    @staticmethod
    def mk_monthly_shift_schedule(df_result: pd.DataFrame, year: int, month: int, weekly_dir: Path, holidays=(), outpatient_names=(), offrequest_day=None, staff_floors=(), staff=None):
        """mode2の結果から月間シフト表を書き出す（#180）。

        行=スタッフ（mode1の出勤表と同じ並び）、列=日付で、冒頭に
        曜日行を付ける。各セルの記号は mode2 側で決めた「月間表示」
        列（◎・○・指・有・休・育・慶・産・特・夏・研・学のみ、
        通常の出勤日は空白）を使い、希望由来の記号は赤字にする
        （「月間表示_赤」列）。土日祝の色付けはmode1の月間表と
        同じ（#78）。ファイル名は Shift_month_YYYY_MM.xlsx で、
        週間予定表と同じフォルダに出力する。

        集計列（指定休・有給休暇・研修・学会・産前産後・
        育児休業）は、作成月の最終日の列の直後に置く（#263）。
        集計は当月の日付列だけを数え、翌月へのはみ出し列
        （12月の1月1日分など）は含めず、はみ出し列は集計列の
        後ろに回す。半日の指・有（AM指PM出など）は1件として数える。

        outpatient_names に含まれる外来スタッフは、◎のみ表示で
        あることが分かるよう、名前の後ろに「(◎のみ)」を付ける
        （#261）。見た目はmode1月間表に合わせ、先頭に空白列、
        B1に作成月（太字）、B2に指定休数（offrequest_day が
        渡された場合）を置き、下部に見出しを繰り返す。
        staff（スタッフ条件）を渡すと、行を全体で表示順に
        並べ替える（表示順がある人は表示順の昇順、ない人は
        同期変数の降順。Floor順なし、#181）。
        """
        wide = _pivot_staff_day_wide(df_result, '月間表示', '')
        if staff is not None:
            # 全体を表示順にするため、Floor境目の太線と
            # 5F上の見出し行は付けない（staff_floors は渡さない）。
            wide = wide.reindex(
                _sort_staff_names_for_mode2(list(wide.index), staff)
            )
            staff_floors = ()
        suffix = {name: f"{name}(◎のみ)" for name in outpatient_names}
        wide = wide.rename(index=suffix)
        dates = _calendar_dates_from_days(
            pd.Series(list(wide.columns)), year, month
        )
        weekday_names = ['月', '火', '水', '木', '金', '土', '日']
        weekdays = pd.Series(
            [weekday_names[d.weekday()] for d in dates],
            index=wide.columns,
        )
        frame = _add_calendar_header_rows(
            wide,
            weekdays,
            year,
            month,
            leading_blank_column=True,
            month_label=f'{month}月',
            offrequest_label=_offrequest_label(offrequest_day),
            footer=True,
        )
        # 集計列を追加する（集計は当月分のみ、はみ出し列は除く）
        last_day = calendar.monthrange(year, month)[1]
        current = wide[[day for day in wide.columns if day <= last_day]]
        counts = pd.DataFrame({
            '指定休': current.apply(
                lambda row: sum('指' in str(v) for v in row), axis=1),
            '有給休暇': current.apply(
                lambda row: sum('有' in str(v) for v in row), axis=1),
            '研修・学会': current.isin(['研', '学']).sum(axis=1),
            '産前産後・育児休業': current.isin(['産', '育']).sum(axis=1),
        })
        staff_names = frame.iloc[2:-3, 1].tolist()
        for label in counts.columns:
            frame[label] = [label, ''] + [
                int(counts.loc[name, label]) for name in staff_names
            ] + ['', '', '']
        # 集計列は作成月の最終日の直後に置き、翌月へのはみ出し列は
        # その後ろに回す（#263）
        day_columns = [c for c in frame.columns if is_integer(c)]
        frame = frame[
            ['', 'Name']
            + [d for d in day_columns if d <= last_day]
            + list(counts.columns)
            + [d for d in day_columns if d > last_day]
        ]
        monthly_file = weekly_dir / f"Shift_month_{year}_{month:02d}.xlsx"
        frame.to_excel(monthly_file, index=False, header=False)
        red_cells = {
            (suffix.get(str(row['Name']), str(row['Name'])), int(row['日付']))
            for _, row in df_result.iterrows()
            if row.get('月間表示_赤') and str(row.get('月間表示', '')).strip()
        }
        _apply_hope_red_font(
            monthly_file,
            red_cells,
            columns=list(frame.columns),
            name_column=2,
        )
        _apply_weekend_fills(
            monthly_file, year, month, holidays, columns=list(frame.columns)
        )
        _apply_monthly_appearance(
            monthly_file,
            year,
            month,
            columns=list(frame.columns),
            count_columns=tuple(counts.columns),
            staff_floors=staff_floors,
        )
        return monthly_file

    def mk_staffing_shortage_report(shortage_rows, year: int, month: int, weekly_dir: Path, reason_rows=None):
        """配置不足レポートを週間予定表と同じフォルダに出力する（#156）。

        ``shortage_rows`` は mode2 の配置目標に対する不足を表す辞書の
        リスト（キー: 日付・曜日・フロア・時間帯・必要人数・配置人数・
        不足数）。``reason_rows`` は mode1 が判定したスタッフ単位の
        理由（キー: スタッフ名・項目・内容）で、mode1 の実行時に
        result/staff_reasons_YYYY_MM.csv へ保存されたものを受け取り、
        「スタッフ判定理由」シートとして同じファイルに追加する（#120）。

        不足か判定理由のどちらかが1件以上ある場合だけ
        ``配置不足レポート_YYYY_MM.xlsx`` を作成してそのパスを返す。
        どちらもなければファイルは作らず None を返す。
        """
        reason_rows = reason_rows or []
        if not shortage_rows and not reason_rows:
            return None
        report_file = weekly_dir / f"配置不足レポート_{year}_{month:02d}.xlsx"
        with pd.ExcelWriter(report_file) as writer:
            if shortage_rows:
                report_df = pd.DataFrame(
                    shortage_rows,
                    columns=["日付", "曜日", "フロア", "時間帯", "必要人数", "配置人数", "不足数"],
                )
                report_df.to_excel(writer, sheet_name="配置不足", index=False)
            if reason_rows:
                reason_df = pd.DataFrame(
                    reason_rows,
                    columns=["スタッフ名", "項目", "内容"],
                )
                reason_df.to_excel(writer, sheet_name="スタッフ判定理由", index=False)
        return report_file
