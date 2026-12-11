"""希望表に書かれた記号が、ツールで認識できるものかどうかをチェックする（#342）。

背景:
    希望記号の変換は HOPE_MAPPING.get(value, value) という形で、
    未知の記号は文字列のまま素通しされる。そのため「出× / 出当×」のように
    書き方が少し違うだけの希望は、出勤希望としても当直不可としても
    認識されず、黙って無視されてしまう（希望の漏れ）。

    これを防ぐため、mode1・mode2 で希望表を読み込んだ直後に全セルを
    チェックし、認識できない記号があれば一覧で警告して、
    続行するかどうかをユーザーに確認する。

認識できる記号の判定は、現行の変換ロジックと一致させる:
    - HOPE_MAPPING にある記号（表記揺れを正規化した後）
    - parse_half_day で解釈できる半日記号
      （AM出、PM指×、AM夏PM有、AM出◎ など）
    - 空欄（NaN）と「なし」は希望なしとして扱い、警告しない
"""

import calendar

import pandas as pd

from config.hope_mapping import HOPE_MAPPING, normalize_hope_string
from optimizer.method.half_day import parse_half_day


def is_known_hope_symbol(value):
    """希望セルの値が、ツールで認識できる記号かどうかを返す。

    空欄（NaN・None・空文字）は「希望なし」として認識できるものとみなす。
    数値が入っているセルは、希望記号としては認識できないものとして扱う
    （数値の 1 が「出」のつもりで書かれていても、現行の変換では
    文字列の "1" と同様に希望コードとは一致せず、無視されてしまうため）。
    """
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return True
    text = normalize_hope_string(value)
    if not isinstance(text, str):
        return False
    if text == "":
        return True
    if text in HOPE_MAPPING:
        return True
    try:
        return parse_half_day(text) is not None
    except ValueError:
        # 未対応の半日記号（AM/PMを含むが解釈できないもの）も未知として扱う。
        # そのまま進めると変換時に例外で落ちるため、ここで警告に含める。
        return False


def find_unknown_hope_symbols(hope_list, year, month):
    """希望表 DataFrame の中から、認識できない記号のセルを列挙する。

    引数:
        hope_list: index がスタッフ名、列が日付順に並んだ希望表。
            mode1・mode2 の読み込み直後（名前の正規化と
            NaN → 「なし」置換の後）の形を想定する。
            先頭に "Name" 列が残っている場合は、その列は除いて数える。
        year, month: 対象年月。列の位置から日付表示を作るために使う
            （月末を超えた列は「翌月○日」と表示する）。

    戻り値:
        (スタッフ名, 日付表示, セルの元の値) のリスト。
        認識できない記号がなければ空リスト。
    """
    days_in_month = calendar.monthrange(year, month)[1]
    day_columns = [c for c in hope_list.columns if c != "Name"]
    unknown = []
    for position, column in enumerate(day_columns):
        day = position + 1
        if day <= days_in_month:
            day_label = f"{month}月{day}日"
        else:
            day_label = f"翌月{day - days_in_month}日"
        for staff, value in hope_list[column].items():
            if not is_known_hope_symbol(value):
                unknown.append((staff, day_label, value))
    return unknown


def confirm_unknown_hope_symbols(hope_list, year, month):
    """未知の希望記号があれば警告し、続行してよいか確認する。

    認識できない記号がなければ何も表示せず True を返す。
    あれば一覧を表示して確認を求め、ユーザーが続行を選んだ場合だけ
    True を返す（それ以外は False。呼び出し側で作成を中止する）。
    """
    unknown = find_unknown_hope_symbols(hope_list, year, month)
    if not unknown:
        return True
    print(
        "\n⚠️ 希望表に、ツールで認識できない記号があります。"
        "今の記載のままだと、これらの希望は読み飛ばされてしまいます:"
    )
    for staff, day_label, value in unknown:
        print(f"  {staff} {day_label}: 「{value}」")
    print("希望表の記号を直してから作り直すことをおすすめします。")
    answer = input("このまま続行しますか？ [y/n]: ").strip().lower()
    return answer == "y"
