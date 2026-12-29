import datetime

import jpholiday
import os
from pathlib import Path
import tkinter.filedialog
import pandas as pd
from get_previous_data import GetPreviousData
from optimizer.method.staff_name_matching import normalize_name_index, normalize_staff_name, validate_name_alignment
from optimizer.mode2.shift_optimizer import ShiftOptimizer
from ortools.sat.python import cp_model
from create_calender import CalendarCreator
from optimizer.method.baseshiftoptimizer import BaseShiftOptimizer
from optimizer.method.calendar_dates import limit_schedule_input_columns
from optimizer.method.hope_symbol_check import confirm_unknown_hope_symbols
from optimizer.method.staff_conditions import (
    default_staff_conditions_json_path,
    read_staff_conditions,
)
from config.sections import PRIMARY_SECTIONS
from config.concurrent_sections import CONCURRENT_SECTIONS

iDir = os.path.abspath(os.path.join(os.path.dirname(__file__),'..','..'))

def renumber_attendance_day_columns(frame):
    """mode1出勤表の日付列を、列の位置から通し番号（1, 2, 3, …）に付け直す。

    mode1の月間表は、翌月へはみ出す列を実際の日付（1・2・3）で
    表示するため（#247）、見出しの値のままでは通し番号32以降の列を
    特定できない。日付列は Name 列の後ろに1日から順に並んでいる
    前提で、位置から付け直す。旧形式（見出しが通し番号）のファイル
    でも結果は同じになる。
    """
    columns = list(frame.columns)
    name_position = columns.index("Name")
    for offset, position in enumerate(
        range(name_position + 1, len(columns)), start=1
    ):
        columns[position] = offset
    frame.columns = columns
    return frame


def read_mode1_attendance_list(path):
    """mode1出勤表を読み、Name列と通し番号の日付列を持つ表にする。

    新形式（#243）は先頭が空白列で、B1に「12月」、B2に
    「指定休：10日」と入り、スタッフ行の下に空行と見出しの
    繰り返しがある。旧形式（A1がName）も読めるようにし、
    どちらの形式でも日付列は列の位置から通し番号に付け直す。
    """
    raw = pd.read_excel(path, header=None)
    if raw.shape[0] >= 2 and raw.shape[1] >= 3:
        month_label = str(raw.iloc[0, 1]).strip()
        offrequest_label = str(raw.iloc[1, 1]).strip()
        if month_label.endswith("月") and (
            offrequest_label.startswith("指定休")
            or offrequest_label in {"", "nan", "None"}
        ):
            body = raw.iloc[2:, 1:].copy()
            names = body.iloc[:, 0]
            valid = names.notna() & names.astype(str).str.strip().ne("")
            # 名前が空の行は、5Fの上の日付・曜日行の繰り返しや
            # 下部の見出し繰り返し・区切りの空行なので除く。
            # 最初の空行で打ち切ると5F以降のスタッフが読めない。
            body = body[valid].copy()
            body.columns = ["Name", *range(1, body.shape[1])]
            return body.reset_index(drop=True)

    frame = pd.read_excel(path, skiprows=[1])
    if "Name" not in frame.columns:
        raise ValueError(f"{path} に Name 列がありません")
    return renumber_attendance_day_columns(frame)


def read_mode1_attendance_offrequest_day(path):
    """mode1出勤表B2の「指定休：10日」から指定休日数を読み取る。

    旧形式や読み取れない場合は None を返す。mode2月間表のB2へ
    同じ指定休数を表示するために使う。
    """
    import re

    raw = pd.read_excel(path, header=None)
    if raw.shape[0] < 2 or raw.shape[1] < 2:
        return None
    match = re.match(r'指定休：([0-9]+(?:\.[0-9]+)?)日', str(raw.iloc[1, 1]).strip())
    return float(match.group(1)) if match else None


def build_staffing_shortage_rows(optimizer, solver):
    """
    解けたソルバーから配置不足レポート用の行を作成する（#156）。

    mode2 の配置目標（WeeklyPlacementOptimizer.add_daily_staffing_targets）
    が記録した optimizer.staffing_shortages
    （(日, ラベル, 不足変数, 目標人数) のタプル列）のうち、解で不足が
    1名以上あるものをレポート行に変換する。

    ラベルは「化療_AM」「調剤PM」のようにフロア名の末尾に時間帯が
    ついている（「1-2F必須メンバー」のように時間帯のないラベルもある）。
    配置人数は「目標人数 − 不足数」で求める。
    並びは日付 → フロア（目標定義の順） → AM・PM の順とする。
    """
    floor_order = [
        "調剤", "1-2F", "3F", "4F", "5F", "化療", "DI", "入退院センター",
        "1-2F必須メンバー",
    ]
    period_order = {"AM": 0, "PM": 1, "": 2}
    weekday_names = [
        "月曜日", "火曜日", "水曜日", "木曜日", "金曜日", "土曜日", "日曜日",
    ]
    rows = []
    for day, label, variable, target in getattr(
        optimizer, "staffing_shortages", []
    ):
        shortage = solver.Value(variable)
        if shortage <= 0:
            continue
        if label.endswith(("AM", "PM")):
            floor, period = label[:-2].rstrip("_"), label[-2:]
        else:
            floor, period = label, ""
        date = datetime.date(optimizer.year, optimizer.month, day)
        rows.append({
            "日付": date.strftime("%m/%d"),
            "曜日": weekday_names[date.weekday()],
            "フロア": floor,
            "時間帯": period,
            "必要人数": target,
            "配置人数": target - shortage,
            "不足数": shortage,
            "_sort": (
                day,
                floor_order.index(floor)
                if floor in floor_order else len(floor_order),
                period_order.get(period, 2),
            ),
        })
    rows.sort(key=lambda row: row["_sort"])
    for row in rows:
        del row["_sort"]
    return rows


class Mode2Optimizer:
    @staticmethod
    def _read_staff_conditions(path, year=None, month=None):
        return read_staff_conditions(path, year, month)

    @staticmethod
    def _read_master_requests(optimizer):
        requests = set()
        constraint = optimizer.concurrent_constraints
        print("マスター管理の希望を入力してください。スタッフ名はフルネームで入力し、空欄にすると終了します。")
        while True:
            name = normalize_staff_name(input("スタッフ名（フルネーム、空欄で終了）: "))
            if not name:
                return requests
            if name not in optimizer.staff.index:
                print("エラー: スタッフが見つかりません。再入力してください。")
                continue
            if 21 not in constraint.get_eligible_sections.get(name, []):
                print("エラー: マスター管理の資格がありません。再入力してください。")
                continue
            day_text = input(f"{name} の日付: ").strip()
            if not day_text.isdigit() or not 1 <= int(day_text) <= optimizer.days:
                print("エラー: 対象月の日付を入力してください。")
                continue
            day = int(day_text)
            period = input("時間帯（AM/PM）: ").strip().upper()
            if period not in {"AM", "PM"}:
                print("エラー: AMまたはPMを入力してください。")
                continue
            hope = constraint._get_hope_value(name, day, default=7)
            if (
                not optimizer.get_attendance_status(name, day)
                or not optimizer.get_period_attendance_status(name, day, period)
                or constraint._hope_matches(hope, {0, 3, 5, 6, 11})
            ):
                print("エラー: 指定時間帯は出勤可能ではありません。再入力してください。")
                continue
            request = (name, day, period)
            if request in requests:
                print("エラー: 同じ希望は既に入力されています。")
                continue
            requests.add(request)
            print(f"登録: {name} {day}日 {period}")

    @staticmethod
    def _read_jisshu_requests(optimizer):
        """実習の希望をその場で収集する（#255）。

        実習は希望表に載ってこない（あるとすれば「出」のみ）ため、
        マスター管理と同じく、mode2 の実行時にユーザーへ誰がいつ
        必要か尋ねて収集する。単位（AM / PM / 終日）は入力時に
        ユーザーに選んでもらう。終日は AM・PM の両方の希望として
        登録する。希望が収集できれば、そのとおり配置される
        （add_jisshu_assignments）。
        """
        requests = set()
        constraint = optimizer.concurrent_constraints
        print("実習の希望を入力してください。スタッフ名はフルネームで入力し、空欄にすると終了します。")
        while True:
            name = normalize_staff_name(input("スタッフ名（フルネーム、空欄で終了）: "))
            if not name:
                return requests
            if name not in optimizer.staff.index:
                print("エラー: スタッフが見つかりません。再入力してください。")
                continue
            if 20 not in constraint.get_eligible_sections.get(name, []):
                print("エラー: 実習の資格がありません。再入力してください。")
                continue
            day_text = input(f"{name} の日付: ").strip()
            if not day_text.isdigit() or not 1 <= int(day_text) <= optimizer.days:
                print("エラー: 対象月の日付を入力してください。")
                continue
            day = int(day_text)
            unit = input("時間帯（AM/PM/終日）: ").strip().upper()
            if unit in {"AM", "PM"}:
                periods = (unit,)
            elif unit == "終日":
                periods = ("AM", "PM")
            else:
                print("エラー: AM、PMまたは終日を入力してください。")
                continue
            hope = constraint._get_hope_value(name, day, default=7)
            if (
                not optimizer.get_attendance_status(name, day)
                or any(
                    not optimizer.get_period_attendance_status(name, day, period)
                    for period in periods
                )
                or constraint._hope_matches(hope, {0, 3, 5, 6, 11})
            ):
                print("エラー: 指定時間帯は出勤可能ではありません。再入力してください。")
                continue
            new_requests = {(name, day, period) for period in periods}
            if new_requests & requests:
                print("エラー: 同じ希望は既に入力されています。")
                continue
            requests |= new_requests
            print(f"登録: {name} {day}日 {unit}")

    # 月間シフト表（#180）で表示する希望コードと記号の対応
    _MONTHLY_HOPE_MARKS = {
        0: "休", 3: "育", 4: "有", 5: "慶", 6: "研", 11: "学",
        12: "産", 13: "特", 14: "指", 15: "夏",
    }

    @staticmethod
    def _is_outpatient_staff(staff_row):
        """外来スタッフかどうかを Floor 系の列で判定する。"""
        floors = {
            staff_row.get("Floor"), staff_row.get("Floor2"),
            staff_row.get("Floor3"),
        }
        return "外来" in floors or 9 in floors

    @staticmethod
    def _monthly_display_mark(optimizer, staff, day, primary_name, attendance_value):
        """月間シフト表（#180）の1セルの表示記号と赤字要否を決める。

        表示するのは次の記号だけで、通常の出勤日と出勤希望（出）は
        空白にする（2026-12-04 決定）:
        - ◎（当直）・○（当直明け）: mode1出勤表の記号から
        - 研・学: mode2が専属配置した研修（28）・学会（29）から
        - 指・有・休・育・慶・産・特・夏と半日希望（AM有PM出など）:
          mode1出勤表の記号を引き継ぐ（割り当てられた指も含む）。
          学会は「学」の1文字に変える
        外来スタッフは当直（◎）のみ表示し、当直明け（○）も出さない。
        希望由来の記号は赤字にする（mode1の月間表 #176 と同じ考え方。
        当直希望が通った日の◎、当直明け希望の○も赤字。割り当てられた
        指は希望由来ではないので赤字にしない）。
        戻り値は (記号, 赤字にするか) のタプル。
        """
        normalized = optimizer._normalize_attendance_mark(attendance_value)
        hope = optimizer.concurrent_constraints._get_hope_value(
            staff, day, default=7
        )
        hope_codes = hope if isinstance(hope, (list, tuple)) else [hope]

        staff_row = optimizer.staff.loc[staff]
        if Mode2Optimizer._is_outpatient_staff(staff_row):
            return ("◎", 8 in hope_codes) if normalized.endswith("◎") else ("", False)
        if normalized.endswith("◎"):
            return "◎", 8 in hope_codes
        if normalized.endswith("○"):
            return "○", 16 in hope_codes
        if primary_name == "研修":
            return "研", True
        if primary_name == "学会":
            return "学", True

        # ここからは mode1 出勤表の記号を引き継ぐ。出勤表には
        # 希望の記号だけでなく、mode1 が割り当てた指定休（指）も
        # 含まれているため、希望だけから組み立てると指が大幅に
        # 減ってしまう（2026-12-04 の12月検証で判明）。
        # 出のみの記号（出・AM出PM出など）は空白にする。
        if not normalized.replace("AM", "").replace("PM", "").replace("出", ""):
            return "", False
        mark = "学" if normalized == "学会" else normalized
        red = any(
            code in Mode2Optimizer._MONTHLY_HOPE_MARKS for code in hope_codes
        )
        return mark, red

    def mode2_adjust_shift(year=None, month=None):
        """
        出勤有無調整後の週間配置を決めるモードの処理を行う関数
        """
        # ここに mode2 の処理を実装する
        print("出勤有無調整後の週間配置を決めるモードが選択されました。\n")
        print("このモードでは、既に決まっている出勤有無を考慮して、週間のシフト配置を調整します。\n")
        print("最初にすでに決まっている出勤日や当直情報の収集を行います。\n")
        """
        ==============================================================
        1. 入力受付
        ==============================================================
        """
        # 起動画面（#374）で入力済みの場合はコンソール入力を省略する
        if year is None:
            year = int(input("対象年を入力してください（例：2026):"))
        if month is None:
            month = int(input("対象月を入力してください(例:10):"))
        
        if month < 1 or month >12:
            raise ValueError("エラー:月は1から12の範囲で入力してください")
        
        #日曜祝日の取得
        holidays = jpholiday.month_holidays(year = year,month = month)
        
        
        #スタッフ条件は編集アプリが管理するJSONを自動で使う（#291）。
        #ファイル選択ダイアログは廃止した。
        staff_list_pass = str(default_staff_conditions_json_path())
        if not Path(staff_list_pass).exists():
            print(
                "エラー: スタッフ条件JSONが見つかりません: "
                f"{staff_list_pass}\n"
                "初回は起動時、またはスタッフ条件編集アプリの起動時に"
                "Excelから自動作成されます。"
            )
            return
        print(f"スタッフ条件JSONを使います: {staff_list_pass}")
            
        #前月シフト表の読み込みはいらない
        #previous_month_shift = GetPreviousData._load_previous_month_shift()#前月のシフト
        #previous_month_oncall_counts = (
        #    dict(previous_month_shift.attrs.get('oncall_counts', {}))
        #    if previous_month_shift is not None else {}
        #)
        #previous_month_shift = GetPreviousData._cleaning_previous_month_shift(previous_month_shift)
        #previous_month_oncall_staff_ids = GetPreviousData._extract_previous_month_oncall_staff_ids(
        #    previous_month_shift
        #)
        #if not previous_month_oncall_staff_ids:
        #    previous_month_oncall_staff_ids = GetPreviousData._load_previous_month_oncall_staff_ids(
        #        year=year, month=month
        #    )
        #previous_month_shifts = GetPreviousData._read_previous_month_shifts_files(
        #    GetPreviousData._load_previous_month_shifts_files()
        #)
        #前月の当直回数集計
        #previous_oncall_counts = GetPreviousData._sum_previous_month_shifts(previous_month_shifts)# 前月の当直回数を集計
        #previous_months_with_two_oncalls = (
        #    GetPreviousData._count_previous_months_with_two_oncalls(previous_month_shifts)
        #)# 過去に当直が月ちょうど2回だった回数を集計
        #if month==12 or month==1:
        #    previous_year_end_shift = GetPreviousData._load_previous_year_end_shift(year=year, month=month)
        #else:
        #    previous_year_end_shift = None
            
        #previous_year_december_30_staff = set()
        #previous_december_31_staff = set()
        #if month == 12:
        #    previous_year_december_30_staff = GetPreviousData._load_previous_year_december_30_staff(year)
        #    previous_december_31_staff = GetPreviousData._load_previous_december_31_staff(year)
        #previous_january_1_staff = set()
        #previous_january_2_staff = set()
        #previous_january_3_staff = set()
        #if month == 1:
        #    previous_january_staff_df = None
        #    if Path(f"result/Shift_cleaned_{year - 1}_01.csv").exists():
        #        previous_january_staff_df = GetPreviousData._load_previous_january_staff_conditions(year)
        #    previous_january_1_staff = GetPreviousData._load_previous_january_staff(
        #        year, 1, previous_january_staff_df
        #    )
        #    previous_january_2_staff = GetPreviousData._load_previous_january_staff(
        #        year, 2, previous_january_staff_df
        #    )
        #    previous_january_3_staff = GetPreviousData._load_previous_january_staff(
        #        year, 3, previous_january_staff_df
        #    )

        #Name列をキーにしてスタッフ条件と希望リストを突合する
        staff_list_df = Mode2Optimizer._read_staff_conditions(staff_list_pass, year, month)
        staff_list_df = normalize_name_index(
            staff_list_df,
            source_label=staff_list_pass,
            name_column = "Name",
            allow_index_fallback=False,
        )
        
        # 「読み込み用ファイル/希望表」に対象年月のファイルがあれば
        # 自動選択する（#336）。候補が無ければダイアログ。
        hope_choice = GetPreviousData._choose_dated_input_file(
            "希望表", "希望表", year, month
        )
        if hope_choice == "dialog":
            hope_list_pass = tkinter.filedialog.askopenfilename(
                title="希望リストのファイルを選択してください",
                initialdir=iDir,
                filetypes=[("Excel files", "*.xlsx *.xls"),("All files","*.*")]
            )
        else:
            hope_list_pass = str(hope_choice)
        if not hope_list_pass:
            print("エラー: 希望リストのファイルが選択されませんでした")
            return
            
        hope_list = pd.read_excel(hope_list_pass,skiprows=[1])
        #1列目は何もデータが入っていないので削除、1行目は削除しない
        hope_list = hope_list.iloc[:, 1:]
        #○月→"Name"に変更
        hope_list.rename(columns={hope_list.columns[0]:"Name"},inplace = True)
        #31日分までの列に絞る、該当月が28日までなら28日までの列、30日までなら30日までの列に絞る
        hope_list = limit_schedule_input_columns(hope_list, month)
        
        #スペーサー行など"Name"列が空の行は正規化前に削除する
        hope_list = hope_list[hope_list["Name"].notna()]
        
        hope_list = normalize_name_index(
            hope_list,
            source_label=hope_list_pass,
            name_column = "Name",
            allow_index_fallback=False,
        )
        #NaNは"なし"に置換する
        hope_list = hope_list.replace(pd.NA, "なし")
        validate_name_alignment(staff_list_df,hope_list)
        # 認識できない希望記号は黙って無視されてしまう（希望の漏れ）ため、
        # 読み込み直後にチェックして警告・続行確認する（#342）
        if not confirm_unknown_hope_symbols(hope_list, year, month):
            print("希望表の記号を直してから、もう一度実行してください。")
            return
        
        #mode1で作成したスタッフの出勤・非出勤のリスト
        # resultフォルダに対象年月の出勤表があれば自動で使う（#336）。
        # 無ければダイアログで選んでもらう。
        attendance_auto_path = (
            Path(iDir) / "result" / f"work_status_wide_{year}_{month:02d}.xlsx"
        )
        if attendance_auto_path.exists():
            print(f"mode1の出勤表は {attendance_auto_path.name} を自動で使います")
            mode1_attendance_list = str(attendance_auto_path)
        else:
            mode1_attendance_list = tkinter.filedialog.askopenfilename(
                title="mode1で作成したスタッフの出勤・非出勤リストを選択してください",
                initialdir=iDir,
                filetypes=[("Excel files", "*.xlsx *.xls"),("All files","*.*")]
            )
        if not mode1_attendance_list:
            print("エラー: mode1で作成したスタッフの出勤・非出勤リストが選択されませんでした")
            return
        attendance_path = mode1_attendance_list
        # 新形式（#243）と旧形式のどちらも読み、日付列は位置で通し番号化する
        mode1_attendance_list = read_mode1_attendance_list(attendance_path)
        attendance_offrequest_day = read_mode1_attendance_offrequest_day(
            attendance_path
        )
        # 翌1月4日・5日分は月間表表示用に残し、配置計算用は
        # 1月3日までに絞る（#277）
        attendance_for_output = limit_schedule_input_columns(
            mode1_attendance_list, month, december_limit=37
        )
        #31日分までの列に絞る、該当月が28日までなら28日までの列、30日までなら30日までの列に絞る
        mode1_attendance_list = limit_schedule_input_columns(
            mode1_attendance_list, month
        )
        #スペーサー行など"Name"列が空の行は正規化前に削除する
        mode1_attendance_list = mode1_attendance_list[mode1_attendance_list["Name"].notna()]

        mode1_attendance_list = normalize_name_index(
            mode1_attendance_list,
            source_label=attendance_path,
            name_column = "Name",
            allow_index_fallback=False,
        )
        #NaNは　”なし"に置換する
        mode1_attendance_list = mode1_attendance_list.fillna("")
        validate_name_alignment(staff_list_df, mode1_attendance_list)
        attendance_for_output = attendance_for_output[
            attendance_for_output["Name"].notna()
        ]
        attendance_for_output = normalize_name_index(
            attendance_for_output,
            source_label=attendance_path,
            name_column="Name",
            allow_index_fallback=False,
        ).fillna("")
        
        
        """
        ==============================================================
        2. 変数定義
        ==============================================================
        """
        while True:
            optimizer = ShiftOptimizer(
                year=year,
                month=month,
                staff_list_df=staff_list_df,
                hope_list=hope_list,
                mode1_attendance_list=mode1_attendance_list,
                holidays=holidays,
                
            )
            print("シフト最適化モデルの初期化が完了しました")
            optimizer.create_variables()
            optimizer._init_constraints()
            optimizer.master_requests = Mode2Optimizer._read_master_requests(optimizer)
            optimizer.jisshu_requests = Mode2Optimizer._read_jisshu_requests(optimizer)
            optimizer.apply_all_constraints()
            
            status,solver,failure_reasons = optimizer.solve_with_fallback()
            if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                break
            print(
                "エラー: 解が見つかりませんでした"
                f"({solver.StatusName(status)}:{failure_reasons})"
            )
            if status != cp_model.INFEASIBLE or not (
                optimizer.master_requests or optimizer.jisshu_requests
            ):
                return
            choice = input("マスター管理・実習の希望を再入力しますか？（y/n）: ").strip().lower()
            if choice != "y":
                return
        
        
        shift_result = []
        day_columns = {
            str(column).strip():column
            for column in optimizer.mode1_attendance_list.columns
        }
        
        for staff in optimizer.staff.index:
            for day in range(1, optimizer.days +1):
                primary_assignments = [
                    section 
                    for section in optimizer.primary_sections
                    if (staff, day, section) in optimizer.shifts
                    and solver.Value(optimizer.shifts[(staff, day,section)])
                ]
                if len(primary_assignments) >1:
                    raise ValueError(
                        f"専属業務が複数割り当てられています:{staff},{day}"
                    )
                    
                day_column = day_columns.get(str(day))
                if day_column is None:
                    raise KeyError(f"出勤表に{day}列がありません")
                
                attendance_value = optimizer.mode1_attendance_list.loc[
                    staff,
                    day_column
                ]
                concurrent_assignments = [
                    CONCURRENT_SECTIONS[section]
                    for section in optimizer.concurrent_sections
                    if solver.Value(
                        optimizer.concurrent_shifts[(staff, day, section)]
                    )
                ]
                primary_name = (
                    PRIMARY_SECTIONS[primary_assignments[0]]
                    if primary_assignments
                    else "休み"
                )
                monthly_mark, monthly_red = Mode2Optimizer._monthly_display_mark(
                    optimizer, staff, day, primary_name, attendance_value
                )

                shift_result.append({
                    "Name":staff,
                    "日付":day,
                    "専属業務": primary_name,
                    "月間表示": monthly_mark,
                    "月間表示_赤": monthly_red,
                    "兼務業務": ",".join(concurrent_assignments),
                    "半休": (
                        # 研修（28）・学会（29）の日は終日そのセクションが
                        # 専属業務になるため、半休扱いにしない
                        ""
                        if primary_assignments and primary_assignments[0] in (28, 29)
                        else "AM休"
                        if primary_assignments
                        and not optimizer.get_period_attendance_status(staff, day, "AM")
                        else "PM休"
                        if primary_assignments
                        and not optimizer.get_period_attendance_status(staff, day, "PM")
                        else ""
                    ),
                    "マスター時間帯": ",".join(
                        period for period in ("AM", "PM")
                        if solver.Value(optimizer.master_shifts[(staff, day, period)])
                    ),
                    "実習時間帯": ",".join(
                        period for period in ("AM", "PM")
                        if solver.Value(optimizer.jisshu_shifts[(staff, day, period)])
                    ),
                    "当直":(
                        "当直担当"
                        if  optimizer._normalize_attendance_mark(attendance_value).endswith("◎") #
                        else "なし"
                    ),
                    # 日曜・祝日に希望（出・AM出・PM出）で出勤したか（#351）。
                    # 週間表で、既存セクションに無い配置先の行を足す判定に使う
                    "希望出勤": optimizer.concurrent_constraints._hope_matches(
                        optimizer.concurrent_constraints._get_hope_value(
                            staff, day, default=7
                        ),
                        {1, 9, 10},
                    ),
                })
    
        weekly_dir = Path("result/weekly")
        weekly_dir.mkdir(parents=True, exist_ok=True)#なければディレクトリを作成する
        # 配置不足があれば週間予定表に合わせてレポートを出力する（#156）
        shortage_rows = build_staffing_shortage_rows(optimizer, solver)
        # mode1が保存したスタッフ判定理由（#120）があれば読み込み、
        # 同じレポートに「スタッフ判定理由」シートとして追加する
        reason_rows = []
        reasons_path = Path("result") / f"staff_reasons_{year}_{month:02d}.csv"
        if reasons_path.exists():
            reason_rows = pd.read_csv(reasons_path).to_dict("records")
        report_file = CalendarCreator.mk_staffing_shortage_report(
            shortage_rows, year, month, weekly_dir, reason_rows=reason_rows
        )
        if report_file is not None and shortage_rows:
            print(
                f"⚠️ 配置不足が{len(shortage_rows)}件あります。"
                f"レポートを出力しました: {report_file}"
            )
        elif report_file is not None:
            print(
                "配置不足はありませんでした。"
                f"スタッフ判定理由を出力しました: {report_file}"
            )
        else:
            print("配置不足はありませんでした")
        CalendarCreator.mk_weekly_shift_schedule(
            pd.DataFrame(shift_result),
            year,
            month,
            weekly_dir,
            staff_info = optimizer.staff,
            holidays=holidays,
    )
        # 月間シフト表もあわせて出力する（#180）
        # 外来スタッフは名前の後ろに「(◎のみ)」を付ける（#261）
        outpatient_names = {
            name
            for name in optimizer.staff.index
            if Mode2Optimizer._is_outpatient_staff(optimizer.staff.loc[name])
        }
        # 月間表には翌1月4日・5日も出す（#277）。配置計算は
        # 1月3日までで、4日・5日はmode1出勤表の印をそのまま返す。
        if month == 12:
            for extra_day in (35, 36):
                if extra_day not in attendance_for_output.columns:
                    continue
                for staff in optimizer.staff.index:
                    if staff not in attendance_for_output.index:
                        continue
                    mark = str(
                        attendance_for_output.loc[staff, extra_day]
                    ).strip()
                    shift_result.append({
                        "Name": staff,
                        "日付": extra_day,
                        "専属業務": "休み",
                        "月間表示": mark,
                        "月間表示_赤": mark in {"出", "×"},
                        "兼務業務": "",
                        "半休": "",
                        "マスター時間帯": "",
                        "実習時間帯": "",
                        "当直": "なし",
                    })
        monthly_file = CalendarCreator.mk_monthly_shift_schedule(
            pd.DataFrame(shift_result),
            year,
            month,
            weekly_dir,
            holidays=holidays,
            outpatient_names=outpatient_names,
            offrequest_day=attendance_offrequest_day,
            staff=optimizer.staff,
        )
        print(f"月間シフト表を出力しました: {monthly_file}")
    