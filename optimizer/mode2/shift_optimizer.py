#mode2専用
from optimizer.method.baseshiftoptimizer import BaseShiftOptimizer
from optimizer.method.calendar_dates import extend_period_holidays
from ortools.sat.python import cp_model
import pandas as pd
import datetime
from optimizer.mode2.constraint_dignostics import TrackedCpModel
from optimizer.mode2.primary_shift.weekly_placement_optimizer import WeeklyPlacementOptimizer
from optimizer.mode2.concurrent_shift import MeetingConstraints
from optimizer.mode2.concurrent_shift.concurrent_constraints import ConcurrentConstraints
from optimizer.method.staff_name_matching import normalize_name_index
from optimizer.method.staff_name_matching import validate_name_alignment
from optimizer.method.hope_dates import build_hope_day_column_map
from optimizer.method.half_day import parse_half_day
from config.hope_mapping import HOPE_MAPPING, normalize_hope_string
from config.sections import PRIMARY_SECTIONS
from config.concurrent_sections import CONCURRENT_SECTIONS

class ShiftOptimizer(BaseShiftOptimizer):
    
    def __init__(
        self,year,month,holidays,staff_list_df,hope_list,
        mode1_attendance_list, master_requests=None, jisshu_requests=None,
    ):
        """
        mode2シフト最適化
        
        
        """
        self.model = TrackedCpModel()
        self.year = year 
        self.month = month
        self.days = BaseShiftOptimizer._get_schedule_days(self)
        self.holidays = extend_period_holidays(year, month, self.days, holidays)
        self.staff = staff_list_df.copy()
        self.hope_input = hope_list.copy()
        self.hope_day_column_map = build_hope_day_column_map(
            self.hope_input.columns, year, month, self.days
        )
        self.hope_list = hope_list.copy()
        self.mode1_attendance_list = mode1_attendance_list
        
        for column in ('当直','休職','主任以上','ポリファーマシーチーム'):
            if column in self.staff.columns:
                self.staff[column] =ShiftOptimizer._normalize_boolean_column(self.staff[column])
        #Floorカラムを数値IDに変換
        if 'Floor' in self.staff.columns:
            self.staff['Floor'] = ShiftOptimizer._normalize_floor_column(self.staff['Floor'])
        #Floor2カラムを数値IDに変換
        if 'Floor2' in self.staff.columns:
            self.staff['Floor2'] = ShiftOptimizer._normalize_floor_column(self.staff['Floor2'])
        #Floor3カラムを数値IDに変換
        if 'Floor3' in self.staff.columns:
            self.staff['Floor3'] = ShiftOptimizer._normalize_floor_column(self.staff['Floor3'])
        
        
        #希望リストを数値IDに変換
        for column in self.hope_list.columns:
            self.hope_list[column] = self.hope_list[column].apply(
                self._normalize_mode2_hope
            )
        self.primary_sections = PRIMARY_SECTIONS.keys()
        self.concurrent_sections = CONCURRENT_SECTIONS.keys()
        self.shifts = {}
        self.night_shifts = {}
        self.concurrent_shifts = {}
        self.master_requests = set(master_requests or ())
        self.master_shifts = {}
        self.jisshu_requests = set(jisshu_requests or ())
        self.jisshu_shifts = {}
        self.objective_terms = []
        for staff in self.staff.index:
            for day in range(1, self.days + 1):
                self.get_period_attendance_status(staff, day, "AM")
        #ポリファ開催日は出勤しているスタッフが揃っている日から選択する
        self.porifa_friday,self.porifa_tuesday = self._select_porifa_days()

    @staticmethod
    def _normalize_mode2_hope(value):
        if pd.isna(value):
            return value
        value = normalize_hope_string(value)
        half = parse_half_day(value)
        if half is None:
            return HOPE_MAPPING.get(value, value)
        states, _ = half
        if states["AM"] and states["PM"]:
            return 1
        if states["AM"]:
            return 9
        if states["PM"]:
            return 10
        return 0
    
    def create_variables(self):
        """
        mode2用のシフト変数を作成する
        staffname_day_sectionの組み合わせでシフト変数を作成する
        """
        #シフト変数(専属業務)
        for staff in self.staff.index:
            for day in range(1,self.days+1):
                for section in self.primary_sections:
                    if section in {0,17}:
                        continue
                    var_name = f'section_shift_{staff}_{day}_{section}'
                    self.shifts[(staff,day,section)] = self.model.NewBoolVar(var_name)
                    
        #兼務業務の変数を追加
        for staff in self.staff.index:
            for day in range(1,self.days+1):
                for section in self.concurrent_sections:
                    var_name = f'concurrent_{staff}_{day}_{section}'
                    self.concurrent_shifts[(staff,day,section)] = self.model.NewBoolVar(var_name)
                for period in ("AM", "PM"):
                    self.master_shifts[(staff, day, period)] = self.model.NewBoolVar(
                        f"master_{staff}_{day}_{period}"
                    )
                    self.jisshu_shifts[(staff, day, period)] = self.model.NewBoolVar(
                        f"jisshu_{staff}_{day}_{period}"
                    )
                    
                    
    def _attendance_value(self, staff, day):
        if staff not in self.mode1_attendance_list.index:
            raise KeyError(f"スタッフ {staff} の出勤情報が存在しません")
        
        day_column = next(
            
            (
                column
                for column in self.mode1_attendance_list.columns
                if str(column).strip() == str(day)
            ),
            None,
        )
        if day_column is None:
            raise KeyError(f"スタッフ {staff} の出勤情報に日 {day} の列が存在しません")
        return self.mode1_attendance_list.loc[staff, day_column]

    def get_period_attendance_status(self, staff, day, period):
        if period not in {"AM", "PM"}:
            raise ValueError(f"不正な時間帯: {period}")
        attendance = self._attendance_value(staff, day)
        raw_mark = self._normalize_attendance_mark(attendance)
        oncall = raw_mark.endswith("◎")
        mark = raw_mark[:-1] if oncall else raw_mark
        half_attendance = parse_half_day(mark)
        hope_column = self.hope_day_column_map.get(day)
        hope = (
            self.hope_input.loc[staff, hope_column]
            if hope_column is not None and staff in self.hope_input.index
            else None
        )
        half_hope = parse_half_day(hope)
        states = (
            half_attendance[0] if half_attendance is not None
            # 「出」はmode1が出勤希望を転記した印（#170）。複合形は旧表対策
            # 学・研（学会・研修）はmode2では休み扱いとする（mode1は出勤扱い）。
            # 出勤扱いにすると専属業務の割り当て制約等に広く影響するため、
            # 安定性優先で従来の扱いに戻した（2026-11-20 決定）
            else {"AM": True, "PM": True} if mark in {"", "1", "出", "出勤", "出×", "×出", "出当×"}
            else {"AM": False, "PM": False}
        )
        if oncall and not mark and half_hope is not None:
            states = half_hope[0]
        conflict = oncall and not states["PM"]
        if half_hope is not None:
            hope_states, hope_leave = half_hope
            flexible = not hope_leave and sum(hope_states.values()) == 1
            if flexible:
                conflict = conflict or any(
                    hope_states[p] and not states[p] for p in ("AM", "PM")
                )
            else:
                conflict = conflict or states != hope_states
                if half_attendance is not None:
                    leave = half_attendance[1]
                    conflict = conflict or any(
                        p in leave and leave[p] != kind
                        for p, kind in hope_leave.items()
                    )
            # 当直不可の×は先頭（×PM出）でも末尾（PM出×）でもよい（#111）
            hope_text = str(hope).strip()
            conflict = conflict or (
                oncall and (hope_text.startswith("×") or hope_text.endswith("×"))
            )
        elif half_attendance is not None and self._normalize_attendance_mark(hope) in {
            "休み", "指", "有", "夏", "特", "慶", "育", "産", "学会", "学", "研修", "研",
            "出", "出勤", "出当×", "出×", "出◎", "1",
        }:
            conflict = True
        if conflict:
            raise ValueError(
                f"出勤表と希望表の半日勤務が矛盾しています: "
                f"{staff}、{day}日（出勤表: {raw_mark}、希望表: {hope}）"
            )
        return states[period]

    def get_attendance_status(self, staff, day):
        """指定日に少なくとも半日出勤する場合にTrueを返す。"""
        return any(
            self.get_period_attendance_status(staff, day, period)
            for period in ("AM", "PM")
        )
    
    def get_concurrent_assignment_var(self,staff,day,section):
        """指定スタッフ・日付・兼務業務IDの割当変数を返す"""
        return self.concurrent_shifts[(staff,day,section)]
    
    def get_concurrent_work_var(self, staff, day):
        """スタッフの兼務業務シフト変数を取得する。"""
        return self.concurrent_shifts.get((staff, day))
    
    
    def get_concurrent_work_status(self,solver,staff,day):
        """兼務業務のシフトの解から、その日の出勤状態を返す"""
        concurrent_var = self.get_concurrent_work_var(staff, day)
        if concurrent_var is None:
            return None
        return bool(solver.Value(concurrent_var))
    
    
    def _init_constraints(self):
        """制約オブジェクトの初期化"""
        self.work_constraitns = WeeklyPlacementOptimizer(self.model,self)
        self.meeting_constraints = MeetingConstraints(self.model,self)
        self.concurrent_constraints = ConcurrentConstraints(self.model,self)
        
    def apply_all_constraints(self):
        """全ての制約を適用する"""
        self.work_constraitns.apply()
        
        for staff in self.staff.index:
            for day in range(1,self.days +1):
                if not self.get_attendance_status(staff,day):
                    for section in self.concurrent_sections:
                        self.model.Add(
                            self.concurrent_shifts[(staff, day, section)]==0
                        )
        self.add_period_availability_constraints()
        self.meeting_constraints.apply()
        self.concurrent_constraints.apply()
        self.add_master_assignments()
        self.add_jisshu_assignments()
        self.add_concurrent_time_conflicts()
        self.finalize_objective()

    def add_period_availability_constraints(self):
        for day in range(1, self.days + 1):
            date = self._get_date(day)
            morning = [2, 13]
            afternoon = [1, 3, 4, 6, 8, 9, 12, 14, 15, 17]
            if date.weekday() == 0:
                afternoon.append(5)
            if date.weekday() == 3:
                morning.append(5)
            if date.weekday() == 4:
                afternoon.append(10)
                if 8 <= date.day <= 14:
                    morning.append(7)
                else:
                    afternoon.append(7)
            for staff in self.staff.index:
                if date.weekday() == 5 and not all(
                    self.get_period_attendance_status(staff, day, period)
                    for period in ("AM", "PM")
                ):
                    self.model.Add(self.concurrent_shifts[(staff, day, 11)] == 0)
                for period, sections in (("AM", morning), ("PM", afternoon)):
                    if not self.get_period_attendance_status(staff, day, period):
                        for section in sections:
                            self.model.Add(self.concurrent_shifts[(staff, day, section)] == 0)
                        self.model.Add(self.master_shifts[(staff, day, period)] == 0)
                        self.model.Add(self.jisshu_shifts[(staff, day, period)] == 0)

    def add_master_assignments(self):
        for staff in self.staff.index:
            for day in range(1, self.days + 1):
                periods = []
                for period in ("AM", "PM"):
                    var = self.master_shifts[(staff, day, period)]
                    self.model.Add(var == int((staff, day, period) in self.master_requests))
                    periods.append(var)
                self.model.AddMaxEquality(self.concurrent_shifts[(staff, day, 16)], periods)

    def add_jisshu_assignments(self):
        """実習の希望どおりに配置する（#255）。

        実習は希望表に載ってこないため、mode2 の実行時にその場で
        収集した希望（jisshu_requests: (スタッフ, 日, AM/PM) の集合）
        どおりに配置する。希望がある時間帯は必ず配置し、希望が
        無い時間帯は配置しない（マスター管理の add_master_assignments
        と同じ方式）。終日希望は AM・PM の両方として収集されている。
        """
        for staff in self.staff.index:
            for day in range(1, self.days + 1):
                for period in ("AM", "PM"):
                    var = self.jisshu_shifts[(staff, day, period)]
                    self.model.Add(var == int((staff, day, period) in self.jisshu_requests))

    def add_concurrent_time_conflicts(self):
        """時間帯が確定している兼務同士の重複を禁止する。"""
        for day in range(1, self.days + 1):
            date = self._get_date(day)
            weekday = date.weekday()
            morning = [2, 13]
            afternoon = [1, 3, 4, 8, 9, 12, 14, 15]
            if weekday == 3:
                morning.append(5)
            if weekday == 0:
                afternoon.append(5)
            if weekday == 4:
                afternoon.append(10)
                if 15 <= date.day <= 21:
                    afternoon.append(7)
            for staff in self.staff.index:
                for sections in (morning, afternoon):
                    self.model.Add(
                        sum(self.concurrent_shifts[(staff, day, section)] for section in sections)
                        <= 1
                    )
                master_am = self.master_shifts[(staff, day, "AM")]
                master_pm = self.master_shifts[(staff, day, "PM")]
                self.model.Add(master_am + sum(
                    self.concurrent_shifts[(staff, day, section)]
                    for section in morning
                ) <= 1)
                self.model.Add(master_pm + sum(
                    self.concurrent_shifts[(staff, day, section)]
                    for section in afternoon
                ) <= 1)
                if weekday == 5:
                    self.model.Add(master_am + self.concurrent_shifts[(staff, day, 11)] <= 1)
                    self.model.Add(master_am + self.shifts[(staff, day, 3)] <= 1)
                # 実習もマスター管理と同じく、同時間帯の兼務業務とは
                # 重ならない（#255）
                jisshu_am = self.jisshu_shifts[(staff, day, "AM")]
                jisshu_pm = self.jisshu_shifts[(staff, day, "PM")]
                self.model.Add(jisshu_am + master_am + sum(
                    self.concurrent_shifts[(staff, day, section)]
                    for section in morning
                ) <= 1)
                self.model.Add(jisshu_pm + master_pm + sum(
                    self.concurrent_shifts[(staff, day, section)]
                    for section in afternoon
                ) <= 1)
                if weekday == 5:
                    self.model.Add(jisshu_am + self.concurrent_shifts[(staff, day, 11)] <= 1)
                    self.model.Add(jisshu_am + self.shifts[(staff, day, 3)] <= 1)
        
    def solve_with_fallback(self,max_time_seconds=60.0):
        """
        段階的ソルバー：解が見つからない場合、制約を段階的に緩和して再試行する

        Args:
            max_time_seconds (float, optional): _description_. Defaults to 60.0.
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
            print("✓ 成功：厳密モードで制約を満たす解が見つかりました")
            for kind, entries in (
                ("不足", self.staffing_shortages),
                ("余剰", self.staffing_excesses),
            ):
                for day, label, variable, target in entries:
                    value = solver.Value(variable)
                    if value:
                        print(f"⚠️ Day {day}: {label} {kind}{value}名（目標{target}名）")
            for day in range(1, self.days + 1):
                for staff in self.concurrent_constraints._mode2_ict_available_staff(day):
                    if not solver.Value(self.concurrent_shifts[(staff, day, 3)]):
                        print(f"⚠️ [ICT回診] Day {day}: {staff} は未配置です。")
            # 会議の対象メンバーを配置できなかった場合の警告（#334）
            self.meeting_constraints.report_meeting_warnings(solver)
            return status,solver,[]
        
        status_name = solver.StatusName(status)
        if status == cp_model.INFEASIBLE:
            print("✗ 失敗：厳密モードでは制約を満たす解が存在しません (INFEASIBLE)")
            self.model.write_constraint_diagnostics(
                self.year,
                self.month,
                solver=solver,
                minimize_core=False,
            )
            failure_reason = "infeasible"
        elif status == cp_model.UNKNOWN:
            print(
                "? 未確定:制限時間内に解の有無を判定できませんでした"
                f" (UNKNOWN,status={status_name})"
            )
            failure_reason = "unknown"
        else:
            print(
                "✗ 失敗：厳密モードでは解が見つかりませんでした"
                f"(status={status_name})"
            )
            failure_reason = status_name.lower()
            
        # 試行2以降の段階的緩和をここに実装することができます
        #mode1のShiftOptimizer solve_with_faillbackを参照
        return status, solver, [failure_reason]
        
        

    def _select_porifa_days(self):
        """ポリファーマシーチームの開催日を選択する
        - 金曜日と火曜日の開催日を選択する
        - 月内の金曜日と火曜日の日付を返す
        - 金曜日を開催した翌週に火曜日を開催
        - 月内に火曜日が金曜日の翌週にない場合は、最も近い火曜日を選択する
        - 祝日は候補外
        - 月1回開催
        - ポリファーマシー所属メンバー全員が出勤の日に開催
        """
        
        team_column = "ポリファーマシーチーム"
        if team_column not in self.staff.columns:
            raise KeyError(f"{team_column} がスタッフ情報に存在しません")
        # ポリファーマシーチームのメンバーを取得
        members = self.staff.index[self.staff[team_column].fillna(False)]
        if len(members) == 0:
            raise ValueError(f"ポリファーマシー所属メンバーが登録されていません")
        #祝日
        holiday_dates = set()
        for holiday in self.holidays or []:
            holiday_date = holiday[0] if isinstance(holiday,tuple) else holiday
            if isinstance(holiday_date,datetime.datetime):
                holiday_date = holiday_date.date()
                
            if isinstance(holiday_date,datetime.date):
                holiday_dates.add(holiday_date)
                
        # 曜日ごとの「全員出勤できる日」の有無（候補がない場合のエラー表示用）
        def all_members_can_attend(day):
            for staff in members:
                if not self.get_period_attendance_status(staff, day, "PM"):
                    return False
            return True

        candidates = []
        any_friday_all_attend = False
        any_tuesday_all_attend = False
        last_day = min(self.days, self._get_days_in_month())
        for friday in range(1,last_day +1):
            friday_date = self._get_date(friday)
            tuesday = friday +4
            # 金曜日と火曜日の日付を作成
            if friday_date.weekday() !=4 or tuesday > last_day:
                #当日が金曜日でない、または火曜日が月内に存在しない場合はスキップ
                continue
            
            tuesday_date = self._get_date(tuesday)
            if friday_date in holiday_dates or tuesday_date in holiday_dates:
                # 金曜日または火曜日が祝日の場合はスキップ
                continue

            friday_all_attend = all_members_can_attend(friday)
            tuesday_all_attend = all_members_can_attend(tuesday)
            any_friday_all_attend = any_friday_all_attend or friday_all_attend
            any_tuesday_all_attend = any_tuesday_all_attend or tuesday_all_attend

            if friday_all_attend and tuesday_all_attend:
                week = (friday - 1) // 7 + 1
                candidates.append((0 if week <=2 else 1,friday))

        if not candidates:
            if not any_friday_all_attend and not any_tuesday_all_attend:
                detail = "金曜日・火曜日ともに全員が出勤できる日がありません"
            elif not any_friday_all_attend:
                detail = "金曜日には全員が出勤できる日がありません"
            elif not any_tuesday_all_attend:
                detail = "火曜日には全員が出勤できる日がありません"
            else:
                detail = "金曜日・火曜日それぞれには全員が出勤できる日がありますが、ペアになる組み合わせがありません"
            raise ValueError(f"ポリファーマシー所属メンバー全員が出勤できる候補日が存在しません（{detail}）")
        
        _, friday = min(candidates)
        return friday,friday + 4

    def register_objective_term(self,term_name,term_expr):
        """
        目的関数の項を登録する
        term_name: 項の名前
        term_expr: 項の式
        """
        self.objective_terms.append((term_name, term_expr))
        
    def finalize_objective(self):
        """
        登録済みの目的関数項を合算し、合計値を最小化する目的関数として設定する。
        目的関数項が登録されていない場合は、何も設定しない。
        """
        if self.objective_terms:
            self.model.Minimize(
                sum(term for _, term in self.objective_terms)
            )