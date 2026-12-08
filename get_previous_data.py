from pathlib import Path
import re
import tkinter
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile
from optimizer.method.staff_name_matching import (
    map_former_name,
    normalize_name_index,
    normalize_staff_name,
    validate_name_alignment,
    )
from config.sections import PRIMARY_SECTIONS
from config.floor_mapping import FLOOR_MAPPING
from tkinter import filedialog
import pandas as pd
from optimizer.method.half_day import is_oncall_mark, parse_half_day
from optimizer.method.staff_conditions import (
    default_staff_conditions_json_path,
    read_staff_conditions,
)
import os
iDir = os.path.abspath(os.path.dirname(__file__))

class GetPreviousData:
    def _get_previous_year_month(year: int, month: int):
        if month == 1:
            return year - 1, 12
        return year, month - 1

    def _find_previous_month_file(file_prefix: str, year: int, month: int):
        """正規名を優先し、旧来のゼロ埋めなしファイル名も読み込む。"""
        prev_year, prev_month = GetPreviousData._get_previous_year_month(year, month)
        candidates = [
            Path(f"result/{file_prefix}_{prev_year}_{prev_month:02d}.csv"),
            Path(f"result/{file_prefix}_{prev_year}_{prev_month}.csv"),
        ]
        return next((path for path in candidates if path.exists()), candidates[0])
    
    
    def _is_int_lile(c):
        """整数のように見えるかを判定する。"""
        s = str(c).strip()
        try:
            value = float(s)
        except (TypeError, ValueError):
            return False
        return value.is_integer()


    def _normalize_day_columns(columns):
        """列名を整数の文字列に正規化する。"""
        return {
            column: str(int(float(str(column).strip())))
            for column in columns
            if GetPreviousData._is_int_lile(column)
        }

    def _cleaning_previous_month_shift(shift_df, former_name_map=None):
        """
        列名を整形する
        前月シフトのDataFrameを受け取り、列名を整形して返す。

        former_name_map（旧姓→現姓）が渡された場合は、名前の正規化後に
        旧姓を現姓へ置き換える（#70: 前月と今月で名前が違う場合の照合）。
        """
        #_load_previous_month_shiftで既に処理済みの場合は二重に列を落とさない
        if shift_df is None or shift_df.empty:
            return shift_df

        if shift_df.columns[0] != "Name":
            #1列目は何もデータが入っていないので削除、1行目は削除しない
            shift_df = shift_df.iloc[:, 1:]
            # ○月→"Name"に列名を変更
            shift_df.rename(columns={shift_df.columns[0]: "Name"}, inplace=True)
        #31日分までの列に絞る、該当の月が28日までなら28日までの列、30日までなら30日までの列に絞る
        shift_df = shift_df.iloc[:, :min(32, shift_df.shape[1])]
        shift_df = shift_df[shift_df["Name"].notna()]
        
        shift_df = normalize_name_index(
            shift_df,
            source_label = "Name",
            name_column = "Name",
            allow_index_fallback=True
        )

        if former_name_map:
            # 旧姓で載っている行を現姓に寄せる（#70）。
            # normalize_name_index はインデックス側だけを正規化し、Name列は
            # 原表記（スペースあり）のままなので、両方を置き換える。
            # Name列は正規化してから対応表を引く（利用側も正規化して照合する）
            shift_df.index = [
                map_former_name(name, former_name_map) for name in shift_df.index
            ]
            if "Name" in shift_df.columns:
                def _rename_former(name):
                    normalized = (
                        normalize_staff_name(name)
                        .removesuffix("(◎のみ)")
                        .strip()
                    )
                    # 旧姓の行だけ現姓に置き換え、それ以外は原表記のまま
                    return former_name_map.get(normalized, name)

                shift_df["Name"] = [_rename_former(name) for name in shift_df["Name"]]
        
        #Name列が空の行は削除する
        shift_df = shift_df[shift_df["Name"].notna()]
        #NaNは""に置換
        shift_df.fillna("", inplace=True)
        return shift_df



    def _extract_previous_month_oncall_staff_ids(previous_month_shift):
        """前月シフトの◎から月末8日分の当直者を日付別に抽出する。"""
        if previous_month_shift is None or "Name" not in previous_month_shift.columns:
            return {}

        relative_day_columns = sorted(
            {
                int(str(column).strip())
                for column in previous_month_shift.columns
                if GetPreviousData._is_int_lile(column) and -8 <= int(str(column).strip()) <= -1
            },
            reverse=True,
        )
        if not relative_day_columns:
            return {}

        staff_names_by_day = {}
        for relative_day in relative_day_columns:
            previous_day_key = relative_day + 1
            staff_names = []
            column = str(relative_day)
            for _, row in previous_month_shift[["Name", column]].iterrows():
                if is_oncall_mark(row[column]):
                    staff_names.append(
                        normalize_staff_name(row["Name"]).removesuffix("(◎のみ)").strip()
                    )
            if staff_names:
                staff_names_by_day[previous_day_key] = staff_names
        print(f"抽出された前月末8日分の当直者: {staff_names_by_day}")
        return staff_names_by_day



    #前月複数シフトファイル
    def _load_previous_month_shifts_files_path():
        shift_folder_path = filedialog.askdirectory(
            title = "集計する過去のシフト表が入ったフォルダを選択してください",
            initialdir = iDir,
        )
        return shift_folder_path

    def _confirm_incomplete_oncall_history(message):
        while True:
            answer = input(f"{message} 続行しますか？ [y/n]: ").strip().lower()
            if answer in ("y", "yes"):
                return True
            if answer in ("n", "no"):
                return False
            print("y または n を入力してください。")

    def _history_file_year_month(shift_file):
        matches = re.findall(
            r"(?<!\d)(\d{4})[年_.\- ]+(\d{1,2})(?:月)?(?!\d)",
            shift_file.stem,
        )
        dates = {(int(year), int(month)) for year, month in matches}
        if len(dates) == 1:
            year, month = next(iter(dates))
            if year >= 1 and 1 <= month <= 12:
                return year, month

        print(f"ファイル名から年月を判定できません: {shift_file.name}")
        while True:
            value = input("年月を YYYY-MM で入力してください（中止: 0）: ").strip()
            if value == "0":
                return None
            match = re.fullmatch(r"(\d{4})[-/](\d{1,2})", value)
            if match:
                year, month = map(int, match.groups())
                if year >= 1 and 1 <= month <= 12:
                    return year, month
            print("有効な年月を YYYY-MM で入力してください。")

    def _select_previous_month_history_files(shift_files):
        by_month = {}
        for shift_file in shift_files:
            year_month = GetPreviousData._history_file_year_month(shift_file)
            if year_month is None:
                return None
            by_month.setdefault(year_month, []).append(shift_file)

        selected = []
        for (year, month), files in sorted(by_month.items()):
            if len(files) == 1:
                selected.append(files[0])
                continue
            print(f"{year}年{month}月の履歴が重複しています。集計するファイルを選択してください。")
            for number, shift_file in enumerate(files, 1):
                print(f"  {number}: {shift_file.name}")
            while True:
                value = input("番号を入力してください（中止: 0）: ").strip()
                if value == "0":
                    return None
                if value.isdecimal() and 1 <= int(value) <= len(files):
                    selected.append(files[int(value) - 1])
                    break
                print("表示された番号を入力してください。")
        print("当直履歴として集計するファイル:")
        for shift_file in selected:
            print(f"  {shift_file.name}")
        return selected

    #複数シフトファイルを読み込み　ファイル一覧を取得する
    def _load_previous_month_shifts_files():
        shift_folder_path = GetPreviousData._load_previous_month_shifts_files_path()
        shift_files = (
            sorted(Path(shift_folder_path).glob("*.xlsx"))
            if shift_folder_path else []
        )
        if not shift_files:
            if GetPreviousData._confirm_incomplete_oncall_history(
                "当直履歴ファイルが選択されていません。累計履歴なしで"
            ):
                return []
            return None
        return GetPreviousData._select_previous_month_history_files(shift_files)

    #複数ファイル一覧からreadexcelで読み込み
    def _read_previous_month_shifts_files(shift_files):
        all_shifts = []
        failed_files = []
        for shift_file in shift_files:
            try:
                shift_df = pd.read_excel(shift_file)
                #1列目は何もデータが入っていないので削除し、2列目（○月など）を"Name"に統一する
                shift_df = shift_df.iloc[:, 1:]
                if shift_df.empty or len(shift_df.columns) < 2:
                    raise ValueError("スタッフ列または日付列がありません")
                shift_df.rename(columns={shift_df.columns[0]: "Name"}, inplace=True)
                shift_df.rename(columns=GetPreviousData._normalize_day_columns(shift_df.columns), inplace=True)
                day_columns = [
                    column for column in shift_df.columns[1:]
                    if GetPreviousData._is_int_lile(column)
                    and 1 <= int(column) <= 31
                ]
                if not day_columns or shift_df.columns.duplicated().any():
                    raise ValueError("日付列がないか、列名が重複しています")
                all_shifts.append(shift_df)
            except (OSError, ValueError, IndexError, KeyError, BadZipFile, ParseError) as exc:
                print(f"前月シフトファイルの読み込みに失敗しました ({shift_file}): {exc}")
                failed_files.append(shift_file)
        if failed_files and not GetPreviousData._confirm_incomplete_oncall_history(
            f"{len(failed_files)}件の当直履歴を集計できません。読み込めた履歴のみで"
        ):
            return None
        return all_shifts
    
    #複数ファイルからこれまでの当直回数をスタッフごとに合計
    def _sum_previous_month_shifts(all_shifts, former_name_map=None):
        if not all_shifts:
            print("前月のシフトデータが存在しません")
            return {}

        shift_counts = {}
        for shift_df in all_shifts:
            for _, row in shift_df.iterrows():
                name = normalize_staff_name(row['Name']).removesuffix("(◎のみ)").strip()
                # 旧姓は現姓に寄せて同一人物として合算する（#130）
                name = map_former_name(name, former_name_map)
                for column in shift_df.columns[1:]:
                    if (GetPreviousData._is_int_lile(column)
                            and 1 <= int(float(str(column).strip())) <= 31
                            and is_oncall_mark(row[column])):
                        shift_counts[name] = shift_counts.get(name, 0) + 1
        print(f"前月までの当直回数: {shift_counts}")
        return shift_counts


    def _count_previous_months_with_two_oncalls(all_shifts, former_name_map=None):
        """スタッフごとに、当直が月2回だった過去月数を数える。"""
        two_oncall_month_counts = {}
        for shift_df in all_shifts:
            monthly_counts = {}
            for _, row in shift_df.iterrows():
                name = normalize_staff_name(row['Name']).removesuffix("(◎のみ)").strip()
                # 旧姓は現姓に寄せて同一人物として数える（#130）
                name = map_former_name(name, former_name_map)
                monthly_counts[name] = monthly_counts.get(name, 0) + sum(
                    1
                    for column in shift_df.columns[1:]
                    if GetPreviousData._is_int_lile(column)
                    and 1 <= int(float(str(column).strip())) <= 31
                    and is_oncall_mark(row[column])
                )

            for name, monthly_count in monthly_counts.items():
                if monthly_count == 2:
                    two_oncall_month_counts[name] = (
                        two_oncall_month_counts.get(name, 0) + 1
                    )

        return two_oncall_month_counts


    def _count_oncall_by_staff(shift_df, day_columns, former_name_map=None):
        """単月シフト表の◎をスタッフ別に数える。"""
        counts = {}
        for _, row in shift_df.iterrows():
            name = normalize_staff_name(row['Name']).removesuffix("(◎のみ)").strip()
            # 旧姓は現姓に寄せて同一人物として数える（#130）
            name = map_former_name(name, former_name_map)
            count = sum(1 for column in day_columns if is_oncall_mark(row[column]))
            if count:
                counts[name] = counts.get(name, 0) + count
        print(f"前月の当直回数: {counts}")
        return counts

    def _load_previous_month_shift(former_name_map=None):
        shift_path = tkinter.filedialog.askopenfilename(
            title = "前月シフトファイルを選択してください",
            initialdir=iDir,
            filetypes=[("Excel files", "*.xlsx")],
        )
        
        if not Path(shift_path).exists():
            print(f"前月シフトファイルが見つかりません: {shift_path}")
            return None
        
        try:
            shift_df = pd.read_excel(shift_path)
            #1列目は何もデータが入っていないので削除し、2列目（○月など）を"Name"に統一する
            shift_df = shift_df.iloc[:, 1:]
            shift_df.rename(columns={shift_df.columns[0]: "Name"}, inplace=True)
            shift_df.rename(columns=GetPreviousData._normalize_day_columns(shift_df.columns), inplace=True)
            day_columns = [c for c in shift_df.columns if GetPreviousData._is_int_lile(c)]
        except Exception as exc:
            print(f"前月シフトファイルの読み込みに失敗しました: {exc}")
            return None
        
        
        print(f'読み込んだシフトの確認{shift_df.head()}')
        if not day_columns:
            print(f"前月シフトに日付列が見つかりません: {shift_path}")
            return None

        max_target_day = max(int(str(c).strip()) for c in day_columns)
        print(f'前月シフトの最大日付: {max_target_day}')
        #日付の変換　　　if 日付==max_target_day:日付 == -1, (max_target_day-1) == -2と扱うための補正を行う
        for offset in range(max_target_day,-1,-1):
            shift_df.rename(columns={str(max_target_day - offset): str(-offset-1)}, inplace=True)
            print(f"前月シフトの列名を変換しました: {str(max_target_day - offset)} -> {str(-offset-1)}")
        print(f"現在のシフトデータフレーム: {shift_df.head()}")
        
        #day_columnsの更新
        day_columns = [c for c in shift_df.columns if GetPreviousData._is_int_lile(c)]
        print(f"更新後のday_columns: {day_columns}")
        previous_month_oncall_counts = GetPreviousData._count_oncall_by_staff(shift_df, day_columns, former_name_map)
        #sections.pyを使用してフロアを数字に変換 
        
        for offset_day in range(-1,-8,-1):#過去8日間を対象
            print(f"現在のターゲット日: {offset_day}")
            if str(offset_day) in day_columns:
                last_eight_days  = str(offset_day)
                if 'Name' not in shift_df.columns:
                    print(f"前月シフトファイルにスタッフ列がないため、月初連携をスキップします: {shift_path}")
                    return None
                    
                for _, row in shift_df[['Name',last_eight_days]].iterrows():
                    cell = row[last_eight_days]
                    if pd.isna(cell):
                        continue
                    cell_text = str(cell)
                    print(f"前月シフトの対象スタッフ: {row['Name']} 日付: {last_eight_days} 内容: {cell_text}")#デバッグ用
                    #sections.pyに基づいて内容を数字にマッピング
                    for section,key in PRIMARY_SECTIONS.items():
                        if key in cell_text:
                            cell_text = cell_text.replace(key, str(section))
                            shift_df.loc[row.name, last_eight_days] = cell_text
                                                
                    print(f"前月シフトの対象スタッフ: {row['Name']} 日付: {last_eight_days} 数字に変換後の内容: {cell_text}")#デバッグ用
                
        # 過去8日間のシフトデータフレームを返す
        print(f"返却する過去8日間のシフトデータフレーム: {shift_df[['Name'] + [str(offset_day) for offset_day in range(-1,-8,-1) if str(offset_day) in shift_df.columns]]}")
        last_week_df = shift_df[['Name'] + [str(offset_day) for offset_day in range(-1,-8,-1) if str(offset_day) in shift_df.columns]]
        last_week_df.attrs['oncall_counts'] = previous_month_oncall_counts
        return last_week_df

    def _find_previous_month_hope_candidates(year, month):
        """前月の希望ファイルの候補をフォルダから探す（#210）。

        「読み込み用ファイル/希望表」フォルダ内の xlsx のうち、
        ファイル名から読める年月が作成月の前月と一致するものを
        候補として返す（ファイル名の並び順）。年月判定には
        スタッフ条件で使う表記ゆれ対応（#232）を再利用する。
        フォルダが無い場合は空リスト。
        """
        from staff_conditions.convert_staff_conditions import (
            parse_year_month_text,
        )

        prev_year, prev_month = GetPreviousData._get_previous_year_month(
            year, month
        )
        folder = Path(iDir) / "読み込み用ファイル" / "希望表"
        if not folder.exists():
            return []
        candidates = []
        for path in sorted(folder.glob("*.xlsx")):
            if parse_year_month_text(path.stem) == (prev_year, prev_month):
                candidates.append(path)
        return candidates

    def _choose_previous_month_hope_path(year, month):
        """前月の希望ファイルのパスを決める（#210）。

        戻り値:
        - Path: 使うファイルが決まった場合
        - "dialog": ファイル選択ダイアログで選んでもらう場合
        - None: 前月の希望を使わない場合（従来の記号判定）

        候補が無い場合はダイアログにフォールバックする。候補が
        ある場合はコンソールに番号付きの一覧と操作案内を表示し、
        番号入力で選んでもらう（Enterのみはダイアログ、0は使わない）。
        """
        candidates = GetPreviousData._find_previous_month_hope_candidates(
            year, month
        )
        if not candidates:
            return "dialog"
        print("前月の希望ファイルの候補が見つかりました:")
        for index, path in enumerate(candidates, start=1):
            print(f"  {index}: {path.name}")
        print("操作案内:")
        print("  番号を入力すると、そのファイルを前月の希望として使います")
        print("  Enterキーのみを押すと、ファイル選択ダイアログが表示されます")
        print("  0を入力すると、前月の希望を使わず、従来通りの記号判定になります")
        answer = input("番号を入力してください: ").strip()
        if answer == "0":
            return None
        if answer.isdigit() and 1 <= int(answer) <= len(candidates):
            chosen = candidates[int(answer) - 1]
            print(f"前月の希望ファイルに {chosen.name} を使います")
            return chosen
        if answer:
            print("番号が正しくないため、ファイル選択ダイアログを表示します")
        return "dialog"

    def _load_previous_month_hope(year=None, month=None):
        """前月の希望ファイルを任意入力として読み込む（#157、#210）。

        前月シフト表の「指」が、希望で取った指定休か割り当ての指定休かを
        区別するために使う。ファイルが選択されなかった場合や読み込みに
        失敗した場合はNoneを返し、呼び出し側は従来の記号判定に
        フォールバックする（前月希望は必須ではない）。

        year/month が渡された場合は、先に「読み込み用ファイル/希望表」
        フォルダから前月の候補を探し、コンソールで選んでもらう（#210）。
        候補が無い場合と、year/month が無い場合は従来のダイアログ。

        戻り値は前月シフトと同じ形：Name列＋相対日列（"-1"が前月末日、
        過去8日分）。セルの値は希望の表記のまま（数値IDへの変換は
        ShiftOptimizer側で行う）。
        """
        hope_path = "dialog"
        if year is not None and month is not None:
            hope_path = GetPreviousData._choose_previous_month_hope_path(
                year, month
            )
        if hope_path is None:
            print("前月希望ファイルを使わないため、従来の記号判定で処理します")
            return None
        if hope_path == "dialog":
            hope_path = tkinter.filedialog.askopenfilename(
                title="前月の希望ファイルを選択してください（任意：キャンセルすると従来の記号判定で処理します）",
                initialdir=iDir,
                filetypes=[("Excel files", "*.xlsx")],
            )
        if not hope_path:
            print("前月希望ファイルが選択されなかったため、従来の記号判定で処理します")
            return None
        if not Path(hope_path).exists():
            print(f"前月希望ファイルが見つかりません: {hope_path}")
            return None

        try:
            hope_df = pd.read_excel(hope_path, skiprows=[1])
            #1列目は何もデータが入っていないので削除し、2列目（○月など）を"Name"に統一する
            hope_df = hope_df.iloc[:, 1:]
            hope_df.rename(columns={hope_df.columns[0]: "Name"}, inplace=True)
            hope_df.rename(columns=GetPreviousData._normalize_day_columns(hope_df.columns), inplace=True)
            day_columns = [c for c in hope_df.columns if GetPreviousData._is_int_lile(c)]
        except Exception as exc:
            print(f"前月希望ファイルの読み込みに失敗しました: {exc}")
            return None

        if not day_columns:
            print(f"前月希望に日付列が見つかりません: {hope_path}")
            return None

        max_target_day = max(int(str(c).strip()) for c in day_columns)
        #前月シフトと同じく、末日を-1とする相対日列に変換する
        for offset in range(max_target_day, -1, -1):
            hope_df.rename(columns={str(max_target_day - offset): str(-offset - 1)}, inplace=True)

        hope_df = hope_df[hope_df["Name"].notna()]
        try:
            hope_df = normalize_name_index(
                hope_df,
                source_label=hope_path,
                name_column="Name",
                allow_index_fallback=True,
            )
        except ValueError as exc:
            #任意入力のため、名前の不整合では全体を止めず従来判定にフォールバックする
            print(f"前月希望の名前を正規化できないため、従来の記号判定で処理します: {exc}")
            return None
        hope_df = hope_df.replace(pd.NA, "なし")

        relative_columns = [
            str(offset_day) for offset_day in range(-1, -8, -1)
            if str(offset_day) in hope_df.columns
        ]
        return hope_df[["Name"] + relative_columns]

    @staticmethod
    def _load_december_carryover(year: int, staff_names):
        """12月結果から翌1月1〜3日の確定勤務・当直ペアを読み込む。"""
        path = Path(f"result/debug/Shift_{year - 1}_12.csv")
        if not path.exists():
            return None

        try:
            shift_df = pd.read_csv(path, encoding="utf-8-sig")
        except (OSError, ValueError, pd.errors.ParserError) as exc:
            raise ValueError(f"12月からの確定シフトを読み込めません ({path}): {exc}") from exc

        if not {"Name", "日付"}.issubset(shift_df.columns):
            raise ValueError(
                f"12月からの確定シフトにName列または日付列がありません: {path}"
            )
        if not {"勤務状態", "当直"}.issubset(shift_df.columns):
            print(f"旧形式の12月シフトのため確定データを引き継がず、1月1〜3日を再作成します: {path}")
            return None

        day_values = pd.to_numeric(shift_df["日付"], errors="coerce")
        if day_values.isna().any() or (day_values % 1 != 0).any():
            raise ValueError(f"12月からの確定シフトに不正な日付があります: {path}")
        shift_df = shift_df.assign(_day=day_values.astype(int))
        carryover = shift_df[shift_df["_day"].isin((32, 33, 34))].copy()
        if carryover.empty:
            return None

        carryover["_staff"] = carryover["Name"].map(
            lambda name: normalize_staff_name(name).removesuffix("(◎のみ)").strip()
        )
        if carryover.duplicated(["_staff", "_day"]).any():
            raise ValueError(f"12月からの確定シフトに重複したスタッフ・日付があります: {path}")
        expected_staff = set(staff_names)
        name_set = expected_staff
        assignments = {"attendance": {}, "oncall_pairs": {}}
        period_columns = {"AM勤務", "PM勤務"}
        if period_columns & set(shift_df.columns) and not period_columns.issubset(shift_df.columns):
            raise ValueError(f"12月からの確定シフトの勤務時間帯列が不完全です: {path}")
        if period_columns.issubset(shift_df.columns):
            assignments["period_attendance"] = {}
            assignments["period_marks"] = {}
        for day in (32, 33, 34):
            day_rows = carryover[carryover["_day"] == day]
            if day_rows.empty:
                continue
            if set(day_rows["_staff"]) != expected_staff:
                raise ValueError(
                    f"12月からの確定シフトの1月{day - 31}日スタッフが現在のスタッフ一覧と一致しません"
                )

            day_number = day - 31
            attendance_values = day_rows["勤務状態"].map(
                lambda value: "" if pd.isna(value) else str(value).strip()
            )
            unresolved_values = {"", "未判定", "未確定"}
            if attendance_values.isin(unresolved_values).all():
                attendance_confirmed = False
            elif attendance_values.isin({"出勤", "非出勤"}).all():
                attendance_confirmed = True
                assignments["attendance"].update({
                    (row["_staff"], day_number): str(row["勤務状態"]).strip() == "出勤"
                    for _, row in day_rows.iterrows()
                })
            else:
                raise ValueError(
                    f"12月からの確定シフトの1月{day_number}日の勤務状態が混在または不正です"
                )

            if "period_attendance" in assignments:
                for _, row in day_rows.iterrows():
                    values = [row["AM勤務"], row["PM勤務"]]
                    if all(pd.isna(value) or str(value).strip() in {"", "未確定", "未判定"} for value in values):
                        continue
                    if not attendance_confirmed or any(
                        pd.isna(value) or str(value).strip() not in {"0", "1", "0.0", "1.0"}
                        for value in values
                    ):
                        raise ValueError(f"12月からの確定シフトの勤務時間帯が不正です: {path}")
                    periods = tuple(bool(int(float(value))) for value in values)
                    if any(periods) != assignments["attendance"][row["_staff"], day_number]:
                        raise ValueError(f"12月からの確定シフトの勤務時間帯が勤務状態と矛盾します: {path}")
                    key = (row["_staff"], day_number)
                    assignments["period_attendance"][key] = periods
                    mark = row.get("勤務時間")
                    if pd.notna(mark) and str(mark).strip():
                        half = parse_half_day(mark)
                        if half is None or tuple(half[0][p] for p in ("AM", "PM")) != periods:
                            raise ValueError(f"12月からの確定シフトの勤務時間が勤務時間帯と矛盾します: {path}")
                        assignments["period_marks"][key] = str(mark).strip()

            participants = {}
            for _, row in day_rows.iterrows():
                value = str(row["当直"]).strip()
                if value in ("", "なし", "nan", "未判定", "未確定", "◎"):
                    continue
                match = re.fullmatch(r"当直(担当|相方)（(相方|担当):\s*(.+)）", value)
                if not match:
                    raise ValueError(f"12月からの確定シフトの当直表記を解釈できません: {value}")
                role, partner_role, partner = match.groups()
                if partner_role != ("相方" if role == "担当" else "担当"):
                    raise ValueError(f"12月からの確定シフトの当直表記を解釈できません: {value}")
                partner = normalize_staff_name(partner).removesuffix("(◎のみ)").strip()
                if partner not in name_set or partner == row["_staff"]:
                    raise ValueError(f"12月からの確定シフトの当直相手が不正です: {value}")
                participants[row["_staff"]] = (role, partner)

            if not participants:
                continue
            if len(participants) != 2:
                raise ValueError(f"12月からの確定シフトの1月{day_number}日の当直ペアが不完全です")
            if {role for role, _ in participants.values()} != {"担当", "相方"}:
                raise ValueError(f"12月からの確定シフトの1月{day_number}日の当直役割が不正です")
            pair = tuple(sorted(participants))
            for staff, (_, partner) in participants.items():
                if attendance_confirmed and not assignments["attendance"][staff, day_number]:
                    raise ValueError(
                        f"12月からの確定シフトの1月{day_number}日に当直スタッフが出勤扱いではありません: {staff}"
                    )
                if partner != (pair[1] if staff == pair[0] else pair[0]):
                    raise ValueError(f"12月からの確定シフトの1月{day_number}日に当直ペアが一致しません")
            assignments["oncall_pairs"][day_number] = pair
        return assignments if assignments["attendance"] or assignments["oncall_pairs"] else None

    def _load_previous_year_end_shift(year, month):
        """前年の同月の年末年始シフトExcelを読み込む。"""
        if month not in (12, 1):
            return None
        path = filedialog.askopenfilename(
            title=f"前年{year - 1}年{month}月シフトファイルを選択してください",
            initialdir=iDir,
            filetypes=[("Excel files", "*.xlsx")],
        )
        if not path:
            raise ValueError(f"前年{month}月のシフトファイルが選択されませんでした。")
        try:
            shift_df = pd.read_excel(path)
        except (OSError, ValueError, BadZipFile) as exc:
            raise ValueError(f"前年{month}月のシフトファイルを読み込めません: {exc}") from exc
        if len(shift_df.columns) < 3:
            raise ValueError(f"前年{month}月シフトにスタッフ名または日付列がありません: {path}")
        shift_df = shift_df.iloc[:, 1:].copy()
        shift_df.rename(columns={shift_df.columns[0]: "Name"}, inplace=True)
        shift_df.rename(columns=GetPreviousData._normalize_day_columns(shift_df.columns), inplace=True)
        if not any(GetPreviousData._is_int_lile(c) for c in shift_df.columns):
            raise ValueError(f"前年{month}月シフトに日付列がありません: {path}")
        return shift_df

    def _load_previous_year_december_30_staff(year: int, previous_year_end_shift):
        """選択済みの前年12月シフトと前年スタッフ条件から30日の勤務者を抽出する。"""
        return GetPreviousData._load_previous_year_worked_staff(
            year, 12, previous_year_end_shift, (30,)
        )[30]

    def _load_previous_year_worked_staff(year: int, month: int, previous_year_end_shift, days):
        """前年のシフトとスタッフ条件から指定日の勤務者をまとめて抽出する。"""
        if previous_year_end_shift is None or "Name" not in previous_year_end_shift.columns:
            raise ValueError(f"前年{month}月シフトにスタッフ名の列がありません。")
        columns = {}
        for day in days:
            day_columns = [
                column for column in previous_year_end_shift.columns
                if GetPreviousData._is_int_lile(column) and int(float(str(column).strip())) == day
            ]
            if len(day_columns) != 1:
                raise ValueError(f"前年{month}月シフトの{day}日列が存在しないか重複しています。")
            columns[day] = day_columns[0]

        # 前年分も同じスタッフ条件JSONから年月で絞って読む（#291）。
        # ファイル選択ダイアログは廃止した。
        staff_path = str(default_staff_conditions_json_path())
        try:
            staff_df = read_staff_conditions(staff_path, year - 1, month)
        except (OSError, ValueError, BadZipFile) as exc:
            raise ValueError(f"前年{month}月のスタッフ条件をJSONから読み込めません: {exc}") from exc
        if not {"Name", "Floor"}.issubset(staff_df.columns):
            raise ValueError(f"前年{month}月のスタッフ条件にName列またはFloor列がありません。")
        staff_df = normalize_name_index(
            staff_df, source_label=staff_path, name_column="Name", allow_index_fallback=False
        )
        floor = staff_df["Floor"].astype(str).str.strip()
        outpatient_staff = set(
            staff_df.index[floor.isin({"外来", str(FLOOR_MAPPING["外来"]), f'{FLOOR_MAPPING["外来"]}.0'})]
        )

        worked_staff = {day: set() for day in days}
        unknown_names = set()
        off_markers = ("休", "指", "有", "夏", "慶", "育", "産", "特", "研", "学")
        for _, row in previous_year_end_shift.iterrows():
            name = normalize_staff_name(row["Name"]).removesuffix("(◎のみ)")
            if not name or name.startswith("指定休"):
                continue
            if name not in staff_df.index:
                unknown_names.add(name)
                continue
            if name in outpatient_staff:
                continue
            for day, column in columns.items():
                value = row[column]
                mark = "出" if pd.isna(value) or not str(value).strip() else str(value).strip()
                if mark != "0" and not any(marker in mark for marker in off_markers):
                    worked_staff[day].add(name)
        if unknown_names:
            raise ValueError(
                f"前年{month}月のスタッフ条件に存在しないスタッフ: " + ", ".join(sorted(unknown_names))
            )
        for day, names in worked_staff.items():
            print(f"前年{month}月{day}日の勤務者を読み込みました: {len(names)}名")
        return worked_staff

    def _load_previous_month_oncall_staff_ids(year: int, month: int):    
        prev_year, prev_month = GetPreviousData._get_previous_year_month(year, month)
        oncall_csv = GetPreviousData._find_previous_month_file("oncall_shift_wide", year, month)
        if not oncall_csv.exists():
            print(f"前月当直ファイルが見つかりません: {oncall_csv}")
            return []
        
        try:
            oncall_df = pd.read_csv(oncall_csv, encoding='utf-8-sig')
        except Exception as exc:
            print(f"前月当直ファイルの読み込みに失敗しました: {exc}")
            return []
        
        print(f"前月当直csvファイルの読み込み成功: {oncall_csv}")

        day_columns = [c for c in oncall_df.columns if str(c).strip().isdigit()]
        if not day_columns:
            raise ValueError(f"前月当直ファイルに日付列が見つかりません: {oncall_csv}")

        staff_names_dict = {}#日付：staff_name
        
        # 前月　最終日の７日前〜最終日
        for offset in range(7,-1,-1):
            target_day = max(int(str(c).strip()) for c in day_columns) - offset
            target_day = str(target_day)
            if target_day in day_columns:
                last_seven_days_column = target_day
                if 'Name' not in oncall_df.columns:
                    print(f"前月当直ファイルにスタッフ列がないため、月初連携をスキップします: {oncall_csv}")
                    return []

                for _, row in oncall_df[['Name', last_seven_days_column]].iterrows():
                    cell = row[last_seven_days_column]
                    if pd.isna(cell):
                        continue
                    cell_text = str(cell)
                    
                    if  ('当直担当' in cell_text) or('当直相方' in cell_text):
                        staff_names_dict.setdefault(int(last_seven_days_column), []).append(row['Name'])
                print(f"前月末7日間の当直者を読み込みました: {prev_year}/{prev_month:02d} 対象={staff_names_dict}")
        if not staff_names_dict:
            print(f"前月末7日間の当直者が見つかりませんでした: {oncall_csv}")
        return staff_names_dict
