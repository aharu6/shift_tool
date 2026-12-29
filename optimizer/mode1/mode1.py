import jpholiday
import tkinter.filedialog
import os
from pathlib import Path
from decimal import Decimal, InvalidOperation
import pandas as pd
from get_previous_data import GetPreviousData
from required_staff import RequiredStaff
from optimizer.method.staff_name_matching import build_former_name_map, normalize_name_index, normalize_staff_name, validate_name_alignment
from optimizer.method.staff_conditions import (
    default_staff_conditions_json_path,
    read_staff_conditions,
)
from optimizer.mode1.shift_optimizer import ShiftOptimizer
from ortools.sat.python import cp_model
from create_calender import CalendarCreator
from optimizer.method.baseshiftoptimizer import BaseShiftOptimizer
from optimizer.method.calendar_dates import limit_schedule_input_columns
from optimizer.method.hope_symbol_check import confirm_unknown_hope_symbols
iDir = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
class Mode1Optimizer:
    @staticmethod
    def _parse_offrequest_day(value):
        try:
            days = Decimal(value)
        except InvalidOperation as exc:
            raise ValueError("指定休日数は0以上の0.5日単位で入力してください") from exc
        if not days.is_finite() or days < 0 or days * 2 != (days * 2).to_integral_value():
            raise ValueError("指定休日数は0以上の0.5日単位で入力してください")
        return float(days)
        
    @staticmethod
    def _choose_january_carryover(hope_list_pass, staff_names, hope_list,
                                  hope_list_for_output, csv_carryover):
        """1月作成時、1月1〜3日の扱いをユーザーに選んでもらう（#326）。

        1月希望表の1月1〜3日には、12月で決定済みの内容（黒字の転記）と
        本人の希望（赤字）が混在している。どちらで処理するかを
        コマンドラインで選択させる:

        - 1: 希望表の色で区別する。黒字は12月の決定として固定し
          （希望としての判定はしない）、赤字は本人の希望として扱う。
          12月結果CSVの引き継ぎより希望表を正とする
        - 2: 現行どおり。引数で渡された csv_carryover（12月結果CSVの
          読み込み結果）をそのまま使う

        戻り値は、最適化に渡す carryover（色方式の辞書、csv_carryover、
        または None）。色方式を選んだ場合は、黒字セルを希望リスト
        （計算用・出力用とも）から中立化（「なし」）してから返す。
        """
        print("\n1月1〜3日の扱いを選んでください:")
        print("  1: 希望表の色で区別する（黒字=12月の決定として固定、赤字=希望）")
        print("  2: 現行どおり（12月結果CSVがあれば引き継ぎ、なければ引き継ぎなし）")
        print("  ※ 12月結果CSVは、前月（12月）にmode1でシフトを作成したときに自動でできたファイルです")
        choice = input("番号を入力してください [1/2]: ").strip()
        if choice != "1":
            if choice != "2":
                print("1/2以外が入力されたため、現行どおり処理します")
            return csv_carryover

        built, black_cells = GetPreviousData._build_hope_color_carryover(
            hope_list_pass, staff_names
        )
        if built is None:
            print("希望表の1月1〜3日に黒字の記入がなかったため、現行どおり処理します")
            return csv_carryover

        # 黒字セルは決定済みの転記なので、希望リスト側では希望として
        # 扱わないよう中立化する（固定は carryover 側で行う）
        for frame in (hope_list, hope_list_for_output):
            for name, day in black_cells:
                if name not in frame.index:
                    continue
                column = next(
                    (c for c in frame.columns if str(c).strip() == str(day)),
                    None,
                )
                if column is not None:
                    frame.loc[name, column] = "なし"
        print(
            f"希望表の黒字 {len(black_cells)} 件を12月の決定として固定します"
            "（赤字は希望として扱います）"
        )
        return built

    def mode1_initial_shift(year=None, month=None, offrequest_day=None):
        print("初回の当直・出勤有無を決めるモードが選択されました。")
        print("シフト作成を開始します。対象年と対象月はこれから入力してください。入力は半角でお願いします。\n"
            "入力が終わったらEnterキーで次に進みます。\n"
            "\n"
            "Enterキーで進んだ後、一つ前に戻りたい場合・入力をし直したい場合・作成をキャンセルしたい場合は一旦終了が必要です。\n"
            "Control+Cでキャンセルできます。"
            "\n")
        """
        ==============================================================
        1. 入力受付
        ==============================================================
        """
        # 起動画面（#374）で入力済みの場合はコンソール入力を省略する
        if year is None:
            year = int(input("対象年を入力してください（例：2026）: "))
        if month is None:
            month = int(input("対象月を入力してください（例：1～12）: "))
        if offrequest_day is None:
            offrequest_day = Mode1Optimizer._parse_offrequest_day(
                input("作成する月の指定休日数を入力してください（0.5日単位）: ")
            )
        if month < 1 or month > 12:
            print("エラー: 月は1から12の範囲で指定してください。")
            return 1
        #日曜祝日の取得
        holidays = jpholiday.month_holidays(year=year,month=month)
        #staff_list_pass = input("スタッフリストのファイルパスを入力してください（例：staff_list.xlsx）: ")
        #月毎にスタッフ条件が変わるものは関数で変更(新人の条件など)
        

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
            return 1
        print(f"スタッフ条件JSONを使います: {staff_list_pass}")

        #旧姓→現姓の対応表を作る（#130・#70）。前月データの読み込み・集計で
        #旧姓を現姓に寄せて同一人物として扱うために使う。スタッフ条件の
        #本読み込みは従来どおり後段で行うため、ここで読めない場合は
        #対応表なしで進め、エラーは後段の読み込みで surface させる
        try:
            former_name_map = build_former_name_map(
                read_staff_conditions(staff_list_pass, year, month)
            )
        except Exception:
            former_name_map = {}

        previous_month_shift = GetPreviousData._load_previous_month_shift(former_name_map, year, month)#前月のシフト
        previous_month_oncall_counts = (
            dict(previous_month_shift.attrs.get('oncall_counts', {}))
            if previous_month_shift is not None else {}
        )
        previous_month_shift = GetPreviousData._cleaning_previous_month_shift(previous_month_shift, former_name_map)
        #前月の希望（任意入力、#157）。前月シフトの「指」が希望の指定休か割り当てかを区別するために使う
        previous_month_hope = GetPreviousData._load_previous_month_hope(year=year, month=month)
        previous_month_oncall_staff_ids = GetPreviousData._extract_previous_month_oncall_staff_ids(
            previous_month_shift
        )
        if not previous_month_oncall_staff_ids:
            previous_month_oncall_staff_ids = GetPreviousData._load_previous_month_oncall_staff_ids(
                year=year, month=month
            )
        previous_shift_files = GetPreviousData._load_previous_month_shifts_files()
        if previous_shift_files is None:
            print("当直履歴の選択が中止されたため、シフト作成を終了します。")
            return 1
        previous_month_shifts = GetPreviousData._read_previous_month_shifts_files(
            previous_shift_files
        )
        if previous_month_shifts is None:
            print("当直履歴の読み込みが中止されたため、シフト作成を終了します。")
            return 1
        #前月の当直回数集計
        previous_oncall_counts = GetPreviousData._sum_previous_month_shifts(previous_month_shifts, former_name_map)# 前月の当直回数を集計
        previous_months_with_two_oncalls = (
            GetPreviousData._count_previous_months_with_two_oncalls(previous_month_shifts, former_name_map)
        )# 過去に当直が月ちょうど2回だった回数を集計
        previous_year_end_shift = None
        previous_year_december_30_staff = set()
        previous_december_31_staff = set()
        previous_january_1_staff = set()
        previous_january_2_staff = set()
        previous_january_3_staff = set()
        if month in (12, 1):
            try:
                previous_year_end_shift = GetPreviousData._load_previous_year_end_shift(year, month)
                days = (30, 31) if month == 12 else (1, 2, 3)
                previous_worked = GetPreviousData._load_previous_year_worked_staff(
                    year, month, previous_year_end_shift, days
                )
            except ValueError as e:
                print(f"エラー: {e}")
                return 1
            if month == 12:
                previous_year_december_30_staff = previous_worked[30]
                previous_december_31_staff = previous_worked[31]
                previous_january_shift = GetPreviousData._load_previous_year_end_shift(
                    year + 1, 1
                )
                previous_january_worked = GetPreviousData._load_previous_year_worked_staff(
                    year + 1, 1, previous_january_shift, (1, 2, 3)
                )
                previous_january_1_staff = previous_january_worked[1]
                previous_january_2_staff = previous_january_worked[2]
                previous_january_3_staff = previous_january_worked[3]
            else:
                previous_january_1_staff = previous_worked[1]
                previous_january_2_staff = previous_worked[2]
                previous_january_3_staff = previous_worked[3]

        #フロア毎の必要人数リストを作成
        required_num_list = RequiredStaff(year=year, month=month, date=1, section=None)
        # Name列をキーにしてスタッフ条件と希望リストを突合する
        staff_list_df = read_staff_conditions(staff_list_pass, year, month)
        staff_list_df = normalize_name_index(
            staff_list_df,
            source_label=staff_list_pass,
            name_column="Name",
            allow_index_fallback=False,
        )
        previous_december_carryover = None
        if month == 1:
            try:
                previous_december_carryover = GetPreviousData._load_december_carryover(
                    year, staff_list_df.index
                )
                if previous_december_carryover is None:
                    print(
                        "12月の確定データがないため、1月1日から3日も"
                        "1月シフトとして作成します。"
                    )
            except ValueError as exc:
                print(f"エラー: {exc}")
                return 1

        # 「読み込み用ファイル/希望表」に対象年月のファイルがあれば
        # 自動選択する（#336）。候補が無ければダイアログ。
        hope_choice = GetPreviousData._choose_dated_input_file(
            "希望表", "希望表", year, month
        )
        if hope_choice == "dialog":
            hope_list_pass = tkinter.filedialog.askopenfilename(
                title="希望リストのファイルを選択してください",
                initialdir=iDir,
                filetypes=[("Excel files", "*.xlsx"), ("All files", "*.*")]
            )
        else:
            hope_list_pass = str(hope_choice)
        if not hope_list_pass:
            print("エラー: 希望リストのファイルが選択されませんでした。")
            return 1
        hope_list = pd.read_excel(hope_list_pass,skiprows=[1])
        #1列目は何もデータが入っていないので削除,1行目は削除しない
        hope_list = hope_list.iloc[:, 1:]
        #○月→"Name"に変更
        hope_list.rename(columns={hope_list.columns[0]: "Name"}, inplace=True)
        #31日分までの列に絞る,該当付きが28日までなら28日までの列,30日までなら30日までの列に絞る
        # 出力用には翌1月5日分まで残し、配置計算用は1月3日までに絞る（#277）
        hope_list_for_output = limit_schedule_input_columns(
            hope_list, month, december_limit=37
        )
        hope_list = limit_schedule_input_columns(hope_list, month)

        #スペーサー行など"Name"列が空の行は正規化前に削除する
        hope_list = hope_list[hope_list["Name"].notna()]

        hope_list = normalize_name_index(
            hope_list,
            source_label=hope_list_pass,
            name_column="Name",
            allow_index_fallback=True,
        )
        #NaNは"なし"に置換する
        hope_list = hope_list.replace(pd.NA, "なし")
        validate_name_alignment(staff_list_df, hope_list)
        # 認識できない希望記号は黙って無視されてしまう（希望の漏れ）ため、
        # 読み込み直後にチェックして警告・続行確認する（#342）
        if not confirm_unknown_hope_symbols(hope_list, year, month):
            print("希望表の記号を直してから、もう一度実行してください。")
            return 1
        hope_list_for_output = hope_list_for_output[
            hope_list_for_output["Name"].notna()
        ]
        hope_list_for_output = normalize_name_index(
            hope_list_for_output,
            source_label=hope_list_pass,
            name_column="Name",
            allow_index_fallback=True,
        ).replace(pd.NA, "なし")

        # 1月作成時は、1月1〜3日の扱い（希望表の色方式か現行どおりか）を
        # ユーザーに選んでもらう（#326）。色方式では黒字セルが希望リスト
        # から中立化されるため、最適化の構築より前に行う
        if month == 1:
            previous_december_carryover = Mode1Optimizer._choose_january_carryover(
                hope_list_pass,
                list(staff_list_df.index),
                hope_list,
                hope_list_for_output,
                previous_december_carryover,
            )

        ##休み希望・制約条件を組み込んだshift_requests_専属、shift_requests_兼務　,shift＿requests_当直を作成
        """
        ========================================
        2. 変数定義
        ========================================    
        """
        try:
            optimizer = ShiftOptimizer(year=year,month=month,holidays=holidays,
                                    offrequest_day = offrequest_day,
                                    staff_list_pass=staff_list_pass,
                                    hope_list=hope_list,
                                    previous_month_oncall_staff_ids=previous_month_oncall_staff_ids,
                                    previous_oncall_counts=previous_oncall_counts,
                                    previous_month_oncall_counts=previous_month_oncall_counts,
                                    previous_months_with_two_oncalls=previous_months_with_two_oncalls,
                                    previous_month_shift=previous_month_shift,
                                    previous_month_hope=previous_month_hope,
                                    previous_year_end_shift=previous_year_end_shift,
                                    previous_year_december_30_staff=previous_year_december_30_staff,
                                    previous_december_31_staff=previous_december_31_staff,
                                    previous_january_1_staff=previous_january_1_staff,
                                    previous_january_2_staff=previous_january_2_staff,
                                    previous_january_3_staff=previous_january_3_staff,
                                    previous_december_carryover=previous_december_carryover)
            print("シフト最適化モデルの初期化が完了しました。")
            BaseShiftOptimizer._get_days_in_month(optimizer)
            optimizer.create_variables()
            
        
            """
            ========================================
            3. 最適化モデル構築
            ========================================
            """
            #全ての制約を一括適用
            optimizer._init_constraints()#初期化
            optimizer.apply_all_constraints()

            
            
            
            solver = cp_model.CpSolver()
            solver.parameters.log_search_progress = True  # 探索ログを有効化
            solver.parameters.max_time_in_seconds = 1800 # タイムアウトを30分に設定（#293。900秒からの延長はPR #290の実測比較に基づく）
            solver.parameters.relative_gap_limit = 0.03 # 最適性ギャップの制限を3%に設定
            validation_message = optimizer.model.Validate()
            print(f"\n=====モデル検証======\n")
            print(f"Validation Message: {validation_message}")
            
            print("\n===== モデル統計 =====")
            print(optimizer.model.ModelStats())

            status = solver.Solve(optimizer.model)
            if status == cp_model.INFEASIBLE:
                optimizer.model.write_constraint_diagnostics(
                    optimizer.year,
                    optimizer.month,
                    solver=solver,
                )

            status_name = solver.StatusName(status)
            print(f"\n== ソルバー結果 ==")
            print(f"Solver Status: {status_name}")
            print(f"status code: {status}")
            print(f"wall_time: {solver.WallTime()}")
            print(f"response_status: {solver.ResponseStats()}")
            

            """
            ========================================
            6. 結果の出力
            ========================================
            休みに全て指定休を入れていき、最後に希望の休みの日に有給を入れていく
            病棟グループ別の並び替えから、年代順の並び方へ変更をする
            
            """
            
            if status == cp_model.OPTIMAL or status == cp_model.FEASIBLE:
                print("シフトの最適化が成功しました。")
                
                # DataFrameで結果を整理
                shift_result = []
                for staff in optimizer.staff.index:
                    staff_name = staff
                    print(f"ソルバー解決後のスタッフ: {staff_name}")
                    for day in range(1, optimizer.days + 1):
                        work_status = optimizer.get_primary_work_status(
                            solver, staff, day
                        )
                        periods = optimizer.get_primary_period_status(solver, staff, day)
                        optional = optimizer.optional_half_work.get((staff, day))
                        time_mark = ""
                        if optional is not None and periods is not None:
                            time_mark = (
                                "AM出PM出" if all(periods)
                                else "PM指" if periods[0] else "AM指"
                            )
                        elif periods is not None and optimizer.get_half_day_hope(staff, day) is not None:
                            column = optimizer.hope_input_columns[day]
                            time_mark = str(optimizer.hope_input.loc[staff, column]).strip()
                        row = {
                            'Name': staff,
                            '日付': day,
                            '勤務状態': (
                                '未判定'
                                if work_status is None
                                else '出勤' if work_status else '非出勤'
                            ),
                            '当直': [],
                            'AM勤務': None if periods is None else int(periods[0]),
                            'PM勤務': None if periods is None else int(periods[1]),
                            '勤務時間': time_mark,
                        }
                        #当直の結果を出力、スタッフ・日付毎につきあり/なしかを記載
                        row['当直'] = []
                        if hasattr(optimizer,'night_shifts'):
                            for other_staff in optimizer.staff.index:
                                pair_var = optimizer.get_oncall_pair(staff, other_staff, day)
                                if pair_var is None or solver.Value(pair_var) != 1:
                                    continue
                                if staff < other_staff:
                                    row['当直'].append(f'当直担当（相方: {other_staff}）')
                                else:
                                    row['当直'].append(f'当直相方（担当: {other_staff}）')
                        
                        row['当直'] = ', '.join(row['当直']) if row['当直'] else 'なし'
                        shift_result.append(row)
                
                df_result = pd.DataFrame(shift_result)
                print("\n===== シフト結果 =====")
                CalendarCreator().save_results(df_result, hope_list_for_output, optimizer, year, month)

                #日曜・祝日の出勤回数を制約と突き合わせて検証するレポートを出力
                report_path = Path("result") / f"sunday_holiday_report_{year}_{month:02d}.txt"
                optimizer.work_constraints.write_sunday_holiday_report(
                    solver, report_path
                )
                print(f"日曜・祝日出勤レポートを出力しました: {report_path}")

                #スタッフ単位の判定理由（指定休・当直）を、mode2の
                #配置不足レポート（#156）の「スタッフ判定理由」シート用に
                #CSVで受け渡す（#120）。mode1とmode2は別々に実行されるため、
                #結果フォルダ内のファイルを経由する。
                reason_rows = (
                    getattr(
                        optimizer.work_constraints,
                        'offrequest_reason_rows', [],
                    )
                    + getattr(
                        optimizer.oncall_constraints,
                        'oncall_balance_reason_rows', [],
                    )
                )
                if reason_rows:
                    reasons_path = (
                        Path("result")
                        / f"staff_reasons_{year}_{month:02d}.csv"
                    )
                    pd.DataFrame(
                        reason_rows, columns=["スタッフ名", "項目", "内容"]
                    ).to_csv(reasons_path, index=False, encoding="utf-8-sig")
                    print(f"スタッフ判定理由を出力しました: {reasons_path}")

                #専属業務の公平性を計算する スタッフ条件のFloor間にて計算する
                #TODO:第二段階で必要かも
                #_print_fairness_summary(df_result)
                
                #週ごとのシフト結果をまとめたxlsxファイルを作成#TODO:第二段階で必要かも
                #作成した結果はweeklyフォルダに格納する
                #weeklyフォルダはなければ作成する
                weekly_dir = Path("result/weekly")
                weekly_dir.mkdir(exist_ok=True)
                #週ごとのシフト結果をまとめたxlsxファイルを作成
                # weekly_files = mk_weekly_shift_schedule(df_result,year,month,weekly_dir,optimizer.staff)#TODO:第二段階で必要かも
                
                # 統計情報の表示
                print("\n===== 統計情報 =====")
                print(f"ステータス: {'最適解' if status == cp_model.OPTIMAL else '実行可能解'}")
                print(f"解決時間: {solver.WallTime()}秒")
            else:
                print("シフトの最適化に失敗しました。最適な解が見つかりませんでした。")
                return 1
        except FileNotFoundError as e:
            print(f"エラー: スタッフリストのファイルが見つかりません。パスを確認してください。詳細: {e}")
            return 1
        except Exception as e:
            print(f"予期しないエラーが発生しました。詳細: {e}")
            import traceback
            traceback.print_exc()
            return 1
        
        return 0
