from ortools.sat.python import cp_model
import pandas as pd
from collections.abc import Mapping
from config.sections import PRIMARY_SECTIONS
from config.concurrent_sections import CONCURRENT_SECTIONS
from config.hope_mapping import HOPE_MAPPING, normalize_hope_string
from optimizer.mode1.primary_shift.work_constraints import WorkConstraints  
from optimizer.mode2.concurrent_shift.meeting_constraints import MeetingConstraints
from optimizer.mode1.night_shift.oncall_constraints import OncallConstraints
from optimizer.mode2.concurrent_shift.concurrent_constraints import ConcurrentConstraints
from optimizer.method.staff_name_matching import normalize_name_index, validate_name_alignment
from optimizer.method.staff_conditions import read_staff_conditions
from optimizer.mode1.constraint_diagnostics import TrackedCpModel
from optimizer.method.baseshiftoptimizer import BaseShiftOptimizer
from optimizer.method.calendar_dates import extend_period_holidays
from optimizer.method.half_day import parse_half_day
from optimizer.method.hope_dates import build_hope_day_column_map

class ShiftOptimizer(BaseShiftOptimizer):
    def __init__(self,year,month,holidays,staff_list_pass,hope_list,offrequest_day,
                previous_month_oncall_staff_ids=None,previous_month_shift=None,previous_month_hope=None,previous_year_end_shift=None,
                previous_year_december_30_staff=None,previous_december_31_staff=None,
                previous_january_1_staff=None,
                previous_january_2_staff=None,
                previous_january_3_staff=None,
                previous_oncall_counts=None,
                previous_month_oncall_counts=None,
                previous_months_with_two_oncalls=None,
                previous_december_carryover=None):
        """
        シフト最適化
        専任業務を定義

        Args:
            year (_type_): 作成する年
            month (_type_): 作成する月
            staff_list_pass (_type_): スタッフ条件
            hope_list (_type_): 希望の休みリスト        
        """
        self.model = TrackedCpModel()
        self.year = year
        self.month = month
        self.offrequest_day = offrequest_day# 月間の指定休
        self.days = BaseShiftOptimizer._get_schedule_days(self)
        self.holidays = extend_period_holidays(year, month, self.days, holidays)
        self.staff = read_staff_conditions(staff_list_pass, year, month)
        self.staff = normalize_name_index(
            self.staff,
            source_label=staff_list_pass,
            name_column="Name",
            allow_index_fallback=False,
        )
        for column in ('当直', '休職', '主任以上', '当直月1回'):
            if column in self.staff.columns:
                self.staff[column] = ShiftOptimizer._normalize_boolean_column(self.staff[column])
        #floorカラムを数値IDに変換
        if 'Floor' in self.staff.columns:
            self.staff['Floor'] = ShiftOptimizer._normalize_floor_column(self.staff['Floor'])
        #floor2カラムを数値IDに変換
        if 'Floor2' in self.staff.columns:
            self.staff['Floor2'] = ShiftOptimizer._normalize_floor_column(self.staff['Floor2'])
        #floor3カラムを数値IDに変換
        if 'Floor3' in self.staff.columns:
            self.staff['Floor3'] = ShiftOptimizer._normalize_floor_column(self.staff['Floor3'])
            
        self.hope_list = normalize_name_index(
            hope_list,
            source_label="希望リスト",
            name_column="Name",
            allow_index_fallback=True,
        )
        if "Name" in self.hope_list.columns:
            self.hope_list = self.hope_list.drop(columns=["Name"])
        validate_name_alignment(self.staff, self.hope_list)
        self.hope_input = self.hope_list.copy()
        self.hope_input_columns = build_hope_day_column_map(
            self.hope_input.columns, year, month, self.days
        )
        carryover_oncall_requests = []
        if month == 1 and previous_december_carryover:
            for (staff, day), mark in previous_december_carryover.get("period_marks", {}).items():
                column = self.hope_input_columns.get(day)
                if column is None or staff not in self.hope_input.index:
                    raise ValueError(f"確定シフトのスタッフまたは日付が希望表にありません: {staff}, {day}日")
                value = self.hope_input.loc[staff, column]
                if pd.isna(value) or str(value).strip() in {"", "なし"}:
                    self.hope_input.loc[staff, column] = mark
                    self.hope_list.loc[staff, column] = mark
                elif str(value).strip() in {"×", "当×", "当直不可"}:
                    combined = f"{mark.removesuffix('×')}×"
                    self.hope_input.loc[staff, column] = combined
                    self.hope_list.loc[staff, column] = combined
                elif str(value).strip() in {"◎", "当直", "当"}:
                    self.hope_input.loc[staff, column] = mark
                    self.hope_list.loc[staff, column] = mark
                    carryover_oncall_requests.append((staff, column))
        self.prev_month_shift = previous_month_shift
        #前月の希望リスト（任意入力、#157）。前月シフトと同じ相対日列（"-1"が前月末日）で、
        #「指」が希望の指定休かどうかを区別するために使う。値の変換は下で行う
        self.prev_month_hope = previous_month_hope
        if self.prev_month_hope is not None:
            #前月希望も当月の希望リストと同じく数値IDに変換しておく
            for column in self.prev_month_hope.columns:
                if column == "Name":
                    continue
                self.prev_month_hope[column] = self.prev_month_hope[column].apply(
                    self._normalize_mode1_hope
                )
        self.previous_oncall_counts = dict(previous_oncall_counts or {})
        self.previous_month_oncall_counts = dict(previous_month_oncall_counts or {})
        self.previous_months_with_two_oncalls = dict(
            previous_months_with_two_oncalls or {}
        )
        self.prev_month_oncall_staff_by_day = (
            dict(previous_month_oncall_staff_ids)
            if isinstance(previous_month_oncall_staff_ids, Mapping)
            else {}
        )
        last_prev_day = (
            max(self.prev_month_oncall_staff_by_day)
            if self.prev_month_oncall_staff_by_day
            else None
        )
        self.prev_month_oncall_staff_ids = set(
            self.prev_month_oncall_staff_by_day.get(last_prev_day, [])
            if last_prev_day is not None
            else (previous_month_oncall_staff_ids or [])
        )
        self.prev_year_end_shift = previous_year_end_shift #前年度の年末年始のシフト
        self.previous_year_december_30_staff = set(previous_year_december_30_staff or [])#12/30の勤務者
        self.previous_december_31_staff = set(previous_december_31_staff or [])#12/31の勤務者
        self.previous_january_1_staff = set(previous_january_1_staff or [])#1/1の勤務者
        self.previous_january_2_staff = set(previous_january_2_staff or [])#1/2の勤務者
        self.previous_january_3_staff = set(previous_january_3_staff or [])#1/3の勤務者
        self.previous_december_carryover = previous_december_carryover
        # 当直明け制約はデフォルトで厳密モードとし、翌日以外の明けを禁止する
        self.strict_oncall_nextday = True
        #希望リストを数値IDに変換
        for column in self.hope_list.columns:
            self.hope_list[column] = self.hope_list[column].apply(
                self._normalize_mode1_hope
            )
        for staff, column in carryover_oncall_requests:
            self.hope_list[column] = self.hope_list[column].astype(object)
            value = self.hope_list.loc[staff, column]
            self.hope_list.at[staff, column] = (
                [*value, 8] if isinstance(value, list) else [value, 8]
            )
        self.primary_sections = PRIMARY_SECTIONS.keys()
        self.concurrent_sections = CONCURRENT_SECTIONS.keys()        
        self.shifts = {}
        self.concurrent_shifts = {}
        self.am_shifts = {}
        self.pm_shifts = {} # 午後業務用の変数辞書を追加
        self.night_shifts = {}  # 当直業務用の変数辞書を追加
        self.porifa_tuesday_vars = {}  # ポリファ火曜開催決定変数 {day: BoolVar}
        self.porifa_friday_vars = {}  # ポリファ金曜開催決定変数 {day: BoolVar}
        self.objective_terms = []  # 目的関数は最後に1回だけ設定する
        self.optional_half_work = {}

    def get_half_day_hope(self, staff, day):
        column = self.hope_input_columns.get(day)
        if column is None:
            return None
        return parse_half_day(self.hope_input.loc[staff, column])

    @staticmethod
    def _normalize_mode1_hope(value):
        """
        希望セルの表記を数値ID（複合希望は要素ごとのリスト）に変換する（#111）。

        複合希望は1日単位に丸めず、要素ごとに分解する:
        - 出◎ → [1, 8]（出勤かつ当直）、出× → [1, 2]（出勤・当直不可）
        - AM出PM指 → 9（AM出）。PMの指は get_half_day_hope 側で保持する
        - AM有PM指・AM指PM有 → [4, 14] のように両半分の休暇種別を残す
        - ×PM出・PM出× → [10, 2]（当直不可の×は前後どちらの表記でもよい）
        - AM出◎ のような半日希望＋当直希望は、半日のコードに 8 を足す
        """
        if pd.isna(value):
            return value
        value = normalize_hope_string(value)
        # 末尾の◎は当直希望。半日希望に付いた場合（AM出◎など）は、半日部分を
        # 変換してから当直(8)を要素として足す。出◎・◎単独は HOPE_MAPPING 側で処理
        oncall = False
        base = value
        if (
            isinstance(value, str)
            and value.endswith("◎")
            and parse_half_day(value[:-1]) is not None
        ):
            oncall = True
            base = value[:-1]
        half_day = parse_half_day(base)
        if half_day is None:
            return HOPE_MAPPING.get(value, value)
        states, leave = half_day
        if states["AM"] and states["PM"]:
            codes = [1]
        elif states["AM"]:
            codes = [9]
        elif states["PM"]:
            codes = [10]
        else:
            codes = [HOPE_MAPPING[kind] for kind in leave.values()]
        # 当直不可の×は末尾（PM出×）でも先頭（×PM出）でもよい
        if isinstance(base, str) and (base.startswith("×") or base.endswith("×")):
            codes.append(2)
        if oncall:
            codes.append(8)
        return codes[0] if len(codes) == 1 else codes

    def register_objective_term(self, term_name, term_expr):
        """目的関数の項を登録する。"""
        self.objective_terms.append((term_name, term_expr))

    def create_variables(self):
        """
        mode1用のシフト変数を作成する
        oncall_shift,primary_shift,concurrent_shiftの変数を新規作成
        """
        # シフト変数(専属業務)
        for staff in self.staff.index:
            for day in range(1, self.days + 1):
                var_name = f'shift_{staff}_{day}'
                self.shifts[(staff, day)] = self.model.NewBoolVar(var_name)
        
        
        for day in range(1, self.days + 1):
            for index, staff1 in enumerate(self.staff.index):
                for staff2 in self.staff.index[index + 1:]:
                    var_name = f'oncall_{staff1}_{staff2}_{day}'
                    self.night_shifts[(staff1, staff2, day)] = (
                        self.model.NewBoolVar(var_name)
                    )
                    
        for day in range(1, self.days + 1):
            wd = self._get_date(day).weekday()
            if wd == 1:  # 火曜日
                self.porifa_tuesday_vars[day] = self.model.NewBoolVar(f'hold_porifa_tuesday_{day}')
            elif wd == 4:  # 金曜日
                self.porifa_friday_vars[day] = self.model.NewBoolVar(f'hold_porifa_friday_{day}')
    
    
    def get_primary_work_var(self, staff, day):
        """スタッフの日別出勤状態を表す変数を取得する。"""
        return self.shifts.get((staff, day))

    def get_primary_work_status(self, solver, staff, day):
        """専属シフトの解から、その日の出勤状態を返す。"""
        work_var = self.get_primary_work_var(staff, day)
        if work_var is None:
            return None
        return bool(solver.Value(work_var))

    def get_primary_period_status(self, solver, staff, day):
        if 16 in self.work_constraints.get_eligible_sections.get(staff, []):
            return None
        if not self.get_primary_work_status(solver, staff, day):
            return (False, False)
        half = self.get_half_day_hope(staff, day)
        if half is None:
            return (True, True)
        states = dict(half[0])
        optional = self.optional_half_work.get((staff, day))
        if optional is not None:
            states[optional[0]] = bool(solver.Value(optional[1]))
        return states["AM"], states["PM"]
    
    
    
    def get_oncall_pair(self, staff1, staff2, day):
        """
        staff1とstaff2の当直ペア変数を取得（順序を正規化）
        
        Args:
            staff1: スタッフ1のインデックス
            staff2: スタッフ2のインデックス
            day: 日付
            
        Returns:
            当直ペア変数（存在する場合）、存在しない場合はNone
        """
        if staff1 == staff2:
            return None
        # staff1とstaff2が同じ場合はNoneを返す
        return self.night_shifts.get(
            (staff1, staff2, day),
            self.night_shifts.get((staff2, staff1, day)),
        )
        
        
    def get_had_oncall_yesterday_var(self, staff, day):
        """前日が当直だったかを示す変数を取得"""
        
        return self.work_constraints._get_had_oncall_yesterday_var(staff, day)
    
    def _init_constraints(self):
        """制約オブジェクトの初期化"""
        self.work_constraints = WorkConstraints(self.model, self)
        self.oncall_constraints = OncallConstraints(self.model,self)
        for staff in self.staff.index:
            if 16 in self.work_constraints.get_eligible_sections.get(staff, []):
                continue
            for day in range(1, self.days + 1):
                half = self.get_half_day_hope(staff, day)
                if half is None or half[1] or sum(half[0].values()) != 1:
                    continue
                period = "PM" if half[0]["AM"] else "AM"
                variable = self.model.NewBoolVar(f"optional_{period}_{staff}_{day}")
                self.model.Add(variable <= self.shifts[staff, day])
                self.optional_half_work[staff, day] = (period, variable)
        
    def apply_all_constraints(self):
        """全ての制約を適用"""
        self.apply_december_carryover()
        for hold in (*self.porifa_tuesday_vars.values(), *self.porifa_friday_vars.values()):
            self.model.Add(hold == 0)
        self.oncall_constraints.apply()
        self.work_constraints.apply()
        self.work_constraints.log_oncall_work_candidate_overlap()
        self.model.Minimize(sum(term for _, term in self.objective_terms))

    def apply_december_carryover(self):
        """12月に確定した1月1〜3日の勤務・当直ペアを固定する。"""
        if self.previous_december_carryover is None:
            return
        if self.month != 1:
            raise ValueError("12月からの確定シフトは1月の作成時のみ適用できます")

        attendance = self.previous_december_carryover.get("attendance", {})
        oncall_pairs = self.previous_december_carryover.get("oncall_pairs", {})
        # 希望表の色方式（#326）の carryover は、黒字で書かれた分だけを
        # 固定する部分的なものなので、全員分の勤務状態が揃っているかの
        # 確認は行わない（書かれていない分は通常どおり計算で決める）
        if not self.previous_december_carryover.get("partial"):
            for day in {day for _, day in attendance}:
                expected_staff = set(self.staff.index)
                actual_staff = {
                    staff for staff, assigned_day in attendance if assigned_day == day
                }
                if actual_staff != expected_staff:
                    raise ValueError(
                        f"12月からの確定シフトに1月{day}日の勤務状態が揃っていません"
                    )
        if not set(oncall_pairs).issubset({1, 2, 3}):
            raise ValueError("12月からの確定シフトに対象外の日付の当直ペアがあります")

        for (staff, day), worked in attendance.items():
            if day not in (1, 2, 3):
                raise ValueError(f"確定シフトの日付が対象外です: {day}日")
            if staff not in self.staff.index or (staff, day) not in self.shifts:
                raise ValueError(f"確定シフトのスタッフまたは日付が現在のモデルにありません: {staff}, {day}")
            self.model.Add(self.shifts[(staff, day)] == int(worked))

        for (staff, day), periods in self.previous_december_carryover.get(
            "period_attendance", {}
        ).items():
            if (staff, day) not in attendance or len(periods) != 2:
                raise ValueError(f"確定シフトの勤務時間帯が不正です: {staff}, {day}日")
            half = self.get_half_day_hope(staff, day)
            optional = self.optional_half_work.get((staff, day))
            for index, period in enumerate(("AM", "PM")):
                if optional is not None and optional[0] == period:
                    self.model.Add(optional[1] == int(periods[index]))
                elif not attendance[staff, day]:
                    if periods[index]:
                        raise ValueError(f"確定シフトの勤務時間帯が勤務状態と矛盾します: {staff}, {day}日")
                elif half is not None and not half[0][period]:
                    if periods[index]:
                        raise ValueError(f"確定シフトの勤務時間帯が希望と矛盾します: {staff}, {day}日")
                elif not periods[index]:
                    raise ValueError(f"確定シフトの勤務時間帯が希望と矛盾します: {staff}, {day}日")

        for day, pair in oncall_pairs.items():
            if pair is None or len(pair) != 2 or pair[0] == pair[1]:
                raise ValueError(f"確定済み当直ペアが不正です: {day}日")
            if day not in (1, 2, 3):
                raise ValueError(f"確定済み当直ペアの日付が対象外です: {day}日")
            if not set(pair).issubset(self.staff.index):
                raise ValueError(f"確定済み当直ペアに現在のスタッフ一覧にない名前があります: {day}日")
            if self.get_oncall_pair(pair[0], pair[1], day) is None:
                raise ValueError(f"確定済み当直ペアの変数がありません: {day}日")
            for staff1 in self.staff.index:
                for staff2 in self.staff.index:
                    if staff1 >= staff2:
                        continue
                    pair_var = self.get_oncall_pair(staff1, staff2, day)
                    if pair_var is not None:
                        self.model.Add(pair_var == int({staff1, staff2} == set(pair)))

    
    def solve_with_fallback(self, max_time_seconds=60.0):
        """
        段階的ソルバー：解が見つからない場合、制約を段階的に緩和して再試行
        
        Args:
            max_time_seconds: 各試行のタイムアウト時間（秒）
        
        Returns:
            (status, solver, relaxed_constraints): 
                - status: 解のステータス
                - solver: CP-SATソルバー
                - relaxed_constraints: 緩和した制約のリスト
        """
        print("\n" + "="*60)
        print("段階的ソルバーを開始します")
        print("="*60)
        
        # 試行1: 厳密モード（全制約をハードとして実行）
        print("\n【試行1】厳密モード - 全制約をハード制約として実行")
        solver = cp_model.CpSolver()
        solver.parameters.log_search_progress = True
        solver.parameters.max_time_in_seconds = max_time_seconds
        
        status = solver.Solve(self.model)
        
        if status == cp_model.OPTIMAL or status == cp_model.FEASIBLE:
            print("✓ 成功：厳密モードで解が見つかりました")
            return status, solver, []
        
        status_name = solver.StatusName(status)
        if status == cp_model.INFEASIBLE:
            print("✗ 失敗：厳密モードでは制約を満たす解が存在しません (INFEASIBLE)")
            self.model.write_constraint_diagnostics(
                self.year,
                self.month,
                solver=solver,
            )
            failure_reason = "infeasible"
        elif status == cp_model.UNKNOWN:
            print(
                "? 未確定：制限時間内に解の有無を判定できませんでした "
                f"(UNKNOWN, status={status_name})"
            )
            failure_reason = "unknown"
        else:
            print(
                "✗ 失敗：厳密モードでは解が見つかりませんでした "
                f"(status={status_name})"
            )
            failure_reason = status_name.lower()
        
        # 試行2: 月回数制限をソフト制約化（上限を超えることを許容）
        # 注意：この実装では既存の制約構造を変更せず、警告メッセージのみを出力
        print(f"\n【試行2】回数緩和モード - 月回数上限の緩和を検討 ({failure_reason})")
        print("  ℹ️  現在の実装では、制約の動的な緩和は未対応です")
        print("  ℹ️  解が見つからない場合は、以下を確認してください：")
        print("     1. 希望リストの入力ミス（同日に異性の希望、役職者2人など）")
        print("     2. 月回数上限を超える希望数")
        print("     3. 特定日に当直可能なスタッフが不足")
        
        # 今後の実装案：
        # - oncall_constraints.pyに「ソフト制約モード」フラグを追加
        # - 月回数制限を違反した場合のペナルティ変数を作成
        # - 目的関数に高ペナルティで追加
        
        print("\n" + "="*60)
        print("段階的ソルバー終了 - 解が見つかりませんでした")
        print("="*60)
        
        return status, solver, ["strict_mode_failed", failure_reason]
