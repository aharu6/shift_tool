from optimizer.method.base_constraint import BaseConstraint
from config.forced_off_hope_values import FORCED_OFF_HOPE_VALUES
from config.floor_mapping import FLOOR_MAPPING
from optimizer.method.staff_name_matching import normalize_staff_name
from optimizer.method.half_day import is_oncall_mark
import random
import calendar
import math
import re
import pandas as pd
import datetime
import numbers
import jpholiday
from optimizer.mode2.concurrent_shift import MeetingConstraints
from optimizer.mode2.concurrent_shift.concurrent_constraints import ConcurrentConstraints
from config.section_configs import make_section_configs
from config.objective_weights import (
    WEIGHT_ONCALL_NEXTDAY,
    WEIGHT_SUNDAY_HOLIDAY,
    WEIGHT_SUNDAY_HOLIDAY_EXCESS,
    WEIGHT_FIXED_MANAGER_MEETING,
    WEIGHT_FIXED_YAKUSHIN_MEETING,
    WEIGHT_FIXED_MEDICAL_SAFETY_WORKING_GROUP,
    WEIGHT_CHEMO_SATURDAY,
    WEIGHT_PRIMARY_FAIRNESS,
    WEIGHT_CONSECUTIVE_WORK_FAIRNESS,
    WEIGHT_CONSECUTIVE_OFF_FAIRNESS,
    CONSECUTIVE_WORK_FAIRNESS_TOLERANCE,
    CONSECUTIVE_OFF_FAIRNESS_TOLERANCE,
    WEIGHT_SECOND_FRIDAY_CONFERENCE,
    WEIGHT_MANAGER,
    WEIGHT_KACHO_ASSIGNMENT,
    WEIGHT_PREVIOUS_YEAR_DECEMBER_30_AVOIDANCE,
    WEIGHT_PREVIOUS_DECEMBER_31_AVOIDANCE,
    WEIGHT_PREVIOUS_JANUARY_1_AVOIDANCE,
    WEIGHT_PREVIOUS_JANUARY_2_AVOIDANCE,
    WEIGHT_PREVIOUS_JANUARY_3_AVOIDANCE,
    WEIGHT_YEAR_END_BALANCE,
    WEIGHT_PORIFA_PAIR_GUARANTEE,
)
from config.sections import PRIMARY_SECTIONS


class WorkConstraints(BaseConstraint):
    def __init__(self, model, optimizer):
        super().__init__(model, optimizer)
        self.meeting_constraints = MeetingConstraints(model, optimizer)
        self.concurrent_constraints = ConcurrentConstraints(model, optimizer)
        self._work_day_vars = {}#出勤変数の辞書
        self._oncall_day_vars = {}#当直変数の辞書（日単位）
        self._day_off_vars = {}#休み変数の辞書
        self._fixed_off_days = set()#固定の休み日　希望による休み＋出勤不可にて休みになった日
        self._offrequest_excluded_days = set()#offrequestから除外された日
        self.offrequest_day = optimizer.offrequest_day# 月間の指定休日数
        self._staff_max_consecutive_work_vars = {}
        self._staff_max_consecutive_off_vars = {}
        self.prev_year_end_shift = getattr(optimizer, 'prev_year_end_shift', None)
        self.period_candidates = {}

    @staticmethod
    def _maximum_candidate_assignment(section_candidates, requirements):
        """候補スタッフを1日1セクションとして割り当てられる最大人数を求める。"""
        staff_to_sections = {}
        for section_name, candidates in section_candidates.items():
            if requirements.get(section_name, 0) <= 0:
                continue
            for staff in candidates:
                staff_to_sections.setdefault(staff, []).append(section_name)

        section_slots = {
            section_name: [None] * requirements.get(section_name, 0)
            for section_name in section_candidates
            if requirements.get(section_name, 0) > 0
        }

        def assign(staff, visited):
            for section_name in staff_to_sections.get(staff, []):
                if section_name in visited:
                    continue
                visited.add(section_name)
                for slot_index, current_staff in enumerate(section_slots[section_name]):
                    if current_staff is None or assign(current_staff, visited):
                        section_slots[section_name][slot_index] = staff
                        return True
            return False

        for staff in staff_to_sections:
            assign(staff, set())
        return sum(
            current_staff is not None
            for slots in section_slots.values()
            for current_staff in slots
        )

    def _log_candidate_conflicts(self, day, section_candidates, requirements):
        active_candidates = {
            section_name: candidates
            for section_name, candidates in section_candidates.items()
            if requirements.get(section_name, 0) > 0
        }
        staff_sections = {}
        for section_name, candidates in active_candidates.items():
            for staff in candidates:
                staff_sections.setdefault(staff, []).append(section_name)

        shared_staff = {
            staff: sections
            for staff, sections in staff_sections.items()
            if len(sections) > 1
        }
        total_required = sum(requirements.get(name, 0) for name in active_candidates)
        maximum_assignment = self._maximum_candidate_assignment(
            active_candidates,
            requirements,
        )
        if shared_staff or maximum_assignment < total_required:
            print(
                f"⚠️ [全体候補診断] Day {day}: "
                f"必要枠={total_required}, 最大割当可能数={maximum_assignment}, "
                f"重複候補者数={len(shared_staff)}"
            )
            if shared_staff:
                print(f"   競合スタッフ: {shared_staff}")
            if maximum_assignment < total_required:
                print(
                    f"   セクション間競合により最大{total_required - maximum_assignment}枠が不足する可能性があります。"
                )

    def _is_prev_day_holiday(self, day):
        if day > 1:
            return self._is_holiday(day - 1)

        prev_date = self._get_date(day) - datetime.timedelta(days=1)
        return bool(jpholiday.is_holiday(prev_date))

    def _get_tuesday_porifa_vars(self, day):
        hold_porifa_tuesday = self.optimizer.porifa_tuesday_vars.get(day)
        if hold_porifa_tuesday is None:
            hold_porifa_tuesday = self.model.NewBoolVar(
                f'hold_porifa_tuesday_{day}'
            )
            self.optimizer.porifa_tuesday_vars[day] = hold_porifa_tuesday

        porifa_tuesday_schedulable = self.model.NewBoolVar(
            f'porifa_tuesday_schedulable_{day}'
        )
        return hold_porifa_tuesday, porifa_tuesday_schedulable

    
        
    """勤務に関する基本制約"""
    def apply(self):
        self.eligible_sections = self.get_eligible_sections#割り当て可能な業務名の制約を取得
        self.apply_attendance_constraints()#セクション毎の必要人数
        self.add_chemo_weekday_attendance_floor()#平日の化療出勤下限
        self.add_chemo_saturday_attendance_floor()#土曜の化療出勤下限（#58）
        self.add_porifa_pair_guarantee()#ポリファ候補ペアの確保（#177）
        self.apply_weighted_dayworkpenalties()#配置ペナルティを適用

        self.add_consecutive_day_off_constraints()#連続休暇の制限
        self._is_outpatient_staff()#外来スタッフの出勤制約　本ツール上では全て出勤とする
        self.apply_offrequest_constraints()#指定休の制約を適用
        self.apply_optional_half_day_constraints()

    def log_oncall_work_candidate_overlap(self):
        """当直ペア候補のうち、両者が出勤可能なペア数を日ごとに記録する。"""
        oncall_constraints = getattr(self.optimizer, 'oncall_constraints', None)
        if oncall_constraints is None:
            raise RuntimeError("当直制約が初期化されていないため候補診断を実行できません。")

        _, _, oncall_pairs_by_day = (
            oncall_constraints._get_hard_compatible_oncall_pairs()
        )
        diagnostics = {}
        no_common_candidate_days = []
        print("\n===== 当直候補と出勤可能候補の共通性診断 =====")
        for day in range(1, self.days + 1):
            oncall_pairs = oncall_pairs_by_day.get(day, [])
            work_compatible_pairs = [
                pair
                for pair in oncall_pairs
                if all((staff, day) not in self._fixed_off_days for staff in pair)
            ]
            diagnostics[day] = {
                'oncall_candidate_pairs': len(oncall_pairs),
                'work_compatible_pairs': len(work_compatible_pairs),
                'blocked_by_work_constraints': (
                    len(oncall_pairs) - len(work_compatible_pairs)
                ),
            }
            print(
                f"[当直・出勤共通候補] day={day}, "
                f"当直候補数={len(oncall_pairs)}, "
                f"両者出勤可能={len(work_compatible_pairs)}, "
                f"出勤制約で除外={len(oncall_pairs) - len(work_compatible_pairs)}"
            )
            if oncall_pairs and not work_compatible_pairs:
                no_common_candidate_days.append(day)
                print(
                    f"🚨 [当直・出勤共通候補なし] day={day}: "
                    "当直候補ペアの両者が出勤可能な組み合わせがありません。"
                )

        if no_common_candidate_days:
            print(
                f"[当直・出勤共通候補なしの日] {no_common_candidate_days}"
            )
        else:
            print("[当直・出勤共通候補なしの日] なし")
        return diagnostics

        
    def _get_dayoff_var(self,staff,day):
        """
        勤務フラグに対応する休み変数を取得する。
        """
        cache_key = (staff, day)
        if cache_key in self._day_off_vars:
            return self._day_off_vars[cache_key]

        work_var = self.optimizer.get_primary_work_var(staff, day)
        day_off_var = self.model.NewBoolVar(f'day_off_{staff}_{day}')

        if work_var is None:
            self.model.Add(day_off_var == 1)
        else:
            self.model.Add(day_off_var == 1).OnlyEnforceIf(work_var.Not())
            self.model.Add(day_off_var == 0).OnlyEnforceIf(work_var)

        self._day_off_vars[cache_key] = day_off_var

        return day_off_var

    def _get_work_day_var(self, staff, day):
        cache_key = (staff, day)
        if cache_key in self._work_day_vars:#
            return self._work_day_vars[cache_key]

        work_var = self.optimizer.get_primary_work_var(staff, day)#primary_shiftの変数を取得
        if work_var is not None:
            self._work_day_vars[cache_key] = work_var
            return work_var

        non_off_shift_vars = [
            self.optimizer.get_primary_work_var(staff, day)
        ]

        work_day = self.model.NewBoolVar(f'work_day_{staff}_{day}')
        if non_off_shift_vars:
            self.model.AddMaxEquality(work_day, non_off_shift_vars)
        else:
            self.model.Add(work_day == 0)

        self._work_day_vars[cache_key] = work_day
        return work_day

    def _get_oncall_day_var(self, staff, day):
        """その日に当直があるかどうかを表す変数を取得する（当直ペア変数のOR）。

        当直ペアが存在しない場合はNoneを返す。
        """
        cache = getattr(self, '_oncall_day_vars', None)
        if cache is None:
            cache = self._oncall_day_vars = {}
        cache_key = (staff, day)
        if cache_key in cache:
            return cache[cache_key]

        get_oncall_pair = getattr(self.optimizer, 'get_oncall_pair', None)
        if get_oncall_pair is None:
            cache[cache_key] = None
            return None

        pair_vars = [
            pair
            for other in self.staff.index if other != staff
            for pair in [get_oncall_pair(staff, other, day)]
            if pair is not None
        ]
        if not pair_vars:
            cache[cache_key] = None
            return None

        oncall_day = self.model.NewBoolVar(f'oncall_day_{staff}_{day}')
        self.model.AddMaxEquality(oncall_day, pair_vars)
        cache[cache_key] = oncall_day
        return oncall_day

    def _get_had_oncall_yesterday_var(self, staff, day):
        """
        前日に当直があったかどうかを表す変数を取得する
        - 当直はoncall_shiftより参照する
        - 前日に当直があった場合は1、なかった場合は0を返す
        - day=1の場合は、前月末の当直担当者リストを参照する
        """
        
        cache_key = (staff, day)
        #oncall_shiftの結果を取得する
        if cache_key in self._had_oncall_yesterday_vars:
            return self._had_oncall_yesterday_vars[cache_key]

        prev_day_label = (day - 1) if day > 1 else 'prev_month_end'
        had_oncall_yesterday = self.model.NewBoolVar(
            f'had_oncall_{staff}_{prev_day_label}'
        )

        if day > 1:
            prev_day_oncall = []
            for other_staff in self.staff.index:
                if other_staff == staff:
                    continue
                # 当直ペアのキー順序は ShiftOptimizer 側で正規化して取得する
                pair_var = self.optimizer.get_oncall_pair(staff, other_staff, day - 1)
                if pair_var is not None:
                    prev_day_oncall.append(pair_var)
            if prev_day_oncall:
                self.model.AddMaxEquality(had_oncall_yesterday, prev_day_oncall)
            else:
                self.model.Add(had_oncall_yesterday == 0)
        else:
            # 前月末の当直担当者リストが与えられている場合
            # 対象スタッフ　通常通り１週間内の当直避けたり、前日の当直情報反映する
            if staff in self.prev_month_oncall_staff_ids:
                print(f"   前月末に当直があったスタッフ: {staff}")
                self.model.Add(had_oncall_yesterday == 1)
            else:
                self.model.Add(had_oncall_yesterday == 0)

        self._had_oncall_yesterday_vars[cache_key] = had_oncall_yesterday
        return had_oncall_yesterday

    def _current_month_days(self):
        return range(1, min(self.days, calendar.monthrange(self.year, self.month)[1]) + 1)

    def _has_leave_request_in_month(self,staff,targets=frozenset({3,12})):
        """育休(3),産休(12)の希望が月内に1日でもあるかを確認する"""
        return any(
            self._hope_matches(self._get_hope_value(staff, day,default=7), targets)
            for day in self._current_month_days()
        )

    def _offrequest_count_days(self, staff, targets=frozenset({3, 12})):
        """
        指定休の集計対象日を返す（#155）。

        育休(3)・産休(12)の日は集計から除き、それ以外の当月の日をすべて対象にする。
        これにより、月途中で休業に入る場合も、月途中で休業から復帰する場合も、
        実際に勤務できる日だけに上限が適用される。
        休業が月全体に及ぶ場合は空リストになる（＝制約の対象外）。
        """
        return [
            day
            for day in self._current_month_days()
            if not self._hope_matches(
                self._get_hope_value(staff, day, default=7), targets
            )
        ]
        
    NON_COUNTED_HOPES = FORCED_OFF_HOPE_VALUES - {14} | {6, 11, 16}  # 学会、研修、当直明け希望（16）を追加

    def _half_day_hope(self, staff, day):
        getter = getattr(self.optimizer, "get_half_day_hope", None)
        return getter(staff, day) if getter is not None else None
    
    # 非出勤の数をカウントする、夏休み・有給・育休・産休・特別休暇・慶弔休暇は除外
    def _non_attendance(self, staff,day):
        """
        指定日の非出勤の数をカウントする。
        希望の休み：夏休み・有給・育休・産休・特別休暇・慶弔休暇は除外する。
        当直明けは非出勤として固定されるが、指定休には含めない、カウントしない
        - 学会、研修は非出勤としてカウントしない
        - 日曜祝日のスタッフ条件による出勤不可は、カウントする
        ただし、夏休み・有給・育休・産休・特別休暇・慶弔休暇が申請されている場合はカウントしない
        - 通常日に配置候補がなく勤務不可となった日はカウントする
        """
        hope_value = self._get_hope_value(staff, day, default=7)
        #希望の休み＋学会・研修などの出張希望は非出勤としてカウントしない
        if self._hope_matches(hope_value, self.NON_COUNTED_HOPES): 
            print(f"staff{staff}の{day}")
            return None 
        
        # 通常日に配置候補がなく勤務不可となった日はカウントしない
        if (staff, day) in self._offrequest_excluded_days:
            print(f"staff{staff}の{day}日は通常日に配置候補がなく勤務不可のためカウントしない")
            return None

        day_off_var = self._get_dayoff_var(staff, day)
        had_oncall_yesterday = self._get_had_oncall_yesterday_var(staff, day)
        
        #休みで、かつ前日に当直がない日だけを指定休として数える
        counted_off = self.model.NewBoolVar(f'counted_off_{staff}_{day}')
        self.model.AddBoolAnd(
            [day_off_var, had_oncall_yesterday.Not()]
        ).OnlyEnforceIf(counted_off)
        self.model.AddBoolOr(
            [day_off_var.Not(), had_oncall_yesterday]
        ).OnlyEnforceIf(counted_off.Not())
        return counted_off
        
    def _fixed_counted_off_days(self, staff, target_days=None):
        """
        指定休としてカウントされ、かつ休みが確定している日を返す。
        [日曜祝日FALSEの場合]
        - 確定で指定休としてカウントされる
        - 当日夏休み・有給などの休暇が申請されている場合はカウントしない
        - 当日出勤希望がある場合はカウントしない

        target_days を渡すと、その範囲の日だけを対象にする（育休・産休の日を
        除いた日だけを集計するため。#155）
        """
        days = []
        for day in (self._current_month_days() if target_days is None else target_days):
            if self._half_day_hope(staff, day) is not None:
                continue
            hope_value = self._get_hope_value(staff, day, default=7)
            if self._hope_matches(hope_value, self.NON_COUNTED_HOPES):# 希望の休み＋学会・研修などの非出勤希望はカウントしない
                continue
            
            if (staff, day) in self._offrequest_excluded_days:# 通常日に配置候補がなく勤務不可のためカウントしない
                continue
            if (staff, day) not in self._fixed_off_days:# 休みが確定していない日はカウントしない
                continue
            
            # 前月末の当直明けはカウントされない
            if day == 1 and staff in self.prev_month_oncall_staff_ids:
                continue
            days.append(day)
        return days

    def log_offrequest_conflicts(self):
        """
        確定休み日数が offrequest_day を超えるスタッフを診断出力する。
        hope_list参照、日曜祝日出勤FALSEでも、当日出勤希望があれば出勤とみなす。
        """
        print(f"\n===== 指定休診断 (offrequest_day={self.offrequest_day}) =====")
        conflicts = {}
        error_messages = []
        # スタッフ単位の判定理由（#120）: 配置不足レポート（#156）の
        # 「スタッフ判定理由」シート用に、対象外のスタッフも含めて
        # 全員分の判定内容を構造化して残す。
        self.offrequest_reason_rows = []
        for staff in self.staff.index:
            if self.staff.loc[staff, '休職']:
                self.offrequest_reason_rows.append({
                    "スタッフ名": staff, "項目": "指定休",
                    "内容": "休職のため指定休の対象外",
                })
                continue
            if 16 in self.get_eligible_sections.get(staff, []):
                self.offrequest_reason_rows.append({
                    "スタッフ名": staff, "項目": "指定休",
                    "内容": "外来のため指定休の対象外",
                })
                continue
            # 育休・産休の扱い（#155）: 育休・産休の日を除いた日だけを集計する。
            # 月全体が休業の場合は対象外
            has_leave = self._has_leave_request_in_month(staff)
            period_days = self._offrequest_count_days(staff)
            if has_leave and not period_days:
                self.offrequest_reason_rows.append({
                    "スタッフ名": staff, "項目": "指定休",
                    "内容": "月全体が育休・産休のため指定休の対象外",
                })
                continue

            fixed_days = self._fixed_counted_off_days(staff, period_days)
            half_units = sum(
                sum(kind == "指" for kind in half[1].values())
                for day in period_days
                for half in [self._half_day_hope(staff, day)]
                if half is not None
            )
            
            designated_days = [
                day for day in fixed_days
                if self._hope_matches(
                    self._get_hope_value(staff, day, default=7), {14}
                )
            ]
            fixed_total = len(fixed_days) + half_units / 2
            over = fixed_total - self.offrequest_day
            period_note = (
                f"（育休・産休の日を除いた{len(period_days)}日を集計し上限を適用。"
                f"当月指定休={len(designated_days) + half_units / 2:g}日）"
                if has_leave
                else ""
            )
            if has_leave:
                reason_text = (
                    f"育休・産休の日を除いた{len(period_days)}日を集計し"
                    f"上限{self.offrequest_day:g}日を適用。"
                    f"当月指定休={len(designated_days) + half_units / 2:g}日"
                    f"（確定休み{fixed_total:g}日）"
                )
            else:
                reason_text = (
                    f"上限{self.offrequest_day:g}日を適用。"
                    f"確定休み{fixed_total:g}日"
                    f"（希望の指{len(designated_days)}日）"
                )
            self.offrequest_reason_rows.append({
                "スタッフ名": staff, "項目": "指定休", "内容": reason_text,
            })
            print(
                f"[指定休診断] {staff}: 確定休み={fixed_total:g}日 "
                f"(希望の指={len(designated_days)}日) / 上限={self.offrequest_day}日"
                f"{period_note}"
            )
            if over > 0:
                conflicts[staff] = fixed_days
                error_messages.append(
                    f"🚨 [指定休超過] {staff}: 確定休みが上限を{over:g}日超過 "
                    f"→ INFEASIBLE要因。対象日={fixed_days}, 指の日={designated_days}\n"
                    f"対象スタッフの条件: {self.staff.loc[staff].to_dict()}\n"
                )
                
        if conflicts:
            raise ValueError(
                "指定休超過のスタッフが存在します:\n" 
                + "\n".join(error_messages)
                + "\n日曜出勤FALSEの場合は日曜・祝日が確定で休みに指定されます。\n"
                + "\n休職中スタッフは確定で休みに指定されます。\n"
                + "希望の指定休+連続勤務の制約により休みになる日＋その他の非出勤日<=指定休の日数\n"
                + "となる様に希望またはスタッフ条件.xlsxを見直してください\n"
            )
        if not conflicts:
            print("[指定休診断] 確定休みが上限を超えるスタッフはいません")
        return conflicts

    def apply_offrequest_constraints(self):
        """
        指定休の制約
        - 月間の非出勤は self.offrequest_day に基づく
        - 夏休み、有給、育休、産休、特別休暇、慶弔休暇はself.offrequest_dayに含めない
        - 非出勤と希望の指定休を0.5日単位で集計し、self.offrequest_dayを上限とする
        - 外来スタッフ・休職中スタッフは制約の対象外
        - 育休・産休の日は集計から除き、残りの日に上限を適用する（#155）。
          月途中で休業に入る場合も、休業から復帰する場合も同じ扱いで、
          月全体が休業の場合は対象外
        """
        limit_units = self.offrequest_day * 2
        if not isinstance(limit_units, numbers.Real) or not float(limit_units).is_integer() or limit_units < 0:
            raise ValueError("指定休日数は0以上の0.5日単位で入力してください")
        limit_units = int(limit_units)
        self.log_offrequest_conflicts()
        self.offrequest_units = {}
        for staff in self.staff.index:
            day_off_vars = []
            # 育休・産休・外来スタッフ・休職中スタッフは制約の対象外
            if self.staff.loc[staff,'休職']:
                continue
            
            if 16 in self.get_eligible_sections.get(staff, []):#外来
                continue
            
            # 育休・産休（hope_mapping: 3=育休, 12=産休）の扱い（#155）
            # 育休・産休の日を集計から除き、残りの日に通常の上限を適用する。
            # 月途中で休業に入る場合も、休業から復帰する場合も同じ扱い。
            # 月全体が休業の場合は集計対象日が無く、制約の対象外になる
            count_days = self._offrequest_count_days(staff)
            if self._has_leave_request_in_month(staff):
                if not count_days:
                    print(f"staff{staff}は月全体が育休・産休のため指定休の日数確保制約の対象外")
                    continue
                print(
                    f"staff{staff}は育休・産休の日を除いた{len(count_days)}日のみ"
                    f"指定休の上限を適用"
                )

            #self.offrequest_day: 非出勤数が指定休の数 となるようにする
            #非出勤に夏休み・有給・育休・産休・特別休暇・慶弔休暇は含めないのでスタッフごとの実際の非出勤の数はnon_attendanceで取得する
            for day in count_days:
                half = self._half_day_hope(staff, day)
                if half is not None:
                    optional = getattr(self.optimizer, "optional_half_work", {}).get((staff, day))
                    if optional is not None:
                        day_off_vars.append(1 - optional[1])
                    else:
                        day_off_vars.append(sum(kind == "指" for kind in half[1].values()))
                    continue
                day_off_var = self._non_attendance(staff, day)
                print(f"staff{staff}の{day}日の非出勤状況: {day_off_var}")
                if day_off_var is not None:
                    day_off_vars.append(2 * day_off_var)

            #指定休以下を設定する（必要配置人数確保を優先するため）
            if day_off_vars:
                self.offrequest_units[staff] = sum(day_off_vars)
                with self.model.group_scope(
                    f"work_constraints.py:offrequest_cap:staff{staff}"
                ):
                    self.model.Add(sum(day_off_vars) <= limit_units)

    def apply_optional_half_day_constraints(self):
        limit_units = int(self.offrequest_day * 2)
        carryover = getattr(self.optimizer, "previous_december_carryover", None) or {}
        fixed_periods = carryover.get("period_attendance", {})
        for (staff, day), (period, work) in self.optimizer.optional_half_work.items():
            candidates, eligible, target = self.period_candidates[day]
            count = sum(candidates[period])
            needed = self.model.NewBoolVar(f"optional_needed_{staff}_{day}")
            if staff in eligible:
                self.model.Add(count <= target).OnlyEnforceIf(needed)
                self.model.Add(count >= target + 1).OnlyEnforceIf(needed.Not())
                if (staff, day) not in fixed_periods:
                    self.model.Add(count >= target).OnlyEnforceIf(work.Not())
            else:
                self.model.Add(needed == 0)

            cap_full = self.model.NewBoolVar(f"optional_cap_full_{staff}_{day}")
            units = self.offrequest_units.get(staff)
            if units is None or day not in self._current_month_days():
                self.model.Add(cap_full == 0)
            else:
                self.model.Add(units == limit_units).OnlyEnforceIf(cap_full)
                self.model.Add(units <= limit_units - 1).OnlyEnforceIf(cap_full.Not())

            oncalls = [
                pair
                for other in self.staff.index if other != staff
                for pair in [self.optimizer.get_oncall_pair(staff, other, day)]
                if pair is not None
            ] if period == "PM" else []
            if (staff, day) not in fixed_periods:
                self.model.Add(work <= needed + cap_full + sum(oncalls))
                
                
    @staticmethod
    def _is_year_end_holiday_date(date):
        return (date.month == 12 and date.day in (30, 31)) or (
            date.month == 1 and date.day in (1, 2, 3)
        )

    @staticmethod
    def _year_end_dispensing_target(date):
        base_year = date.year if date.month == 12 else date.year - 1
        start = datetime.date(base_year, 12, 30)
        first_target = 7 if (start - datetime.timedelta(days=1)).weekday() == 6 else 4
        return first_target if (date - start).days % 2 == 0 else 11 - first_target

    def _holiday_attendance_target(self, day):
        date = self._get_date(day)

        def is_holiday_date(value):
            if self._is_year_end_holiday_date(value) or value.weekday() == 6:
                return True
            if value.year == self.year and value.month == self.month:
                return self._is_holiday(value.day)
            return bool(jpholiday.is_holiday(value))

        if not is_holiday_date(date):
            return None

        steps = 0
        while is_holiday_date(date):
            if self._is_year_end_holiday_date(date):
                target = self._year_end_dispensing_target(date)
                return target if steps % 2 == 0 else 11 - target
            steps += 1
            date -= datetime.timedelta(days=1)
        return 4 if steps % 2 == 1 else 7

    def _get_daily_attendance_target(self, day):
        """
        既存のセクション必要人数を日単位の出勤目標人数に集約する。
        - 当日夏休み・有給希望があっても必要人数に変更は行わない、（目標人数になるべく収束するような制約のため）
        - 外来スタッフの希望は−１しない
        - 必要配置人数に外来所属スタッフは含めない
        - 曜日ごとの必要人数上限
        """
        holiday_target = self._holiday_attendance_target(day)
        if holiday_target is not None:
            return holiday_target

        weekday = self._get_weekday(day)
        week_number = (day - 1) // 7 + 1
        dispensing_required = 6 if weekday == 4 and week_number % 2 == 0 else 7
        section_requirements = self._get_section_min_requirements(
            day=day,
            weekday=weekday,
            is_holiday=False,
            prev_day_is_holiday=self._is_prev_day_holiday(day),
        )
        overlapping = section_requirements.get('入退院センター', 0)
        if weekday == 5:
            overlapping += section_requirements.get('化療', 0)
        return sum(section_requirements.values()) + dispensing_required - overlapping

    def _attendance_section_ids(self, day):
        """当日の勤務要件に含まれる専属セクションIDを返す。"""
        weekday = self._get_weekday(day)
        if (
            weekday == 6
            or self._is_holiday(day)  # 祝日
            or self._is_year_end_holiday_date(self._get_date(day))
        ):
            return {1}

        requirements = self._get_section_min_requirements(
            day=day,
            weekday=weekday,
            is_holiday=False,
            prev_day_is_holiday=self._is_prev_day_holiday(day),
            )
        name_to_id = {
            '入退院センター':3,
            '1-2F':4,
            '3F':5,
            '4F':6,
            '5F':7,
            'DI':8,
            '化療':9,
            '緩和回診(専任)':10,
            'ポリファーマシーチーム':11,
            'せん妄ラウンド':12,
            'AST':13,
            '感染管理':14,
            '外来':16
        }
        return {
            name_to_id[name]
            for name, required_count in requirements.items()
            if required_count > 0
        } | {1}

    def _is_outpatient_staff(self):
        """外来所属スタッフは本ツール上では全て出勤とする"""  
        outpatient_floor = 16
        for day in range(1,self.days+1):
            for staff in self.staff.index:
                work_var = self.optimizer.get_primary_work_var(staff, day)
                if outpatient_floor in self.eligible_sections.get(staff, []):
                    self.model.Add(work_var == 1)
    
    def _get_carryover_fixed_attendance(self):
        """12月からの引き継ぎで固定された勤務の辞書を返す（#326）。

        戻り値: {(スタッフ, 日): 出勤かどうか}
        引き継ぎ（結果CSV・希望表の色方式のどちらでも）がない場合は
        空の辞書を返す。固定された（スタッフ, 日）は「決定済み」として
        扱い、通常のルール（前年の年末年始ルール、出勤人数の目標）
        より決定内容を優先するために使う。
        """
        optimizer = getattr(self, "optimizer", None)
        carryover = (
            getattr(optimizer, "previous_december_carryover", None) or {}
        )
        return carryover.get("attendance", {}) or {}

    def _is_carryover_fixed_day(self, day):
        """指定した日が、引き継ぎで固定された日かどうかを返す（#326）。

        引き継ぎで1名でも勤務が固定されている日は、その日全体が
        12月の決定に含まれる日として扱う。
        """
        return any(
            fixed_day == day
            for _, fixed_day in self._get_carryover_fixed_attendance()
        )

    #前年の年末年始出勤者が同一日に出勤可能者に含まれない様にする
    def _is_year_end_or_new_year(self,last_first_day,staff,work_var,has_work_request,forced_work_hopes):
        """
        前年の年末年始該当びに出勤であったかどうかを判定、
        - 対象スタッフであれば、candidates_by_staffから除外する
        - 当日出勤希望があれば本制約の対象外とする
        - 12月からの引き継ぎで固定された日は決定済みのため対象外とする
          （#326。前年の年末年始ルールより決定内容を優先する。
          当直ペアリングの免除と同じ考え方）

        """
        if self._hope_matches(has_work_request, forced_work_hopes):
            return
        # 引き継ぎで固定された（スタッフ, 日）は決定済みなので、
        # 前年の年末年始ルールで休みに固定しない
        if (staff, last_first_day) in self._get_carryover_fixed_attendance():
            return
        target_date = self._get_date(last_first_day)
        previous_year_worked = False
        if target_date.month == 12 and target_date.day == 30:
            previous_year_worked = self._is_previous_year_december_30_staff(
                staff, last_first_day
            )
        elif target_date.month == 12 and target_date.day == 31:
            previous_year_worked = self._is_previous_december_31_staff(
                staff, last_first_day
            )
        elif target_date.month == 1 and target_date.day == 1:
            previous_year_worked = self._is_previous_january_1_staff(
                staff, last_first_day
            )
        elif target_date.month == 1 and target_date.day == 2:
            previous_year_worked = self._is_previous_january_2_staff(
                staff, last_first_day
            )
        elif target_date.month == 1 and target_date.day == 3:
            previous_year_worked = self._is_previous_january_3_staff(
                staff, last_first_day
            )
        if previous_year_worked:
            self.model.Add(work_var == 0)
            self.__dict__.setdefault("_fixed_off_days", set()).add(
                (staff, last_first_day)
            )

    def _is_previous_year_december_30_staff(self, staff, day):
        """12/30の前年出勤者かどうかを判定"""
        return (
            self._get_date(day).month == 12
            and self._get_date(day).day == 30
            and staff in self.previous_year_december_30_staff
        )

    def _is_previous_december_31_staff(self,staff,day):
        return (
            self._get_date(day).month == 12
            and self._get_date(day).day == 31
            and staff in self.previous_december_31_staff
        )
    def _is_previous_january_1_staff(self, staff, day):
        return (
            self._get_date(day).month == 1
            and self._get_date(day).day == 1
            and staff in self.previous_january_1_staff
        )
    def _is_previous_january_2_staff(self, staff, day):
        return (
            self._get_date(day).month == 1
            and self._get_date(day).day == 2
            and staff in self.previous_january_2_staff
        )
    def _is_previous_january_3_staff(self, staff, day):
        return (
            self._get_date(day).month == 1
            and self._get_date(day).day == 3
            and staff in self.previous_january_3_staff
        )

    # 全スタッフに共通で付与されるセクション（休み・明け・研修・学会）。
    # これらは「勤務にひも付く所属業務」には数えない。
    UNIVERSAL_SECTIONS = {0, 17, 28, 29}

    def _has_duty_section(self, staff):
        """
        当日の必要業務とは別に、勤務にひも付く所属業務を持つかを返す。

        課長（25）・部長（26）・RI（22）・医薬品安全使用WG（24）・
        せん妄ラウンド（12）など、日々の必要人数の対象にはならない業務
        だけを持つスタッフが該当する。
        全員に付与される休み（0）・明け（17）・研修（28）・学会（29）は
        所属業務として数えない。
        """
        eligible_sections = getattr(self, "eligible_sections", None)
        if eligible_sections is None:
            eligible_sections = getattr(self, "get_eligible_sections", {})
        return any(
            section not in self.UNIVERSAL_SECTIONS
            for section in eligible_sections.get(staff, [])
        )

    def apply_attendance_constraints(self):
        """
        スタッフごとの出勤フラグと日別必要人数を制約する。
        - 当日有給・夏休み希望がある場合、必要合計人数を変更しない。
        - あくまでなるべく必要配置人数を確保するように設定
        - 当直希望がある場合は出勤とする
        - 出勤人数の過不足はペナルティで調整されるため
        - 外来スタッフは本制約の対象外（全て出勤とする）
        - 前日に当直があった場合は出勤不可とする
        - 産休・育休希望がある場合は出勤不可とする
        - 前日に当直があった場合は出勤不可とする
        - 外来スタッフは全て出勤とする(本ツールでは制約の対象外)
        - 日曜祝日出勤はスタッフ条件.xlsxの「日曜出勤」=TRUEの場合のみ許可する
        ただし、希望があればその限りではない。
        - 学会、研修などの出張希望がある場合は考慮する
        - 年末年始の出勤制約を考慮する（前年の12月30日、31日および当年の1月1日～3日に出勤していた場合は当日出勤不可とする）
        """
        forced_work_hopes = {1, 6, 8, 9, 10, 11} # 希望出勤の値 出勤・研修・学会・当直
        forced_off_hopes = FORCED_OFF_HOPE_VALUES # 希望休 休み・有給・育休・慶弔休暇・産休・特別休暇

        for day in range(1, self.days + 1):
            target = self._get_daily_attendance_target(day)#必要人数合計
            section_ids = self._attendance_section_ids(day)#専属業務セクションID
            #日曜、祝日、年末年始（12/30-1/3)
            is_sunday_or_holiday = (
                self._get_weekday(day) == 6 or self._is_holiday(day)
                or self._is_year_end_holiday_date(self._get_date(day))
            )
            period_candidates = {"AM": [], "PM": []}
            candidates_by_staff = {}
            
            for staff in self.staff.index:
                
                    
                #外来スタッフは制約の対象外 sectionid:16
                if 16 in self.eligible_sections.get(staff, []):
                    continue
                work_var = self.optimizer.get_primary_work_var(staff, day)
                if work_var is None:
                    continue
                
                #スタッフごとの希望
                hope_value = self._get_hope_value(staff, day, default=7)
                
                # 年末年始の制約を適用するかどうかを判定
                #外来スタッフは前行でスキップ済み
                self._is_year_end_or_new_year(
                    last_first_day=day,
                    staff=staff,
                    work_var=self.optimizer.get_primary_work_var(staff, day),
                    has_work_request= hope_value,
                    forced_work_hopes=forced_work_hopes,
                )
                is_on_leave = self._is_enabled_value(
                    self._get_staff_column_value(staff, '休職')
                )
                #休職または希望休の場合は出勤不可とする
                #明け許容（17、#301）の日も通常の休み希望と同じく終日休み。
                #明けの日は朝9時で帰るため勤務はなく、許容されるのは
                #「前日に当直が入ること」だけ（当直側の制約で扱う）
                if is_on_leave or self._hope_matches(hope_value, forced_off_hopes):
                    self.model.Add(work_var == 0)
                    self.__dict__.setdefault("_fixed_off_days", set()).add((staff, day))# 固定休みの日を記録
                    continue

                #当直明け希望（○=16）の日は出勤不可とする（指定休には数えない）
                if self._hope_matches(hope_value, {16}):
                    self.model.Add(work_var == 0)
                    continue
                
                #産休・育休希望がある場合は出勤不可とする
                if self._hope_matches(hope_value, {3, 12}):
                    self.model.Add(work_var == 0)
                    continue
                
                #前日に当直があった場合は出勤不可とする,配置可能人数に含めない
                #当日に出勤希望がある際は、前日の当直を避けているoncall_constraintにて制約を設けているためここでは考慮しない
                had_oncall_yesterday = self._get_had_oncall_yesterday_var(
                    staff, day
                )
                # 前日に当直があった場合は出勤不可
                self.model.Add(work_var == 0).OnlyEnforceIf(
                    had_oncall_yesterday
                )
                    
                eligible_sections = self.eligible_sections.get(staff, [])#配置可能なフロア
                # 候補者かどうかを判定する 
                is_candidate = any(
                    section in eligible_sections for section in section_ids
                )
                outpatient_floor = 16
                # 外来所属スタッフは候補者から除外する
                if outpatient_floor in eligible_sections:
                    is_candidate = False

                if is_sunday_or_holiday:
                    # 日曜日または祝日の場合は、日曜出勤可能か希望出勤があるかを確認する
                    can_work_sunday = self._is_enabled_value(
                        self._get_staff_column_value(staff, '日曜出勤')
                    )
                    # 日曜出勤希望があるかどうかを確認する
                    has_work_request = self._hope_matches(
                        hope_value, {1, 9, 10}
                    )
                    # 日曜出勤可能か希望出勤があるかを考慮して候補者かどうかを更新する
                    is_candidate = is_candidate and (
                        can_work_sunday or has_work_request
                    )

                if not is_candidate:
                    #当直希望がある場合は出勤とする
                    if self._hope_matches(hope_value, {8}):
                        self.model.Add(work_var == 1)
                        continue
                    #出勤希望がある場合は強制的に出勤とする
                    if self._hope_matches(hope_value, {1, 9, 10}):#1:出勤,9:午前出勤希望、10:午後出勤希望
                        self.model.Add(work_var == 1)
                        continue
                    #学会・研修会希望がある場合は出勤とみなす
                    if self._hope_matches(hope_value, {6,11}):#2:学会・研修会希望
                        self.model.Add(work_var == 1)
                        continue
                    # 課長・部長・RIなど、当日の必要業務には含まれないが
                    # 勤務にひも付く所属業務を持つスタッフは、日曜・祝日以外は
                    # 候補者でなくても一律で休みに固定しない（#203）。
                    # 出勤人数（period_candidates）のカウントには含めず、
                    # 指定休の集計からも除外しないことで、通常のスタッフと
                    # 同じく指定休の上限（offrequest_day）の範囲で休む。
                    # 休み希望・出勤希望・当直希望・学会/研修希望は、この分岐
                    # より前で従来どおり処理されている。
                    if not is_sunday_or_holiday and self._has_duty_section(staff):
                        continue
                    # 候補者でない場合は出勤不可
                    self.model.Add(work_var == 0)
                    self.__dict__.setdefault("_fixed_off_days", set()).add((staff, day))# 固定休みの日を記録
                    if not is_sunday_or_holiday:#日曜祝日以外の場合はoffrequestから除外する
                        self._offrequest_excluded_days.add((staff, day))
                    continue

                # 候補者として選ばれた場合は、出勤変数を候補者リストに追加する
                if not self._hope_matches(hope_value, {6, 11}):
                    candidates_by_staff[staff] = work_var
                    optional = getattr(self.optimizer, "optional_half_work", {}).get((staff, day))
                    for period in ("AM", "PM"):
                        if optional is not None and optional[0] == period:
                            period_candidates[period].append(optional[1])
                        elif not self._hope_matches(
                            hope_value, {10 if period == "AM" else 9}
                        ):
                            period_candidates[period].append(work_var)
                # 希望出勤がある場合は強制的に出勤とする
                if self._hope_matches(hope_value, forced_work_hopes):
                    self.model.Add(work_var == 1)
                    
            self.__dict__.setdefault("period_candidates", {})[day] = (
                period_candidates, set(candidates_by_staff), target
            )
            for period, candidates in period_candidates.items():
                count = sum(candidates)
                if is_sunday_or_holiday:
                    # 引き継ぎで固定された日は決定済みのため、
                    # 出勤人数の目標（人数一致）は適用しない（#326）。
                    # 休業日など、決定内容が通常の祝日目標と合わない
                    # 場合に、決定を再現できなくなるため
                    if not self._is_carryover_fixed_day(day):
                        self.model.Add(count == target)
                    continue
                upper_bound = max(target, len(candidates_by_staff))
                shortage = self.model.NewIntVar(
                    0, upper_bound, f'attendance_shortage_{period}_{day}'
                )
                excess = self.model.NewIntVar(
                    0, upper_bound, f'attendance_excess_{period}_{day}'
                )
                self.model.Add(count - target == excess - shortage)
                self.optimizer.register_objective_term(
                    f'attendance_requirement_{period}_{day}',
                    5000 * (shortage + excess),
                )

            if is_sunday_or_holiday:
                continue

            if (
                target > 0
                and 4 in section_ids
                and '必須メンバー' in self.staff.columns
            ):
                required_staff_vars = [
                    candidates_by_staff[staff]
                    for staff in candidates_by_staff
                    if self._is_enabled_value(
                        self.staff.loc[staff, '必須メンバー']
                    )
                    and 4 in self.eligible_sections.get(staff, [])
                ]
                if required_staff_vars:
                    self.model.Add(sum(required_staff_vars) >= 1)

        #日曜日の出勤は可能な限り月1回までとする制約を追加
        sunday_holiday_penalties = self.add_sunday_holiday_work_constraints()
        #日曜・祝日の主任は希望者を除き1名までとする制約を追加（#351）
        self.add_sunday_holiday_manager_limit()
        #年末年始の出勤負担を前年と調整する制約を追加
        year_end_balance_penalties = self.add_year_end_balance_penalties()


        #同一スタッフが同日に出勤とならないように
        # 連続勤務に関する制約を追加
        self.add_consecutive_work_constraints()
        self.optimizer.register_objective_term(
            'attendance_sunday_holiday',
            WEIGHT_SUNDAY_HOLIDAY_EXCESS * sum(sunday_holiday_penalties),
        )
        self.optimizer.register_objective_term(
            'attendance_year_end_balance',
            WEIGHT_YEAR_END_BALANCE * sum(year_end_balance_penalties),
        )
        # ここまでで出勤に関する制約を追加

    def add_year_end_balance_penalties(self):
        """
        年末年始（12/30〜1/3）の出勤負担を前年と調整するソフト制約。
        - 前年の年末年始に働いた日数が多いスタッフほど、今年の年末年始出勤にペナルティをかける
          （ペナルティは前年の勤務日数 × 今年の年末年始出勤で計算する）
        - 同じ日付の前年出勤者は_is_year_end_or_new_yearで出勤不可（ハード制約）。
          本制約は日付をまたいだ期間全体の平準化を担う
        - 外来スタッフは対象外（本ツールでは全て出勤として扱うため）
        """
        previous_year_end_sets = [
            getattr(self, 'previous_year_december_30_staff', set()),
            getattr(self, 'previous_december_31_staff', set()),
            getattr(self, 'previous_january_1_staff', set()),
            getattr(self, 'previous_january_2_staff', set()),
            getattr(self, 'previous_january_3_staff', set()),
        ]
        year_end_days = [
            day for day in range(1, self.days + 1)
            if self._is_year_end_holiday_date(self._get_date(day))
        ]
        if not year_end_days:
            return []
        penalties = []
        for staff in self.staff.index:
            if 16 in self.get_eligible_sections.get(staff, []):
                continue
            previous_count = sum(
                staff in previous_set for previous_set in previous_year_end_sets
            )
            if previous_count == 0:
                continue
            for day in year_end_days:
                work_var = self.optimizer.get_primary_work_var(staff, day)
                if work_var is not None:
                    penalties.append(previous_count * work_var)
        print(f"年末年始調整ペナルティ変数: {len(penalties)}個作成")
        return penalties

    def add_day_off_oncallnextday(self):
        """
        明けの次の日はなるべく休みにする
        - ソフト制約
        - 出勤希望があれば制約の対象外
        - 外来スタッフは本制約の対象外
        """
        penalties = []
        for staff in self.staff.index:
            # 外来スタッフは本制約の対象外 sectionid:16
            if 16 in self.get_eligible_sections.get(staff, []):
                continue
            
            for day in range(2, self.days + 1):  # 2日から最終日まで
                #対象日に出勤希望があれば制約の対象外
                staff_hope = self._get_hope_value(staff, day, default=7)
                if self._hope_matches(staff_hope, {1,9,10}):#出勤、AM・PM出勤希望
                    continue
                
                #primary_shiftの勤務状況変数を取得する
                oncall_two_days_ago = self._get_had_oncall_yesterday_var(staff, day - 1)#前々日に当直があったかどうかの変数
                work_var = self.optimizer.get_primary_work_var(staff, day)
                print(f"スタッフ{staff}の{day}日の前日に当直があったかどうか: {oncall_two_days_ago}")
                
                if work_var is None:
                    continue
                
                
                #当直の翌々日(明けの次の日)のペナルティ変数を作成
                penalty_var = self.model.NewBoolVar(f'dayoff_oncallnextday_penalty_{staff}_{day}')
                self.model.AddMinEquality(
                    penalty_var,
                    [oncall_two_days_ago, work_var]
                )
                penalties.append(penalty_var)

        return penalties

    def _has_maternity_leave_in_chemo(self, day):
        # 化療フロアの値は6（FLOOR_MAPPING）。mode2の判定と揃える
        for staff in self.staff.index:
            if 6 in {
                self.staff.loc[staff, column]
                for column in ('Floor', 'Floor2', 'Floor3')
                if column in self.staff.columns
            } and self._hope_matches(
                self._get_hope_value(staff, day, default=7), {3}
            ):
                return True
        return False

    @staticmethod
    def _is_full_day_off_hope(hope_value):
        """希望が終日休みを意味するか（複合希望は全要素が休み系の場合のみ終日休み）。

        当直明け希望（16）も終日出勤不可として扱う。
        明け許容（17）は休みの種類ではない修飾コードなので判定から除く（#301）。
        例: [14, 17]（指可）は終日休み希望として扱う。
        """
        off_values = FORCED_OFF_HOPE_VALUES | {16}
        if isinstance(hope_value, (list, tuple, set)):
            values = [value for value in hope_value if value != 17]
            return bool(values) and all(
                value in off_values for value in values
            )
        return hope_value in off_values

    def add_chemo_weekday_attendance_floor(self):
        """平日の化療配置可能者の出勤人数に下限を設ける。

        下限 = 基準人数（4名、化療フロアの育休該当者がいる日は3名）
               − その日の有休希望人数（終日有休は1人、半日有休は0.5人として数える）
        有休希望は配置人数が減ることを承知で提出されるため、希望がある分だけ
        下限を下げる。他の希望休みにより出勤可能な人数が下限を下回る日は、
        出勤可能な人数を下限とする（解なし回避）。
        """
        chemo_staff = [
            staff for staff in self.staff.index
            if 9 in self.eligible_sections.get(staff, [])
        ]
        if not chemo_staff:
            return
        for day in range(1, self.days + 1):
            weekday = self._get_weekday(day)
            if weekday > 4 or self._is_holiday(day):
                continue
            is_year_end_holiday_period = (
                (self.month == 12 and day in {30, 31})
                or (self.month == 1 and day == 1)
            )
            if is_year_end_holiday_period:
                continue
            base_required = 3 if self._has_maternity_leave_in_chemo(day) else 4
            paid_leave_units = 0.0
            attendable_count = 0
            work_vars = []
            for staff in chemo_staff:
                hope_value = self._get_hope_value(staff, day, default=7)
                if hope_value == 4:
                    paid_leave_units += 1.0
                elif (
                    isinstance(hope_value, (list, tuple, set))
                    and 4 in hope_value
                    and not self._is_full_day_off_hope(hope_value)
                ):
                    # 半日だけ有休の複合希望（例: AM有PM出）は0.5人分
                    paid_leave_units += 0.5
                work_var = self.optimizer.get_primary_work_var(staff, day)
                if work_var is None:
                    continue
                work_vars.append(work_var)
                if not self._is_full_day_off_hope(hope_value):
                    attendable_count += 1
            floor = math.ceil(base_required - paid_leave_units)
            floor = min(floor, attendable_count)
            if floor <= 0 or not work_vars:
                continue
            print(
                f"day{day}: 化療出勤下限={floor}"
                f"（基準{base_required}−有休希望{paid_leave_units}、"
                f"出勤可能{attendable_count}）"
            )
            self.model.Add(sum(work_vars) >= floor)

    def add_chemo_saturday_attendance_floor(self):
        """土曜日の化療配置可能者の出勤人数に下限（1名）を設ける（#58）。

        mode2 の土曜化療は「終日出勤できる化療配置可能者」を候補とするため、
        mode1 の時点で土曜の出勤者が 0 名だと、mode2 は配置不能で停止して
        しまう（2026 年 12 月 5 日に実際に発生）。各土曜日に少なくとも
        1 名の出勤を保証し、土曜化療の候補が必ず残るようにする。

        数え方の決まり（2026-12-05 本人判断）:
        - 当直の日は出勤変数が立つため、当直者も「出勤」に数える。
        - 半日希望がある人は終日出勤にならないため数えない。
        - 終日休みの希望（指・有・育など）や、mode2 で休み扱いになる
          研修・学会の希望がある人は数えない。
        - 数えられる人がいない土曜日は下限を設けない（解なし回避のため。
          その場合は mode2 側が理由を提示して停止する）。

        対象は当月内の土曜日のみとする（翌月へのはみ出し日は、翌月側の
        作成で扱う）。
        """
        chemo_staff = [
            staff for staff in self.staff.index
            if 9 in self.eligible_sections.get(staff, [])
        ]
        if not chemo_staff:
            return
        last_day = calendar.monthrange(self.year, self.month)[1]
        for day in range(1, last_day + 1):
            if self._get_weekday(day) != 5:  # 土曜日のみ
                continue
            if self._is_holiday(day):
                # 土曜と重なる祝日は休日体制で、mode2も土曜化療を
                # 置かないため、出勤の下限は設けない（#288）
                continue
            work_vars = []
            for staff in chemo_staff:
                if self.optimizer.get_half_day_hope(staff, day) is not None:
                    continue  # 半日希望の日は終日出勤にならない
                hope_value = self._get_hope_value(staff, day, default=7)
                if self._is_full_day_off_hope(hope_value):
                    continue  # 終日休みの希望がある人は数えない
                hope_values = (
                    hope_value
                    if isinstance(hope_value, (list, tuple, set))
                    else [hope_value]
                )
                if any(value in {6, 11} for value in hope_values):
                    continue  # 研修・学会は mode2 では休み扱い
                work_var = self.optimizer.get_primary_work_var(staff, day)
                if work_var is None:
                    continue
                work_vars.append(work_var)
            if not work_vars:
                continue
            self.model.Add(sum(work_vars) >= 1)

    def _porifa_pm_attendable(self, staff, day):
        """その日にポリファーマシーメンバーが PM 出勤できる見込みがあるか。

        終日の休み希望・当直明け希望がある日と、PM が休暇種別で
        固定されている半日希望の日は不可。片側だけの出勤希望
        （AM出など）は、もう一方をソルバーが決められるため可とする。
        """
        hope_value = self._get_hope_value(staff, day, default=7)
        if self._is_full_day_off_hope(hope_value):
            return False
        if self._hope_matches(hope_value, {16}):
            return False
        half = self._half_day_hope(staff, day)
        if half is None:
            return True
        return 'PM' not in half[1]

    def add_porifa_pair_guarantee(self):
        """ポリファーマシー実施日の候補ペアを少なくとも1つ確保する（#177）。

        mode2 は「金曜とその4日後の火曜の両日とも、ポリファーマシー
        チーム全員が PM 出勤しているペア」から実施日を選ぶため、
        候補ペアが1つもないと停止する。希望の時点で両日とも全員が
        出勤可能なペアがある月は、そのうち少なくとも1ペアで全員が
        出勤することに強いボーナスを付ける（ソフト制約）。
        希望で全ペアが塞がっている月は制約自体を入れない。
        ペアの判定は作成する月の中だけで行う（12月作成時に併せて
        作られる翌1月1〜3日分は対象にしない）。
        """
        team_column = "ポリファーマシーチーム"
        if team_column not in self.staff.columns:
            return None
        members = [
            staff for staff in self.staff.index
            if self._is_staff_flag(self.staff.at[staff, team_column])
        ]
        if not members:
            return None
        days_in_month = calendar.monthrange(self.year, self.month)[1]
        pair_vars = []
        for friday in range(1, self.days + 1):
            if self._get_weekday(friday) != 4:
                continue
            tuesday = friday + 4
            if tuesday > self.days:
                continue
            if friday > days_in_month or tuesday > days_in_month:
                continue
            if self._is_holiday(friday) or self._is_holiday(tuesday):
                continue
            if not all(
                self._porifa_pm_attendable(staff, day)
                for staff in members
                for day in (friday, tuesday)
            ):
                continue
            work_vars = [
                self.optimizer.get_primary_work_var(staff, day)
                for staff in members
                for day in (friday, tuesday)
            ]
            if any(var is None for var in work_vars):
                continue
            pair_var = self.model.NewBoolVar(f'porifa_pair_{friday}_{tuesday}')
            for var in work_vars:
                self.model.Add(pair_var <= var)
            pair_vars.append(pair_var)
        if not pair_vars:
            return None
        secured = self.model.NewBoolVar('porifa_pair_secured')
        self.model.Add(secured <= sum(pair_vars))
        print(f"ポリファーマシー候補ペア: {len(pair_vars)}件（#177）")
        self.optimizer.register_objective_term(
            'porifa_pair_guarantee',
            -WEIGHT_PORIFA_PAIR_GUARANTEE * secured,
        )
        return secured

    @staticmethod
    def _is_staff_flag(value):
        """スタッフ条件の真偽値セルを bool に寄せる。"""
        if value is None:
            return False
        if isinstance(value, str):
            return value.strip().lower() in {'true', '1', 'yes'}
        if isinstance(value, float) and math.isnan(value):
            return False
        return bool(value)

    def _get_section_min_requirements(self, day, weekday, is_holiday, prev_day_is_holiday):
        if weekday == 6 or is_holiday:
            return {
                '1-2F': 0,
                '3F': 0,
                '4F': 0,
                '5F': 0,
                '化療': 0,
                'DI': 0,
                '入退院センター': 0,
                '感染管理': 0,
                'ポリファーマシー': 0
            }

        is_weekday = weekday <= 4
        is_saturday = weekday == 5
        is_tuesday = weekday == 1
        is_monday = weekday == 0
        is_wednesday = weekday == 2
        is_sunday = weekday == 6
        
        five_f_required = 4
        if (is_tuesday and prev_day_is_holiday) or is_monday or is_wednesday:
            five_f_required = 5

        chemo_required = 0
        if is_weekday:
            chemo_required = 3 if self._has_maternity_leave_in_chemo(day) else 4
        elif is_saturday:
            chemo_required = 2

        yakushin_month = [2, 8, 10, 12]
        pre_yakushin_month = [(m - 1) if m > 1 else 12 for m in yakushin_month]
        di_required = 1
        if self.month in pre_yakushin_month:
            last_week_days = [d for d in range(self.days - 4, self.days + 1)]
            if day in last_week_days:
                di_required = 2
            elif prev_day_is_holiday and not is_sunday:
                di_required = 2
        elif prev_day_is_holiday and not is_sunday:
            di_required = 2

        return {
            '1-2F': 3,#固定
            '3F': 5 if is_tuesday else 4,
            '4F': 5 if is_monday else 4,
            '5F': five_f_required,
            '化療': chemo_required,
            'DI': di_required,
            '入退院センター': 1,
            '感染管理': 1,
            'ポリファーマシー':0,#兼務業務、人数制限なし
        }

    def _prevalidate_section_capacity(self, day, requirements, available_counts, required_staff_12_available):
        conflict_messages = []
        non_mandatory_sections = {'RI'}

        if requirements.get('1-2F', 0) > 0 and len(required_staff_12_available) == 0:
            conflict_messages.append(
                f"必須メンバー不足: 1-2Fは必須メンバー1人以上が必要だが該当者0人"
            )

        for section_name, required_count in requirements.items():
            if required_count <= 0:
                continue
            if section_name in non_mandatory_sections:
                continue
            if not isinstance(available_counts.get(section_name, 0), numbers.Real):
                print(f"ℹ️ [事前検証] Day {day} {section_name}: 当直明け依存のため静的検証をスキップ")

        if conflict_messages:
            print(f"🚨 [事前検証] Day {day}: 競合候補を検出")
            for message in conflict_messages:
                print(f"   - {message}")
            return False

        return True
            
    def _add_shortage_penalty(
        self,
        assigned_vars,
        effective_required,
        required_count,
        day,
        section_name,
    ):
        upper_bound = max(required_count, len(assigned_vars))
        # shortageは配置人数が足りない場合の不足数、excessは配置人数が多い場合の余剰数を表す
        shortage = self.model.NewIntVar(0, upper_bound, f'{section_name}_shortage_{day}')
        excess = self.model.NewIntVar(0, upper_bound, f'{section_name}_excess_{day}')

        # 実際の配置人数と目標人数(effective_required)の差を shortage/excess で表現する
        self.model.Add(
            sum(assigned_vars) - effective_required == excess - shortage
        )

        self.optimizer.register_objective_term(
            f'{section_name}_shortage_{day}',
            10000 * shortage,
        )
        self.optimizer.register_objective_term(
            f'{section_name}_excess_{day}',
            10000 * excess,
        )

        return shortage, excess
    
    def get_year_end_dispensing_required(self, target):
        """
        年末年始(12/30-1/3)の必要人数(4or 7人)を返す
        - 12/29が日曜なら12/30は7人、それ以外は4人
        - 以降1/3まで4人と7人が交互に配置される
        Args:
            target (int): 対象日(day)

        Returns:
            int: 必要人数
        """
        date = self._get_date(target)
        if not self._is_year_end_holiday_date(date):
            raise ValueError(f"{date} は年末年始の対象日ではありません。")
        return self._year_end_dispensing_target(date)

    
    def add_section_requests(self):
        """配置出勤mode1用
        Floorごとの最低人数は_get_section_min_requirementsで定義し、
        不足ペナルティで確保する
        """
        porifa_tuesday_penalties= []
        hold_porifa_tuesday_vars = []
        porifa_tuesday_schedulable_vars = []
        kacho_unassigned_penalties = []
        prev_required = 0#前日の必要配置人数(調剤室用)
        di_days_for_weekly_rule = {}  # day -> (assigned_staff_di, 週1回2名ルールの候補日か)
        
        for day in range(1, self.days + 1):
            #奇数週か偶数週かの判定
            week_number = (day -1)//7+1
            is_odd_week = week_number % 2 == 1#奇数週ならTrue、偶数週ならFalse

            #今週が第何週かを判定
            week_number = (day -1)//7+1

            #曜日、祝日、前日祝日を取得
            weekday = self._get_weekday(day)
            is_weekday = weekday <= 4 #月～金
            is_holiday = self._is_holiday(day)
            is_monday = weekday == 0
            is_tuesday = weekday == 1
            is_wednesday = weekday == 2
            is_thursday = weekday == 3
            is_friday = weekday == 4
            is_saturday = weekday == 5
            is_sunday = weekday == 6
            prev_day_is_holiday = self._is_prev_day_holiday(day)
            is_year_end_holiday_period = (
                (self.month ==12 and day in {30,31})
                or (self.month == 1 and day ==1)
            )
            prev_day_is_sunday = weekday == 0 if day > 1 else False
            
            
            #配置可能なスタッフリスト
            assigned_staff_12 = []
            assigned_staff_3 = []
            assigned_staff_4 = []
            assigned_staff_4_monday = []
            assigned_staff_4_tuesday = []
            assigned_staff_dispensing_tuesday = []
            assigned_staff_5 = []
            assigned_staff_chemo = []
            assigned_staff_di = []
            di_eligible_staff_ids = []
            assigned_staff_dispensing_getsu = []
            assigned_staff_dispensing_kin = []
            assigned_staff_dispensing_saturday = []
            assigned_staff_chemo_saturday = []
            assigned_staff_dispensing_nichi = []
            assigned_staff_nyutain = []
            assigned_staff_infection = []
            assigned_staff_porifa = []
            porifa_staff_ids = []  # ポリファーマシーチームのスタッフIDリスト（per-staff制約用）
            assigned_staff_shinhuzen = []#心不全回診は専属業務ではないが、配置可能な業務として登録する
            assigned_staff_nst = []#NSTは専属業務ではないが、配置可能な業務として登録する
            assigned_staff_jishu = []#実習は専属業務ではないが、配置可能な業務として登録する
            assigned_staff_master = []#マスター管理は専属業務ではないが、配置可能な業務として登録する
            assigned_staff_ri = []#RIは専属業務ではないが、配置可能な業務として登録する
            assigned_staff_kacho = []
            assigned_staff_safetyWG = []#医薬品安全使用WGは専属業務ではないが、配置可能な業務として登録する
            assigned_staff_dementia = []#認知症せん妄ラウンドは専属業務ではないが、配置可能な業務として登録する
            assigned_staff_sectionManager = []#課長
            assigned_staff_manager = []#部長
            
            #必須メンバーのリスト
            required_staff_12 = []
            print(f"スタッフ条件の読み込み{self.staff}")
            for staff in self.staff.index:
                if self.staff.get('必須メンバー', pd.Series(0, index=self.staff.index)).loc[staff] == 1:
                    required_staff_12.append(staff)
            print(f"必須メンバーのリスト: {required_staff_12}")
                    
            required_staff_12_assigned = [] #12Fで必須メンバーが割り当てられた変数リスト
            required_staff_12_available = [] #12F必須メンバーの当日配置可能変数リスト
            
            assigned_lists = {
                '1-2F': assigned_staff_12,
                '3F': assigned_staff_3,
                '4F': assigned_staff_4,
                '4F_月': assigned_staff_4_monday,
                '4F_火': assigned_staff_4_tuesday,
                '5F': assigned_staff_5,
                '化療': assigned_staff_chemo,
                'DI': assigned_staff_di,
                '調剤室_月木_非祝日': assigned_staff_dispensing_getsu,
                '調剤室_火_非祝日': assigned_staff_dispensing_tuesday,
                '調剤室_金_非祝日': assigned_staff_dispensing_kin,
                '調剤室_土': assigned_staff_dispensing_saturday,
                '調剤室_日祝': assigned_staff_dispensing_nichi,
                '入退院センター': assigned_staff_nyutain,
                '感染管理': assigned_staff_infection,
                'ポリファーマシー': assigned_staff_porifa,
                '心不全回診': assigned_staff_shinhuzen,
                'NST': assigned_staff_nst,
                '実習': assigned_staff_jishu,
                'マスター管理': assigned_staff_master,
                'RI': assigned_staff_ri,
                '課長業務': assigned_staff_kacho,
                '医薬品安全使用WG': assigned_staff_safetyWG,
                'せん妄ラウンド': assigned_staff_dementia,
                '課長': assigned_staff_sectionManager,
                '部長': assigned_staff_manager,
            }
            section_configs = make_section_configs(
                assigned_lists=assigned_lists,
                required_staff_12=required_staff_12,
                required_list=required_staff_12_assigned,
            )
            
            
            self._build_section_availability(section_configs=section_configs,day = day,year= self.year,
                                            required_staff_12_available=required_staff_12_available,
                                            required_staff_12_assigned=required_staff_12_assigned,
                                            required_staff_12=required_staff_12,
                                            di_eligible_staff_ids=di_eligible_staff_ids,
                                            porifa_staff_ids=porifa_staff_ids,
                                            prev_year_end_shift=self.prev_year_end_shift,)            

            # available_list は「セクションに所属可能なスタッフのみ」を順に保持するため、
            # セクションごとのローカル index を事前に作って参照する。
            section_staff_pos_map = {}
            for section_name, config in section_configs.items():
                section_id = config['section_id']
                eligible_staff_in_section = [
                    staff for staff in self.staff.index
                    if section_id in self.eligible_sections.get(staff, [])
                ]
                section_staff_pos_map[section_name] = {
                    staff: idx for idx, staff in enumerate(eligible_staff_in_section)
                }
            
            
        
            requirements = self._get_section_min_requirements(
                day=day,
                weekday=weekday,
                is_holiday=is_holiday,
                prev_day_is_holiday=prev_day_is_holiday,
            )
            section_requirements = {
                '1-2F': (
                    requirements['1-2F'],
                    section_configs['1-2F']['available_list']
                ),
                '3F': (
                    requirements['3F'],
                    section_configs['3F']['available_list']
                ),
                '4F': (
                    requirements['4F'],
                    section_configs['4F']['available_list']
                ),
                '5F': (
                    requirements['5F'],
                    section_configs['5F']['available_list']
                ),
                '化療': (
                    requirements['化療'],
                    section_configs['化療']['available_list']
                ),
                'DI': (
                    requirements['DI'],
                    section_configs['DI']['available_list']
                ),
                '入退院センター': (
                    requirements['入退院センター'],
                    section_configs['入退院センター']['available_list']
                ),
                '感染管理': (
                    requirements['感染管理'],
                    section_configs['感染管理']['available_list']
                ),
                'ポリファーマシー': (
                    requirements['ポリファーマシー'],
                    section_configs['ポリファーマシー']['available_list']
                )   
            }
            self._log_candidate_conflicts(
                day=day,
                section_candidates={
                    section_name: section_configs[section_name].get('available_list', [])
                    for section_name in section_requirements
                },
                requirements={
                    section_name: required_count
                    for section_name, (required_count, _) in section_requirements.items()
                },
            )
            total_required = sum(
                required_count
                for required_count,_ in section_requirements.values()
            )
            
            total_candidate_slots = sum(
                len(available_vars)
                for _, available_vars in section_requirements.values()
            )
            print(
                f"Day{day}:"
                f"必要人数合計＝{total_required}",
                f"候補スロット合計＝{total_candidate_slots}"
            )
            available_counts = {
                # 事前検証は静的上限（候補人数）で比較する。
                # BoolVar の和（LinearExpr）を渡すと比較不能で検証が無効化されるため、件数で評価する。
                '1-2F': len(section_configs['1-2F']['available_list']),
                '3F': len(section_configs['3F']['available_list']),
                '4F': len(section_configs['4F']['available_list']),
                '5F': len(section_configs['5F']['available_list']),
                '化療': len(section_configs['化療']['available_list']),
                'DI': len(section_configs['DI']['available_list']),
                '入退院センター': len(section_configs['入退院センター']['available_list']),
                '感染管理': len(section_configs['感染管理']['available_list']),
                'ポリファーマシー': len(section_configs['ポリファーマシー']['available_list']),
            }
            self._prevalidate_section_capacity(
                day=day,
                requirements=requirements,
                available_counts=available_counts,
                required_staff_12_available=required_staff_12_available,
            )
                
            
            """
            12階、3階、4階、5階,DI,ポリファ、ケモ、感染管理、入退院:日曜祝日は0人
            - 出勤希望があれば出勤可能とする,_get_day_on_request_sectionsで定義済み
            """
            if is_sunday or is_holiday:
                """
                日曜祝日0人を適用するフロア
                - 課長業務:出勤希望があれば配置可能とするが、基本的に日祝日は配置しない
                - 配置可能条件:16-22日はシフト作成のため出勤
                - 配置可能条件2:hopelistで希望があれば配置可能とする,DI配置可能メンバーの出勤希望確認に限る
                - 調剤室 は下で別に定義済み、ここには記載しない
                運用上の例外として制約対象外、ここには記載しない
                - name6の16-23日の期間に日曜日がある場合には日曜日配置人数適用から除外
                - 条件に当てはまらない場合はname6勤務&&日曜日は原則0名
                - 年末年始12/30～1/3 は日曜祝日の対象とする
                """
                self.model.Add(sum(assigned_staff_3) == 0)
                self.model.Add(sum(assigned_staff_12) ==0)
                self.model.Add(sum(assigned_staff_4) ==0)
                self.model.Add(sum(assigned_staff_5) ==0)
                self.model.Add(sum(assigned_staff_chemo) ==0)
                self.model.Add(sum(assigned_staff_nyutain) ==0)
                self.model.Add(sum(assigned_staff_infection) ==0)
                self.model.Add(sum(assigned_staff_porifa) ==0)
                self.model.Add(sum(assigned_staff_di) ==0)
                #課長業務については別途定義するためここでは定義しないWorkrequest
            elif is_year_end_holiday_period:#年末年始の期間
                self.model.Add(sum(assigned_staff_3) == 0)
                self.model.Add(sum(assigned_staff_12) ==0)
                self.model.Add(sum(assigned_staff_4) ==0)
                self.model.Add(sum(assigned_staff_5) ==0)
                self.model.Add(sum(assigned_staff_chemo) ==0)
                self.model.Add(sum(assigned_staff_nyutain) ==0)
                self.model.Add(sum(assigned_staff_infection) ==0)
                self.model.Add(sum(assigned_staff_porifa) ==0)
                self.model.Add(sum(assigned_staff_di) ==0)
                    
            """
            ポリファーマシーチーム
            - 火曜日と金曜日に開催し、どちらも兼務業務として配置する
            - 火曜日の開催日は所属メンバー全員が揃う日から選択する
            - 所属メンバー全員が揃っている火曜日に配置する（CP-SAT変数で最適週を決定）
            - 原則として月1回開催
            """
            available_porifa_vars = section_configs['ポリファーマシー']['available_list']

            if is_tuesday and not is_holiday:
                hold_porifa_tuesday, porifa_tuesday_schedulable = (
                    self._get_tuesday_porifa_vars(day)
                )
                # 火曜日のポリファ開催フラグを取得または新規作成
                hold_porifa_tuesday_vars.append(hold_porifa_tuesday)

                # 火曜日のポリファ開催に関する制約を追加する
                porifa_tuesday_schedulable_vars.append(porifa_tuesday_schedulable)
                self.model.Add(sum(assigned_staff_porifa) == 0)


                if available_porifa_vars and assigned_staff_porifa and not is_year_end_holiday_period:                    
                    # 火曜ポリファは所属メンバー全員が可用な場合のみ開催可能
                    self.model.AddMinEquality(porifa_tuesday_schedulable, available_porifa_vars)
                    self.model.Add(hold_porifa_tuesday <= porifa_tuesday_schedulable)
                    print(
                        f"day{day}: 火曜ポリファーマシーは全{len(assigned_staff_porifa)}人が"
                        "配置可能な場合のみ兼務開催可能です。"
                    )
                else:
                    # メンバー/候補が不足している日は開催不可または年末年始休暇期間中は開催不可
                    self.model.Add(hold_porifa_tuesday == 0)#開催不可
                    self.model.Add(porifa_tuesday_schedulable == 0)#開催不可
                    print(f"day{day}: ポリファーマシー担当者が未登録のため開催できません。")
            else:
                #shift_optimizer.py:175-181 で、すべての火曜日に porifa_tuesday_vars が作成されます
                hold_porifa_tuesday, porifa_tuesday_schedulable = (
                    self._get_tuesday_porifa_vars(day)
                )
                hold_porifa_tuesday_vars.append(hold_porifa_tuesday)
                
                # 火曜日のポリファ開催が不可の場合の制約を追加する
                porifa_tuesday_schedulable_vars.append(porifa_tuesday_schedulable)
                self.model.Add(hold_porifa_tuesday == 0)#開催不可
                self.model.Add(porifa_tuesday_schedulable == 0)#開催不可
                self.model.Add(sum(assigned_staff_porifa) == 0)#開催不可
                
            """
            12F
            - weekdayの場合、3人配置
            - 日祝日は配置可能なスタッフは0人、上で定義済み
            （name :[7,10,11,14]のうち1人は必ず出勤にする）
            - 日祝日は0名
            - 曜日ごとの必要配置人数は含めない（apply_attendance_constraints：合計人数で調整）
            - スタッフ条件に「1人は必ず出勤にする」の対象者を追加する
            """
            print(f"day{day}:編集後の12F必須メンバーリスト{required_staff_12}")
            print(f"day{day}:編集後の配置可能リストに基づく12Fの配置必須メンバーのavailable_list: {[var.Name() for var in required_staff_12_available]}")
            if not is_sunday and not is_holiday and not is_year_end_holiday_period:
                available_12f_vars = section_configs['1-2F']['available_list']
                available_staff_12_upper_bound = len(available_12f_vars)

                #必須メンバー(required_staff_12)のうち、少なくとも1人が配置されるようにする
                if required_staff_12_assigned:#必須メンバーの候補変数が存在する場合のみ制約を追加
                    has_required_staff_available = self.model.NewBoolVar(
                        f'has_required_staff_available_12f_{day}'
                    )
                    self.model.Add(sum(required_staff_12_available) >= 1).OnlyEnforceIf(has_required_staff_available)
                    self.model.Add(sum(required_staff_12_available) == 0).OnlyEnforceIf(has_required_staff_available.Not())
                    self.model.Add(
                        sum(required_staff_12_assigned) >= 1
                    ).OnlyEnforceIf(has_required_staff_available)
                else:
                    print(f"day{day}: 1-2Fの必須メンバー候補が存在しないため、必須メンバー配置制約は適用されません。")
            """
            3階は火曜のみ5名、他は4名。
            - 日曜祝日は0名、上で定義済み _build_section_availabilotyで定義済み
            """

            """
            4階：月のみ5名、他は4名。
            - 日曜祝日は0名、上で定義済み
            - 月曜日と火曜日は緩和ケア回診担当者を除く _build_section_availabilotyで定義すみ
            """
                            
            """
            5階：連休明けでない火曜は4名、月・水は5名、木～土は4名
            - 日曜祝日は0名、上で定義済み
            - 連休明けの定義：前日が祝日、もしくは祝日の次の日が火曜日の場合
            - 連休明け火曜は5名
            - それ以外の火曜は4名
            """            

            """
            化学療法 floor=6
            - 育休中のスタッフがいる場合、月〜金は3名
            - hope_list == 3(育休)
            - 育休中のスタッフがいない場合、月〜金は4名
            - 土曜日（専属業務）は2名もしくは1名
            - 日曜祝日は0名、上で定義済み
            """
            """
            DI
            - 薬審前月は当月最終5日間が2名
            - 祝日の翌日は2名
            - それ以外は1名。ただし週（1日から7日ごとのブロック）に1回は2名の日を作る（ループ後にハード制約で追加）
            - 日曜祝日は0名、上で定義済み
            """
            yakushin_month = [2,8,10,12]
            pre_yakushin_month = [(m-1) if m>1 else 12 for m in yakushin_month]
            available_di_vars = section_configs['DI']['available_list']
            n_avail_di = sum(available_di_vars)  # CP-SAT式: 実際に配置可能な人数
            di_days_for_weekly_rule[day] = (
                assigned_staff_di,
                (not is_sunday)
                and (not is_holiday)
                and (not is_year_end_holiday_period)
                and len(available_di_vars) >= 2,
            )
            
            if self.month in pre_yakushin_month and not is_year_end_holiday_period:
                #当月の最終5日間を取得
                last_week_days = [d for d in range(self.days-4,self.days +1)]
                print(f"DIの当月最終5日間: {last_week_days}")
                if day in last_week_days and not is_holiday:
                    required_di = 2
                    if available_di_vars:
                        effective_required = n_avail_di
                        self._add_shortage_penalty(
                            assigned_vars = assigned_staff_di,
                            effective_required = effective_required,
                            required_count = required_di,
                            day = day,
                            section_name = 'di'
                        )
                        print(f"day{day}: DIの配置人数は{required_di}人です（当月最終5日間のため）。(上限は{len(available_di_vars)}人)")
                elif prev_day_is_holiday and not is_holiday:
                    required_di = 2
                    if available_di_vars:
                        effective_required = n_avail_di
                        self._add_shortage_penalty(
                            assigned_vars = assigned_staff_di,
                            effective_required = effective_required,
                            required_count = required_di,
                            day = day,
                            section_name = 'di'
                        )
                elif (is_monday and not is_holiday) or (is_tuesday and not is_holiday) or (is_wednesday and not is_holiday) or (is_thursday and not is_holiday) or(is_friday and not is_holiday) or (is_saturday and not is_holiday): 
                    required_di = 1
                    if available_di_vars:
                        effective_required = n_avail_di
                        self._add_shortage_penalty(
                            assigned_vars = assigned_staff_di,
                            effective_required = effective_required,
                            required_count = required_di,
                            day = day,
                            section_name = 'di'
                        )
                
            else:
                if prev_day_is_holiday and not is_holiday:#祝日の翌日
                    required_di = 2
                    if available_di_vars:
                        effective_required = n_avail_di
                        self._add_shortage_penalty(
                            assigned_vars = assigned_staff_di,
                            effective_required = effective_required,
                            required_count = required_di,
                            day = day,
                            section_name = 'di'
                        )
                elif (is_monday and not is_holiday) or (is_tuesday and not is_holiday) or (is_wednesday and not is_holiday) or (is_thursday and not is_holiday) or(is_friday and not is_holiday) or (is_saturday and not is_holiday):#火〜土
                    required_di = 1
                    if available_di_vars:
                        effective_required = n_avail_di
                        self._add_shortage_penalty(
                            assigned_vars = assigned_staff_di,
                            effective_required = effective_required,
                            required_count = required_di,
                            day = day,
                            section_name = 'di'
                        )
                
            """
            調剤室
            - 調剤室は監査者を含めて、月～木が入退院センター担当含めて7名。
            - 含めないと月〜木は6名、金曜は5名、土曜は5名
            - 金曜は隔週で午前7名、午後6名.→なんで？他の配置人数に影響しそう
            - 土曜：調剤室かつ化学療法の両方に対応可能なスタッフから2名(最低1名) + それ以外の調剤室勤務可能スタッフを含めた合計
            - 土曜日の化学療法業務は兼務業務に配置
            - 休み希望の日は配置しない、上で定義済み
            - 日曜祝日は最低4名、2連続の際は7人程度必要
            - 前日が祝日の日曜日：7人
            - 前日が祝日でない日曜日：4人
            - 前日が祝日・または日曜日でない祝日（平日の祝日):4人
            - 年末年始12/30～1/3 は日曜祝日の対象とする
            - GWは祝日として認識される
            - 2日連続祝日（GW）の時のrequiredの4,7の切り替えは、本番経路の_holiday_attendance_targetで実施
            - 兼務業務と比較して午前のみ、午後のみのスタッフが生じる場合には1日の必要人数を+1
            - 化学療法(課長)は平日化学療法、土曜日のみ調剤室配置可能とする
            - 化学療法室&課長&主任以上のスタッフは平日調剤室配置から除外、土曜日のみ配置可能
            - スタッフ条件['日曜出勤']FALSEのスタッフは日曜祝日配置から除外する
            - 出勤希望があれば日曜祝日配置可能とする
            - 火曜日は緩和ケア回診担当者を除く
            """
            """
            入退院センター 
            - 月〜土は1名
            - 休み希望の日は配置しない、上で定義済み
            - 配置可能なスタッフがいない場合は0人でも許容
            """
            
            """
            医療安全・感染管理
            - 月〜土に1日1人（配置可能なスタッフがいる場合）
            - 当直明けの日は配置しない
            - 休み希望の日は配置しない,上で定義済み
            - 対応可能スタッフ: スタッフ0（専属）、Floor==10（部長）
            - 配置可能なスタッフがいない場合は0人でも許容
            - 日曜祝日は0人
            """
            
            """
            課長
            - 月〜土に1日1人（配置可能なスタッフがいる場合）
            - 当直明けの日は配置しない
            - 休み希望の日は配置しない,上で定義済み
            - 対応可能スタッフ: Floor|Floor2|Floor3==課長
            """            
            
            """
            eligible_sectionsのうち、配置可能としてだけ登録した業務、本来兼務業務の（心不全回診、NST,RI),医薬品安全使用WGは専属業務のシフトに含まれないようにする
            専属業務としては配置しない、兼務業務の方で設定
            eligible_sectionsで配置可能なフロアに判定として兼務業務のセクションIDを追加しているため
            """
            self.model.Add(sum(assigned_staff_shinhuzen) == 0)
            self.model.Add(sum(assigned_staff_nst) == 0)
            self.model.Add(sum(assigned_staff_jishu) == 0)
            self.model.Add(sum(assigned_staff_master) == 0)
            self.model.Add(sum(assigned_staff_ri) == 0)
            self.model.Add(sum(assigned_staff_safetyWG) == 0)
            self.model.Add(sum(assigned_staff_dementia) == 0)
            self.model.Add(sum(assigned_staff_manager) == 0)            
    
            
        # DI: 週に1回は2名配置する（ハード制約）
        # 週の定義は他の箇所と同様、1日から7日ごとのブロックとする。
        # 候補日（日曜・祝日・年末年始期間でなく、DI配置可能メンバーが2人以上いる日）が
        # 1日もない週は制約をかけない（解なし回避）。
        di_weekly_candidates = {}
        for d, (assigned_di, is_candidate) in di_days_for_weekly_rule.items():
            if is_candidate:
                di_weekly_candidates.setdefault((d - 1) // 7 + 1, []).append(d)
        for week_num, candidate_days in di_weekly_candidates.items():
            two_plus_vars = []
            for d in candidate_days:
                assigned_di = di_days_for_weekly_rule[d][0]
                two_plus = self.model.NewBoolVar(f'di_two_plus_{d}')
                self.model.Add(sum(assigned_di) >= 2).OnlyEnforceIf(two_plus)
                self.model.Add(sum(assigned_di) <= 1).OnlyEnforceIf(two_plus.Not())
                two_plus_vars.append(two_plus)
            self.model.Add(sum(two_plus_vars) >= 1)

    #配置
    def add_section_requests_origilnal(self):
        """配置出勤オリジナル関数"""
        porifa_tuesday_penalties= []
        hold_porifa_tuesday_vars = []
        porifa_tuesday_schedulable_vars = []
        kacho_unassigned_penalties = []
        """
        1～2階は月～土は3名
        （name :[7,10,11,14]のうち1人は必ず出勤にする）
        - 日祝日は0名
        - floor=1-2のうちから、月～土は3名選出する
        - スタッフ条件に「1人は必ず出勤にする」の対象者を追加する
        - 選出メンバーの内にname :[7,10,11,14]を必ず1人含める
        - eligible_sectionsのうち、配置可能としてだけ登録した業務、本来兼務業務の（心不全回診、NST,RI),医薬品安全使用WGは専属業務のシフトに含まれないようにする
        """
        print("セクションごとの配置人数の制約を適用します。")
        prev_required = 0#前日の必要配置人数(調剤室用)
        
        for day in range(1, self.days + 1):
            #奇数週か偶数週かの判定
            week_number = (day -1)//7+1
            is_odd_week = week_number % 2 == 1#奇数週ならTrue、偶数週ならFalse

            #今週が第何週かを判定
            week_number = (day -1)//7+1

            #曜日、祝日、前日祝日を取得
            weekday = self._get_weekday(day)
            is_weekday = weekday <= 4 #月～金
            is_holiday = self._is_holiday(day)
            is_monday = weekday == 0
            is_tuesday = weekday == 1
            is_wednesday = weekday == 2
            is_thursday = weekday == 3
            is_friday = weekday == 4
            is_saturday = weekday == 5
            is_sunday = weekday == 6
            prev_day_is_holiday = self._is_prev_day_holiday(day)
            is_year_end_holiday_period = (
                (self.month ==12 and day in {30,31})
                or (self.month == 1 and day ==1)
            )
            prev_day_is_sunday = weekday == 0 if day > 1 else False
            
            
            #配置可能なスタッフリスト
            assigned_staff_12 = []
            assigned_staff_3 = []
            assigned_staff_4 = []
            assigned_staff_4_monday = []
            assigned_staff_4_tuesday = []
            assigned_staff_dispensing_tuesday = []
            assigned_staff_5 = []
            assigned_staff_chemo = []
            assigned_staff_di = []
            di_eligible_staff_ids = []
            assigned_staff_dispensing_getsu = []
            assigned_staff_dispensing_kin = []
            assigned_staff_dispensing_saturday = []
            assigned_staff_chemo_saturday = []
            assigned_staff_dispensing_nichi = []
            assigned_staff_nyutain = []
            assigned_staff_infection = []
            assigned_staff_porifa = []
            porifa_staff_ids = []  # ポリファーマシーチームのスタッフIDリスト（per-staff制約用）
            assigned_staff_shinhuzen = []#心不全回診は専属業務ではないが、配置可能な業務として登録する
            assigned_staff_nst = []#NSTは専属業務ではないが、配置可能な業務として登録する
            assigned_staff_jishu = []#実習は専属業務ではないが、配置可能な業務として登録する
            assigned_staff_master = []#マスター管理は専属業務ではないが、配置可能な業務として登録する
            assigned_staff_ri = []#RIは専属業務ではないが、配置可能な業務として登録する
            assigned_staff_kacho = []
            assigned_staff_safetyWG = []#医薬品安全使用WGは専属業務ではないが、配置可能な業務として登録する
            assigned_staff_dementia = []#認知症せん妄ラウンドは専属業務ではないが、配置可能な業務として登録する
            assigned_staff_sectionManager = []#課長
            assigned_staff_manager = []#部長
            
            #必須メンバーのリスト
            required_staff_12 = []
            print(f"スタッフ条件の読み込み{self.staff}")
            for staff in self.staff.index:
                if self.staff.get('必須メンバー', pd.Series(0, index=self.staff.index)).loc[staff] == 1:
                    required_staff_12.append(staff)
            print(f"必須メンバーのリスト: {required_staff_12}")
                    
            required_staff_12_assigned = [] #12Fで必須メンバーが割り当てられた変数リスト
            required_staff_12_available = [] #12F必須メンバーの当日配置可能変数リスト
            
            assigned_lists = {
                '1-2F': assigned_staff_12,
                '3F': assigned_staff_3,
                '4F': assigned_staff_4,
                '4F_月': assigned_staff_4_monday,
                '4F_火': assigned_staff_4_tuesday,
                '5F': assigned_staff_5,
                '化療': assigned_staff_chemo,
                'DI': assigned_staff_di,
                '調剤室_月木_非祝日': assigned_staff_dispensing_getsu,
                '調剤室_火_非祝日': assigned_staff_dispensing_tuesday,
                '調剤室_金_非祝日': assigned_staff_dispensing_kin,
                '調剤室_土': assigned_staff_dispensing_saturday,
                '調剤室_日祝': assigned_staff_dispensing_nichi,
                '入退院センター': assigned_staff_nyutain,
                '感染管理': assigned_staff_infection,
                'ポリファーマシー': assigned_staff_porifa,
                '心不全回診': assigned_staff_shinhuzen,
                'NST': assigned_staff_nst,
                '実習': assigned_staff_jishu,
                'マスター管理': assigned_staff_master,
                'RI': assigned_staff_ri,
                '課長業務': assigned_staff_kacho,
                '医薬品安全使用WG': assigned_staff_safetyWG,
                'せん妄ラウンド': assigned_staff_dementia,
                '課長': assigned_staff_sectionManager,
                '部長': assigned_staff_manager,
            }
            section_configs = make_section_configs(
                assigned_lists=assigned_lists,
                required_staff_12=required_staff_12,
                required_list=required_staff_12_assigned,
            )
            
            
            self._build_section_availability(section_configs=section_configs,day = day,year= self.year,
                                            required_staff_12_available=required_staff_12_available,
                                            required_staff_12_assigned=required_staff_12_assigned,
                                            required_staff_12=required_staff_12,
                                            di_eligible_staff_ids=di_eligible_staff_ids,
                                            porifa_staff_ids=porifa_staff_ids,
                                            prev_year_end_shift=self.prev_year_end_shift,)            

            # available_list は「セクションに所属可能なスタッフのみ」を順に保持するため、
            # セクションごとのローカル index を事前に作って参照する。
            section_staff_pos_map = {}
            for section_name, config in section_configs.items():
                section_id = config['section_id']
                eligible_staff_in_section = [
                    staff for staff in self.staff.index
                    if section_id in self.eligible_sections.get(staff, [])
                ]
                section_staff_pos_map[section_name] = {
                    staff: idx for idx, staff in enumerate(eligible_staff_in_section)
                }
            
            
        
            requirements = self._get_section_min_requirements(
                day=day,
                weekday=weekday,
                is_holiday=is_holiday,
                prev_day_is_holiday=prev_day_is_holiday,
            )
            section_requirements = {
                '1-2F': (
                    requirements['1-2F'],
                    section_configs['1-2F']['available_list']
                ),
                '3F': (
                    requirements['3F'],
                    section_configs['3F']['available_list']
                ),
                '4F': (
                    requirements['4F'],
                    section_configs['4F']['available_list']
                ),
                '5F': (
                    requirements['5F'],
                    section_configs['5F']['available_list']
                ),
                '化療': (
                    requirements['化療'],
                    section_configs['化療']['available_list']
                ),
                'DI': (
                    requirements['DI'],
                    section_configs['DI']['available_list']
                ),
                '入退院センター': (
                    requirements['入退院センター'],
                    section_configs['入退院センター']['available_list']
                ),
                '感染管理': (
                    requirements['感染管理'],
                    section_configs['感染管理']['available_list']
                ),
                'ポリファーマシー': (
                    requirements['ポリファーマシー'],
                    section_configs['ポリファーマシー']['available_list']
                )   
            }
            self._log_candidate_conflicts(
                day=day,
                section_candidates={
                    section_name: section_configs[section_name].get('available_list', [])
                    for section_name in section_requirements
                },
                requirements={
                    section_name: required_count
                    for section_name, (required_count, _) in section_requirements.items()
                },
            )
            total_required = sum(
                required_count
                for required_count,_ in section_requirements.values()
            )
            
            total_candidate_slots = sum(
                len(available_vars)
                for _, available_vars in section_requirements.values()
            )
            print(
                f"Day{day}:"
                f"必要人数合計＝{total_required}",
                f"候補スロット合計＝{total_candidate_slots}"
            )
            available_counts = {
                # 事前検証は静的上限（候補人数）で比較する。
                # BoolVar の和（LinearExpr）を渡すと比較不能で検証が無効化されるため、件数で評価する。
                '1-2F': len(section_configs['1-2F']['available_list']),
                '3F': len(section_configs['3F']['available_list']),
                '4F': len(section_configs['4F']['available_list']),
                '5F': len(section_configs['5F']['available_list']),
                '化療': len(section_configs['化療']['available_list']),
                'DI': len(section_configs['DI']['available_list']),
                '入退院センター': len(section_configs['入退院センター']['available_list']),
                '感染管理': len(section_configs['感染管理']['available_list']),
                'ポリファーマシー': len(section_configs['ポリファーマシー']['available_list']),
            }
            self._prevalidate_section_capacity(
                day=day,
                requirements=requirements,
                available_counts=available_counts,
                required_staff_12_available=required_staff_12_available,
            )
                
            
            """
            12階、3階、4階、5階,DI,ポリファ、ケモ、感染管理、入退院:日曜祝日は0人
            - 出勤希望があれば出勤可能とする,_get_day_on_request_sectionsで定義済み
            """
            if is_sunday or is_holiday:
                """
                日曜祝日0人を適用するフロア
                - 課長業務:出勤希望があれば配置可能とするが、基本的に日祝日は配置しない
                - 配置可能条件:16-22日はシフト作成のため出勤
                - 配置可能条件2:hopelistで希望があれば配置可能とする,DI配置可能メンバーの出勤希望確認に限る
                - 調剤室 は下で別に定義済み、ここには記載しない
                運用上の例外として制約対象外、ここには記載しない
                - name6の16-23日の期間に日曜日がある場合には日曜日配置人数適用から除外
                - 条件に当てはまらない場合はname6勤務&&日曜日は原則0名
                - 年末年始12/30～1/3 は日曜祝日の対象とする
                """
                self.model.Add(sum(assigned_staff_3) == 0)
                self.model.Add(sum(assigned_staff_12) ==0)
                self.model.Add(sum(assigned_staff_4) ==0)
                self.model.Add(sum(assigned_staff_5) ==0)
                self.model.Add(sum(assigned_staff_chemo) ==0)
                self.model.Add(sum(assigned_staff_nyutain) ==0)
                self.model.Add(sum(assigned_staff_infection) ==0)
                self.model.Add(sum(assigned_staff_porifa) ==0)
                self.model.Add(sum(assigned_staff_di) ==0)
                #課長業務については別途定義するためここでは定義しないWorkrequest
            elif is_year_end_holiday_period:#年末年始の期間
                self.model.Add(sum(assigned_staff_3) == 0)
                self.model.Add(sum(assigned_staff_12) ==0)
                self.model.Add(sum(assigned_staff_4) ==0)
                self.model.Add(sum(assigned_staff_5) ==0)
                self.model.Add(sum(assigned_staff_chemo) ==0)
                self.model.Add(sum(assigned_staff_nyutain) ==0)
                self.model.Add(sum(assigned_staff_infection) ==0)
                self.model.Add(sum(assigned_staff_porifa) ==0)
                self.model.Add(sum(assigned_staff_di) ==0)
                    
            """
            ポリファーマシーチーム
            - 火曜日と金曜日に開催し、どちらも兼務業務として配置する
            - 火曜日の開催日は所属メンバー全員が揃う日から選択する
            - 所属メンバー全員が揃っている火曜日に配置する（CP-SAT変数で最適週を決定）
            - 原則として月1回開催
            """
            available_porifa_vars = section_configs['ポリファーマシー']['available_list']

            if is_tuesday and not is_holiday:
                hold_porifa_tuesday, porifa_tuesday_schedulable = (
                    self._get_tuesday_porifa_vars(day)
                )
                # 火曜日のポリファ開催フラグを取得または新規作成
                hold_porifa_tuesday_vars.append(hold_porifa_tuesday)

                # 火曜日のポリファ開催に関する制約を追加する
                porifa_tuesday_schedulable_vars.append(porifa_tuesday_schedulable)
                self.model.Add(sum(assigned_staff_porifa) == 0)


                if available_porifa_vars and assigned_staff_porifa and not is_year_end_holiday_period:                    
                    # 火曜ポリファは所属メンバー全員が可用な場合のみ開催可能
                    self.model.AddMinEquality(porifa_tuesday_schedulable, available_porifa_vars)
                    self.model.Add(hold_porifa_tuesday <= porifa_tuesday_schedulable)
                    print(
                        f"day{day}: 火曜ポリファーマシーは全{len(assigned_staff_porifa)}人が"
                        "配置可能な場合のみ兼務開催可能です。"
                    )
                else:
                    # メンバー/候補が不足している日は開催不可または年末年始休暇期間中は開催不可
                    self.model.Add(hold_porifa_tuesday == 0)#開催不可
                    self.model.Add(porifa_tuesday_schedulable == 0)#開催不可
                    print(f"day{day}: ポリファーマシー担当者が未登録のため開催できません。")
            else:
                #shift_optimizer.py:175-181 で、すべての火曜日に porifa_tuesday_vars が作成されます
                hold_porifa_tuesday, porifa_tuesday_schedulable = (
                    self._get_tuesday_porifa_vars(day)
                )
                hold_porifa_tuesday_vars.append(hold_porifa_tuesday)
                
                # 火曜日のポリファ開催が不可の場合の制約を追加する
                porifa_tuesday_schedulable_vars.append(porifa_tuesday_schedulable)
                self.model.Add(hold_porifa_tuesday == 0)#開催不可
                self.model.Add(porifa_tuesday_schedulable == 0)#開催不可
                self.model.Add(sum(assigned_staff_porifa) == 0)#開催不可
                
            """
            12F
            - weekdayの場合、3人配置
            - 日祝日は0人、上で定義済み
            """
            print(f"day{day}:編集後の12F必須メンバーリスト{required_staff_12}")
            print(f"day{day}:編集後の配置可能リストに基づく12Fの配置必須メンバーのavailable_list: {[var.Name() for var in required_staff_12_available]}")
            if not is_sunday and not is_holiday and not is_year_end_holiday_period:
                available_12f_vars = section_configs['1-2F']['available_list']
                available_staff_12_upper_bound = len(available_12f_vars)
                n_avail_12f = sum(available_12f_vars)
                required_12f = 3
                print(
                    f"day{day}: 1-2Fの配置人数は3人です。"
                    f"配置可能スタッフ候補数(上限)は{available_staff_12_upper_bound}人です。"
                    f"必須メンバーの候補変数数は{len(required_staff_12_assigned)}人です。"
                )
                print(f"day{day}: 1-2Fの配置可能スタッフのavailable_list: {[var.Name() for var in available_12f_vars]}")
                if available_12f_vars:
                    effective_required_12f = n_avail_12f
                    self._add_shortage_penalty(
                        assigned_vars=assigned_staff_12,
                        effective_required=effective_required_12f,
                        required_count=len(available_12f_vars),
                        day=day,
                        section_name='12f',
                    )
                #必須メンバー(required_staff_12)のうち、少なくとも1人が配置されるようにする
                if required_staff_12_assigned:#必須メンバーの候補変数が存在する場合のみ制約を追加
                    has_required_staff_available = self.model.NewBoolVar(
                        f'has_required_staff_available_12f_{day}'
                    )
                    self.model.Add(sum(required_staff_12_available) >= 1).OnlyEnforceIf(has_required_staff_available)
                    self.model.Add(sum(required_staff_12_available) == 0).OnlyEnforceIf(has_required_staff_available.Not())
                    self.model.Add(
                        sum(required_staff_12_assigned) >= 1
                    ).OnlyEnforceIf(has_required_staff_available)
                else:
                    print(f"day{day}: 1-2Fの必須メンバー候補が存在しないため、必須メンバー配置制約は適用されません。")
            """
            3階は火曜のみ5名、他は4名。
            - 日曜祝日は0名、上で定義済み
            """
            available_3f_vars = section_configs['3F']['available_list']
            print(f"day{day}: 3Fの配置可能スタッフのavailable_list: {[var.Name() for var in available_3f_vars]}")
            n_avail_3f = sum(available_3f_vars)  # CP-SAT式: 実際に配置可能な人数

            if is_tuesday and not is_holiday and not is_year_end_holiday_period:
                required_3f = 5
                if available_3f_vars:
                    effective_required = n_avail_3f
                    
                    self._add_shortage_penalty(
                        assigned_vars = assigned_staff_3,
                        effective_required = effective_required,
                        required_count = required_3f,
                        day = day,
                        section_name = '3f'
                    )
                    print(f"day{day}: 3Fの配置人数は{required_3f}人です。(上限は{len(available_3f_vars)}人)")
            elif not is_sunday and not is_holiday and not is_year_end_holiday_period:
                required_3f = 4
                if available_3f_vars:
                    effective_required = n_avail_3f
                    self._add_shortage_penalty(
                        assigned_vars = assigned_staff_3,
                        effective_required = effective_required,
                        required_count = required_3f,
                        day = day,
                        section_name = '3f'
                    )
                    print(f"day{day}: 3Fの配置人数は{required_3f}人です。(上限は{len(available_3f_vars)}人)")

            """
            4階：月のみ5名、他は4名。
            - 日曜祝日は0名、上で定義済み
            - 月曜日と火曜日は緩和ケア回診担当者を除く _build_section_availabilotyで定義すみ
            """
            
            
            if is_monday and not is_holiday and not is_year_end_holiday_period:
                available_4f_vars = section_configs['4F']['available_list']
                n_available_4f = sum(available_4f_vars)  # CP-SAT式: 実際に配置可能な人数
                            
                required_4f = 5
                if available_4f_vars:
                    effective_required = n_available_4f
                    self._add_shortage_penalty(
                        assigned_vars = assigned_staff_4,
                        effective_required = effective_required,
                        required_count = required_4f,
                        day = day,
                        section_name = '4f'
                    )
                    print(f"day{day}: 4Fの配置人数は{required_4f}人です。(上限は{len(available_4f_vars)}人)")
            elif is_tuesday and not is_holiday and not is_year_end_holiday_period:
                available_4f_vars_tues = section_configs['4F_火']['available_list']
                n_available_4f_tues = sum(available_4f_vars_tues)  # CP-SAT式: 実際に配置可能な人数
                            
                #毎週火曜日は緩和ケア回診担当者を除いたスタッフで構成　_build_section_availabilotyで定義    
                required_4f = 4
                if available_4f_vars_tues:
                    effective_required = n_available_4f_tues
                    self._add_shortage_penalty(
                        assigned_vars = assigned_staff_4_tuesday,
                        effective_required = effective_required,
                        required_count = required_4f,
                        day = day,
                        section_name='4f_tues'
                    )
                    print(f"day{day}: 4F火曜の配置人数は{required_4f}人です。(上限は{len(available_4f_vars_tues)}人)")
            elif not is_sunday and not is_holiday and not is_year_end_holiday_period:
                available_4f_vars = section_configs['4F']['available_list']
                n_available_4f = sum(available_4f_vars)  # CP-SAT式: 実際に配置可能な人数
                            
                required_4f = 4
                if available_4f_vars:
                    effective_required = n_available_4f
                    self._add_shortage_penalty(
                        assigned_vars = assigned_staff_4,
                        effective_required = effective_required,
                        required_count = required_4f,
                        day = day,
                        section_name = '4f'
                    )
                    print(f"day{day}: 4Fの配置人数は{required_4f}人です。(上限は{len(available_4f_vars)}人)")
            
            """
            5階：連休明けでない火曜は4名、月・水は5名、木～土は4名
            - 日曜祝日は0名、上で定義済み
            - 連休明けの定義：前日が祝日、もしくは祝日の次の日が火曜日の場合
            - 連休明け火曜は5名
            - それ以外の火曜は4名
            """            
            if is_tuesday and prev_day_is_holiday and not is_year_end_holiday_period:#連休明け火曜
                available_5f_vars = section_configs['5F']['available_list']
                effective_required = sum(available_5f_vars)  # CP-SAT式: 実際に配置可能な人数
                required_5f = 5
                if available_5f_vars:
                    min_required_5f = self.model.NewIntVar(
                        0,required_5f,f'min_required_5f_day{day}'
                    )
                    self.model.AddMinEquality(
                        min_required_5f,[effective_required,required_5f]
                    )
                    self._add_shortage_penalty(
                        assigned_vars = assigned_staff_5,
                        effective_required = effective_required,
                        required_count = required_5f,
                        day = day,
                        section_name = '5f_tuesday_and_prevholiday'
                    )
                    
            elif ((is_monday and not is_holiday) or (is_wednesday and not is_holiday)) and not is_year_end_holiday_period:#平日の月・水
                available_5f_vars = section_configs['5F']['available_list']
                effective_required = sum(available_5f_vars)  # CP-SAT式: 実際に配置可能な人数
                required_5f = 5
                if available_5f_vars:
                    min_required_5f = self.model.NewIntVar(
                        0,required_5f,f'min_required_5f_day{day}'
                    )
                    self.model.AddMinEquality(
                        min_required_5f,[effective_required,required_5f]
                    )
                    
                    self._add_shortage_penalty(
                        assigned_vars = assigned_staff_5,
                        effective_required = effective_required,
                        required_count = required_5f,
                        day = day,
                        section_name = '5f_monday_or_wednesday'
                    )
            elif is_tuesday and not prev_day_is_holiday and not is_year_end_holiday_period:#通常の火曜は4名
                #可能人数が4人以上ならば最低人数を4人とする
                available_5f_vars = section_configs['5F']['available_list']
                effective_required = sum(available_5f_vars)  # CP-SAT式: 実際に配置可能な人数
                required_5f = 4
                #4人未満ならば、配置可能人数を最低人数とする
                if available_5f_vars:
                    min_required_5f = self.model.NewIntVar(
                        0,required_5f,f'min_required_5f_day{day}'
                    )
                    self.model.AddMinEquality(
                        min_required_5f,[effective_required,required_5f]
                    )
                    self._add_shortage_penalty(
                        assigned_vars = assigned_staff_5,
                        effective_required = effective_required,
                        required_count = required_5f,
                        day = day,
                        section_name = '5f_tuesday'
                    )
            elif (is_thursday or is_friday or is_saturday) and not is_holiday and not is_year_end_holiday_period:#木～土
                available_5f_vars = section_configs['5F']['available_list']
                effective_required = sum(available_5f_vars)  # CP-SAT式: 実際に配置可能な人数
                required_5f = 4
                if available_5f_vars:
                    effective_required = sum(available_5f_vars)
                    min_required_5f = self.model.NewIntVar(
                        0,required_5f,f'min_required_5f_day{day}'
                    )
                    self.model.AddMinEquality(
                        min_required_5f,[effective_required,required_5f]
                    )
                    self._add_shortage_penalty(
                        assigned_vars = assigned_staff_5,
                        effective_required = effective_required,
                        required_count = required_5f,
                        day = day,
                        section_name = '5f_thu_to_sat'
                    )
            """
            化学療法 floor=6
            - 育休中のスタッフがいる場合、月〜金は3名
            - hope_list == 3(育休)
            - 育休中のスタッフがいない場合、月〜金は4名
            - 土曜日（専属業務）は2名もしくは1名
            - 日曜祝日は0名、上で定義済み
            """
            available_chemo_vars = section_configs['化療']['available_list']
            n_avail_chemo = sum(available_chemo_vars)  # CP-SAT式: 実際に配置可能な人数
            
            if is_weekday and not is_holiday and not is_year_end_holiday_period:#月〜金
                required_chemo = 3 if self._has_maternity_leave_in_chemo(day) else 4
                chemo_available_expr = sum(section_configs['化療']['available_list'])
                print(f"day{day}:化学療法の配置可能人数（当直明け反映）は {chemo_available_expr} です。育休中のスタッフがいるか確認します。")
                if available_chemo_vars:
                    effective_required = n_avail_chemo
                    min_required_chemo = self.model.NewIntVar(
                        0,required_chemo,
                        f'min_required_chemo_day{day}'
                    )
                    self.model.AddMinEquality(
                        min_required_chemo,
                        [effective_required, required_chemo]
                    )
                    self._add_shortage_penalty(
                        assigned_vars = assigned_staff_chemo,
                        effective_required = effective_required,
                        required_count = required_chemo,
                        day = day,
                        section_name = 'chemo'
                    )
            elif is_saturday and not is_holiday and not is_year_end_holiday_period:
                required_chemo = 2 #土曜の化学療法は2名（本番経路の_get_section_min_requirementsでも土曜=2名）
                self._add_shortage_penalty(
                    assigned_vars = assigned_staff_chemo,
                    effective_required = required_chemo,
                    required_count = required_chemo,
                    day = day,
                    section_name = 'chemo'
                ) 
                print(f"土曜の化学療法室に配置可能なスタッフは{assigned_staff_chemo}です")           
            """
            DI
            - 2月前、の週の5日間は1日2名 薬審:偶数月の第一木曜日
            - 1名になる日は月曜日以外なら可
            - それ以外は月のみ2名、火～土は1名。
            - 火～土は1名以上配置
            - 日曜祝日は0名、上で定義済み
            """
            yakushin_month = [2,8,10,12]
            pre_yakushin_month = [(m-1) if m>1 else 12 for m in yakushin_month]
            available_di_vars = section_configs['DI']['available_list']
            n_avail_di = sum(available_di_vars)  # CP-SAT式: 実際に配置可能な人数
            
            if self.month in pre_yakushin_month and not is_year_end_holiday_period:
                #当月の最終5日間を取得
                last_week_days = [d for d in range(self.days-4,self.days +1)]
                print(f"DIの当月最終5日間: {last_week_days}")
                if day in last_week_days and not is_holiday:
                    required_di = 2
                    if available_di_vars:
                        effective_required = n_avail_di
                        self._add_shortage_penalty(
                            assigned_vars = assigned_staff_di,
                            effective_required = effective_required,
                            required_count = required_di,
                            day = day,
                            section_name = 'di'
                        )
                        print(f"day{day}: DIの配置人数は{required_di}人です（当月最終5日間のため）。(上限は{len(available_di_vars)}人)")
                elif is_monday and not is_holiday:
                    required_di = 2
                    if available_di_vars:
                        effective_required = n_avail_di
                        self._add_shortage_penalty(
                            assigned_vars = assigned_staff_di,
                            effective_required = effective_required,
                            required_count = required_di,
                            day = day,
                            section_name = 'di'
                        )
                elif (is_tuesday and not is_holiday) or (is_wednesday and not is_holiday) or (is_thursday and not is_holiday) or(is_friday and not is_holiday) or (is_saturday and not is_holiday): 
                    required_di = 1
                    if available_di_vars:
                        effective_required = n_avail_di
                        self._add_shortage_penalty(
                            assigned_vars = assigned_staff_di,
                            effective_required = effective_required,
                            required_count = required_di,
                            day = day,
                            section_name = 'di'
                        )
                
            else:
                if is_monday and not is_holiday:#月曜
                    required_di = 2
                    if available_di_vars:
                        effective_required = n_avail_di
                        self._add_shortage_penalty(
                            assigned_vars = assigned_staff_di,
                            effective_required = effective_required,
                            required_count = required_di,
                            day = day,
                            section_name = 'di'
                        )
                elif (is_tuesday and not is_holiday) or (is_wednesday and not is_holiday) or (is_thursday and not is_holiday) or(is_friday and not is_holiday) or (is_saturday and not is_holiday):#火〜土
                    required_di = 1
                    if available_di_vars:
                        effective_required = n_avail_di
                        self._add_shortage_penalty(
                            assigned_vars = assigned_staff_di,
                            effective_required = effective_required,
                            required_count = required_di,
                            day = day,
                            section_name = 'di'
                        )
                
            """
            調剤室
            - 調剤室は監査者を含めて、月～木が入退院センター担当含めて7名。
            - 含めないと月〜木は6名、金曜は5名、土曜は5名
            - 金曜は隔週で午前7名、午後6名.→なんで？他の配置人数に影響しそう
            - 土曜：調剤室かつ化学療法の両方に対応可能なスタッフから2名(最低1名) + それ以外の調剤室勤務可能スタッフを含めた合計
            - 土曜日の化学療法業務は兼務業務に配置
            - 休み希望の日は配置しない、上で定義済み
            - 日曜祝日は最低4名、2連続の際は7人程度必要
            - 前日が祝日の日曜日：7人
            - 前日が祝日でない日曜日：4人
            - 前日が祝日・または日曜日でない祝日（平日の祝日):4人
            - 年末年始12/30～1/3 は日曜祝日の対象とする
            - GWは祝日として認識される
            - 2日連続祝日（GW）の時のrequiredの4,7の切り替えは、本番経路の_holiday_attendance_targetで実施
            - 兼務業務と比較して午前のみ、午後のみのスタッフが生じる場合には1日の必要人数を+1
            - 化学療法(課長)は平日化学療法、土曜日のみ調剤室配置可能とする
            - 化学療法室&課長&主任以上のスタッフは平日調剤室配置から除外、土曜日のみ配置可能
            - スタッフ条件['日曜出勤']FALSEのスタッフは日曜祝日配置から除外する
            - 出勤希望があれば日曜祝日配置可能とする
            - 火曜日は緩和ケア回診担当者を除く
            """
            if is_year_end_holiday_period:
                required_dispensing = self.get_year_end_dispensing_required(day)
                available_dispensing_vars = section_configs['調剤室_日祝']['available_list']
                n_avail_dispensing = sum(available_dispensing_vars)# CP-SAT式: 実際に配置可能な人数
                if available_dispensing_vars:
                    # 配置可能人数ではなく必要人数(required_dispensing)に頭打ちする
                    min_required_dispensing = self.model.NewIntVar(
                        0, required_dispensing, f'min_required_dispensing_yearend_{day}'
                    )
                    self.model.AddMinEquality(
                        min_required_dispensing,
                        [n_avail_dispensing, required_dispensing]
                    )
                    self._add_shortage_penalty(
                        assigned_vars=assigned_staff_dispensing_nichi,
                        effective_required=min_required_dispensing,
                        required_count=required_dispensing,
                        day=day,
                        section_name='dispensing_nichi',
                    )
            #条件分岐の祝日条件は他の曜日より先に持ってくる(平日でも祝日の可能性あるから)
            #前日が7人配置(required=7)以外の場合
            elif is_holiday and prev_required != 7:
                print(f"prev_required={prev_required},前日の必要配置人数を表示します：{day}")
                available_dispensing_vars= section_configs['調剤室_日祝']['available_list']
                n_avail_dispensing = sum(available_dispensing_vars)# CP-SAT式: 実際に配置可能な人数
                
                required_dispensing = 7
                if available_dispensing_vars:
                    # 配置可能人数ではなく必要人数(required_dispensing)に頭打ちする
                    min_required_dispensing = self.model.NewIntVar(
                        0, required_dispensing, f'min_required_dispensing_holiday_streak_{day}'
                    )
                    self.model.AddMinEquality(
                        min_required_dispensing,
                        [n_avail_dispensing, required_dispensing]
                    )
                    self._add_shortage_penalty(
                        assigned_vars=assigned_staff_dispensing_nichi,
                        effective_required=min_required_dispensing,
                        required_count=required_dispensing,
                        day=day,
                        section_name='dispensing_holiday_streak',
                    )
                prev_required = required_dispensing
            #祝日　前日が7人配置(required= 4の場合
            elif is_holiday and prev_required == 7:
                print(f"prev_required={prev_required},前日の必要配置人数を表示します：{day}")
                available_dispensing_vars= section_configs['調剤室_日祝']['available_list']
                n_avail_dispensing = sum(available_dispensing_vars)# CP-SAT式: 実際に配置可能な人数
                
                required_dispensing = 4
                if available_dispensing_vars:
                    # 配置可能人数ではなく必要人数(required_dispensing)に頭打ちする
                    min_required_dispensing = self.model.NewIntVar(
                        0, required_dispensing, f'min_required_dispensing_holiday_{day}'
                    )
                    self.model.AddMinEquality(
                        min_required_dispensing,
                        [n_avail_dispensing, required_dispensing]
                    )
                    self._add_shortage_penalty(
                        assigned_vars=assigned_staff_dispensing_nichi,
                        effective_required=min_required_dispensing,
                        required_count=required_dispensing,
                        day=day,
                        section_name='dispensing_holiday',
                    )
                prev_required = required_dispensing
            elif (is_monday  or is_wednesday or is_thursday)and not is_holiday:
                available_dispensing_vars= section_configs['調剤室_月木_非祝日']['available_list']
                effective_required = sum(available_dispensing_vars)# CP-SAT式: 実際に配置可能な人数            
                required_dispensing = 6
                
                if available_dispensing_vars:
                    min_required_dispensing = self.model.NewIntVar(
                        0,
                        required_dispensing,
                        f'min_required_dispensing_getsu_{day}'
                    )
                    self.model.AddMinEquality(
                        min_required_dispensing,
                        [effective_required, required_dispensing]
                    )
                    self._add_shortage_penalty(
                        assigned_vars=assigned_staff_dispensing_getsu,
                        effective_required=min_required_dispensing,
                        required_count=required_dispensing,
                        day=day,
                        section_name='dispensing_getsu',
                    )
            elif is_tuesday and not is_holiday:
                available_dispensing_vars= section_configs['調剤室_火_非祝日']['available_list']
                effective_required = sum(available_dispensing_vars)# CP-SAT式: 実際に配置可能な人数
                
                if available_dispensing_vars:
                    required_dispensing = 6
                    min_required_dispensing = self.model.NewIntVar(
                        0,
                        required_dispensing,
                        f'tue_min_required_{day}'
                    )
                    self.model.AddMinEquality(
                        min_required_dispensing,
                        [effective_required, required_dispensing]
                    )
                    self._add_shortage_penalty(
                        assigned_vars=assigned_staff_dispensing_tuesday,
                        effective_required=min_required_dispensing,
                        required_count=required_dispensing,
                        day = day,
                        section_name = 'dispensing_tue'
                    )
            elif is_friday and not is_holiday:
                available_dispensing_vars= section_configs['調剤室_金_非祝日']['available_list']
                effective_required = sum(available_dispensing_vars)# CP-SAT式: 実際に配置可能な人数                
                    
                if is_odd_week:#第1・3週の金曜日　奇数週
                    required_dispensing = 6
                    if available_dispensing_vars:
                        min_required_dispensing = self.model.NewIntVar(
                            0,
                            required_dispensing,
                            f'fri_odd_min_required_{day}',
                        )
                        self.model.AddMinEquality(
                            min_required_dispensing,
                            [effective_required, required_dispensing]
                        )
                        self._add_shortage_penalty(
                            assigned_vars=assigned_staff_dispensing_kin,
                            effective_required=min_required_dispensing,
                            required_count=required_dispensing,
                            day=day,
                            section_name = 'dispensing_13_kin'
                        )
                else:#第2・4週の金曜日 偶数週
                    required_dispensing = 5
                    if available_dispensing_vars:
                        min_required_dispensing = self.model.NewIntVar(
                            0,
                            required_dispensing,
                            f'fri_even_min_required_{day}',
                        )
                        self.model.AddMinEquality(
                            min_required_dispensing,
                            [effective_required, required_dispensing]
                        )
                        self._add_shortage_penalty(
                            assigned_vars=assigned_staff_dispensing_kin,
                            effective_required=min_required_dispensing,
                            required_count=required_dispensing,
                            day=day,
                            section_name = 'dispensing_24_kin'
                        )                                    
            elif is_saturday and not is_holiday:
                #調剤室スタッフより3名配置(化療可能者は除く)
                # 当日の化療・調剤室の両方に配置可能なスタッフを CP-SAT 内で判定する。
                available_dispensing_vars = section_configs['調剤室_土']['available_list']
                effective_required = sum(available_dispensing_vars)#CP-SAT式: 実際に配置可能な人数
                required_dispensing = 3
                if available_dispensing_vars:
                    min_required_dispensing = self.model.NewIntVar(
                        0,required_dispensing,f'min_required_dispensing_saturday_{day}'
                    )
                    self.model.AddMinEquality(
                        min_required_dispensing,
                        [effective_required, required_dispensing]
                    )
                    self._add_shortage_penalty(
                        assigned_vars=assigned_staff_dispensing_saturday,
                        effective_required=min_required_dispensing,
                        required_count=required_dispensing,
                        day=day,
                        section_name='dispensing_saturday',
                    )
                
                
                else:
                    raise ValueError(
                        f"[DEBUG土曜化療エラー] Day{day}:"
                        "化療+調剤室の両対応スタッフが0です。"
                        "土曜化療と監査のハード制約と衝突しやすい状態です。"
                    )
            #日曜 前日が祝日でない場合
            elif is_sunday and not prev_day_is_holiday:
                #配置可能者が3人なら不足1人として扱われる
                #他の配置とは別にAddMinEqualityでの配置可能な人数が足りない場合に不足をペナルティにせず、可能な範囲で規定人数まで配置する。をやめる
                available_dispensing_vars= section_configs['調剤室_日祝']['available_list']
                effective_required = sum(available_dispensing_vars)# CP-SAT式: 実際に配置可能な人数
                required_dispensing = 4
                if available_dispensing_vars:
                    min_required_dispensing = self.model.NewIntVar(
                        0,required_dispensing,
                        f'min_required_dispensing_sunday_{day}'
                    )
                    self._add_shortage_penalty(
                        assigned_vars=assigned_staff_dispensing_nichi,
                        effective_required=required_dispensing,
                        required_count=required_dispensing,
                        day=day,
                        section_name='dispensing_sunday',
                    )
                # 翌日の休日判定に使う値は実際にこの日設定したrequiredに合わせる
                prev_required = required_dispensing
            #日曜　前日が祝日の場合
            elif is_sunday and prev_day_is_holiday:
                #　配置可能人数の最小化はしない
                # required_dispensingは固定で7人とする
                available_dispensing_vars= section_configs['調剤室_日祝']['available_list']
                n_avail_dispensing = sum(available_dispensing_vars)# CP-SAT式: 実際に配置可能な人数
                required_dispensing = 7
                if available_dispensing_vars:
                    # 配置可能人数ではなく必要人数(required_dispensing)に頭打ちする
                    min_required_dispensing = self.model.NewIntVar(
                        0, required_dispensing, f'min_required_dispensing_sunday_holiday_{day}'
                    )
                    self._add_shortage_penalty(
                        assigned_vars=assigned_staff_dispensing_nichi,
                        effective_required=required_dispensing,
                        required_count=required_dispensing,
                        day=day,
                        section_name='dispensing_sunday_holiday',
                    )
                prev_required = 7
            """
            入退院センター 
            - 月〜土は1名
            - 休み希望の日は配置しない、上で定義済み
            - 配置可能なスタッフがいない場合は0人でも許容
            """
            available_nyutain_vars = section_configs['入退院センター']['available_list']
            n_avail_nyutain = sum(available_nyutain_vars)  # CP-SAT式: 実際に配置可能な人数
            if not is_sunday and not is_holiday and not is_year_end_holiday_period:
                required_nyutain = 1
                effective_required = n_avail_nyutain
                self._add_shortage_penalty(
                    assigned_vars=assigned_staff_nyutain,
                    effective_required=required_nyutain,
                    required_count=required_nyutain,
                    day=day,
                    section_name='nyutain',
                )
            
            """
            医療安全・感染管理
            - 月〜土に1日1人（配置可能なスタッフがいる場合）
            - 当直明けの日は配置しない
            - 休み希望の日は配置しない,上で定義済み
            - 対応可能スタッフ: スタッフ0（専属）、Floor==10（部長）
            - 配置可能なスタッフがいない場合は0人でも許容
            - 日曜祝日は0人
            """
            available_infection_vars = section_configs['感染管理']['available_list']
            n_avail_infection = sum(available_infection_vars)  # CP-SAT
            
            #医療安全・感染管理available_var があれば配置可能とする、なければその日の配置人数は0人を許容
            if not is_sunday and not is_holiday and not is_year_end_holiday_period:
                required_infection = 1
                available_list_infection = section_configs['感染管理']['available_list']
                print(f"医療安全・感染管理の配置可能スタッフ数の上限は {len(available_list_infection)} 人です。")
                if available_list_infection:
                    self._add_shortage_penalty(
                        assigned_vars=assigned_staff_infection,
                        effective_required=n_avail_infection,
                        required_count=required_infection,
                        day=day,
                        section_name='infection',
                    )
                    # 配置可能者が0人の場合は0人配置を許容（ハード制約なし）
                else:
                    print(f"警告: Day {day}の感染管理に対応可能なスタッフが登録されていません。")
            
            """
            課長
            - 月〜土に1日1人（配置可能なスタッフがいる場合）
            - 当直明けの日は配置しない
            - 休み希望の日は配置しない,上で定義済み
            - 対応可能スタッフ: Floor|Floor2|Floor3==課長
            """
            available_kacho_vars = section_configs['課長']['available_list']
            if not is_sunday and not is_holiday and not is_year_end_holiday_period:
                if available_kacho_vars:
                    kacho_available = self.model.NewBoolVar(f'kacho_available_{day}')
                    self.model.AddMaxEquality(kacho_available, available_kacho_vars)

                    unassigned_penalty = self.model.NewBoolVar(f'kacho_unassigned_penalty_{day}')
                    self.model.Add(
                        unassigned_penalty == kacho_available - sum(assigned_staff_sectionManager)
                    )
                    kacho_unassigned_penalties.append(unassigned_penalty)
                else:
                    print(f"警告: Day {day}の課長に対応可能なスタッフが登録されていません。")
            
            
            """
            eligible_sectionsのうち、配置可能としてだけ登録した業務、本来兼務業務の（心不全回診、NST,RI),医薬品安全使用WGは専属業務のシフトに含まれないようにする
            専属業務としては配置しない、兼務業務の方で設定
            eligible_sectionsで配置可能なフロアに判定として兼務業務のセクションIDを追加しているため
            """
            self.model.Add(sum(assigned_staff_shinhuzen) == 0)
            self.model.Add(sum(assigned_staff_nst) == 0)
            self.model.Add(sum(assigned_staff_jishu) == 0)
            self.model.Add(sum(assigned_staff_master) == 0)
            self.model.Add(sum(assigned_staff_ri) == 0)
            self.model.Add(sum(assigned_staff_safetyWG) == 0)
            self.model.Add(sum(assigned_staff_dementia) == 0)
            self.model.Add(sum(assigned_staff_manager) == 0)
            
        # 月内で火曜ポリファ開催を原則1回行う
        if hold_porifa_tuesday_vars:
            any_schedulable_tuesday_porifa = self.model.NewBoolVar('any_schedulable_tuesday_porifa')
            if porifa_tuesday_schedulable_vars:
                self.model.AddMaxEquality(any_schedulable_tuesday_porifa, porifa_tuesday_schedulable_vars)
                # 開催候補日が1日でもある場合は1回開催、候補日がなければ0回
                self.model.Add(sum(hold_porifa_tuesday_vars) == 1).OnlyEnforceIf(any_schedulable_tuesday_porifa)
                self.model.Add(sum(hold_porifa_tuesday_vars) == 0).OnlyEnforceIf(any_schedulable_tuesday_porifa.Not())
            else:
                self.model.Add(sum(hold_porifa_tuesday_vars) == 0)
        else:
            print("火曜ポリファ開催候補がないため、月内必須制約をスキップします。")

        if kacho_unassigned_penalties:
            self.optimizer.register_objective_term(
                "kacho_assignment",
                WEIGHT_KACHO_ASSIGNMENT * sum(kacho_unassigned_penalties),
            )
            
    
            
    def _previous_consecutive_work_days(self, staff):
        """前月末6日間の連続勤務判定と表示用記号を返す。"""
        prev_month = getattr(self.optimizer,'prev_month_shift', None)
        if prev_month is None:
            raise ValueError("前月シフト表が存在しません。")
        keys = prev_month["Name"].map(normalize_staff_name).str.replace(
            r"\(◎のみ\)", "", regex=True
        )
        rows = prev_month.loc[keys == normalize_staff_name(staff)]
        if rows.empty:
            raise ValueError(f"前月シフト表にスタッフ{staff}が存在しません。")
        if len(rows) != 1:
            raise ValueError(f"前月シフト表にスタッフ{staff}が重複しています。")

        def classify(relative_day):
            column = str(relative_day)
            if column not in prev_month.columns:
                raise ValueError(f"前月シフト表に列{column}が存在しません")
            value = rows[column].iloc[0]
            if pd.isna(value):
                return 1, "空欄（出勤）"
            value_text = self.optimizer._normalize_attendance_mark(value)
            if value_text in {"", "◎", "○", "出", "出勤", "勤務", "研", "研修", "学", "学会", "×", "当×"}:
                labels = {"": "空欄（出勤）", "○": "当直明け", "◎": "当直"}
                return 1, labels.get(value_text, value_text)
            value_text = value_text.replace("×", "")
            if value_text in {"0", "休", "休み", "指", "有", "夏", "特", "慶", "育", "産", "欠"}:
                return 0, value_text
            if re.fullmatch(r"(?:AM|PM)(?:指|有|夏|特|慶|出勤|出|外)(?:(?:AM|PM)(?:指|有|夏|特|慶|出勤|出|外))?◎?", value_text):
                periods = re.findall(r"(AM|PM)(指|有|夏|特|慶|出勤|出|外)", value_text)
                if len({period for period, _ in periods}) != len(periods):
                    raise ValueError(f"前月シフトの時間帯が重複しています: {staff}, {column}日, {value_text}")
                if len(periods) == 1 or any(mark in {"出", "出勤", "外"} for _, mark in periods) or "◎" in value_text:
                    return 1, value_text
                return 0, value_text
            if value_text in {"出◎", "出外"}:
                return 1, value_text
            if value_text in {str(section) for section in PRIMARY_SECTIONS if section != 0}:
                return 1, value_text
            if any(name in value_text for section, name in PRIMARY_SECTIONS.items() if section != 0):
                return 1, value_text
            raise ValueError(f"前月シフトの勤務状態を判定できません: {staff}, {column}日, {value_text}")

        return {day: classify(day - 1) for day in range(-5, 1)}

    def _fixed_offrequest_units(self, staff):
        """
        指定休として数えられることが確定している休みの単位数を返す（#314）。

        単位は apply_offrequest_constraints の集計に合わせ、1日=2単位とする。
        - 対象日は _offrequest_count_days（育休・産休の日を除いた当月の日）
        - 全日の確定休みは _fixed_counted_off_days で数える
        - 半日の希望は、任意勤務の対象でない場合に確定する「指」の
          半日分を1単位として加える
        """
        if getattr(self, "_offrequest_excluded_days", None) is None:
            self._offrequest_excluded_days = set()
        if getattr(self, "_fixed_off_days", None) is None:
            self._fixed_off_days = set()
        count_days = self._offrequest_count_days(staff)
        units = 2 * len(self._fixed_counted_off_days(staff, count_days))
        for day in count_days:
            half = self._half_day_hope(staff, day)
            if half is None:
                continue
            optional = getattr(self.optimizer, "optional_half_work", {}).get(
                (staff, day)
            )
            if optional is not None:
                continue
            units += sum(kind == "指" for kind in half[1].values())
        return units

    def _can_break_consecutive_without_counting(self, staff, day):
        """
        その日を休んでも指定休として数えられないかを返す（#314）。

        数えられない日は、指定休の上限を超えずに連勤を切るのに使える。
        次のいずれかに当てはまる日が該当する:
        - 学会・研修・夏休み等の希望日（NON_COUNTED_HOPES）
        - 通常日に配置候補がなく勤務不可となった日
          （_offrequest_excluded_days）
        - 月初日で、前月末に当直をしていた場合の当直明け

        半日の希望がある日は、残り半日の休みが指定休として数えられる
        可能性があるため、保守的に「使えない」側に倒す。
        """
        if self._half_day_hope(staff, day) is not None:
            return False
        hope_value = self._get_hope_value(staff, day, default=7)
        if self._hope_matches(hope_value, self.NON_COUNTED_HOPES):
            return True
        if (staff, day) in getattr(self, "_offrequest_excluded_days", set()):
            return True
        if day == 1 and staff in self.prev_month_oncall_staff_ids:
            return True
        return False

    def add_consecutive_work_constraints(self):
        """希望により確定した場合を除き、出勤・当直明けを連続6日までとする。

        例外として、指定休の確定数がすでに上限に達していて、当直明けでも
        上限を超えずにも連勤を切れない場合は、その窓口をスキップする
        （#314。2026年10月の実データで、この組み合わせが解なしになった）。
        """
        for staff in self.staff.index:
            if 16 in self.eligible_sections.get(staff, []):
                continue
            previous_days = {
                day: active for day, (active, _) in self._previous_consecutive_work_days(staff).items()
            }
            is_on_leave = self._is_enabled_value(
                self._get_staff_column_value(staff, "休職")
            )
            can_request_oncall = not is_on_leave and (
                "当直" not in self.staff.columns
                or self._is_enabled_value(self.staff.loc[staff, "当直"])
            )
            # 指定休の上限に余裕が無いか（#314）。当直ができるスタッフは
            # 当直明けで連勤を切れるため対象にしない。
            offrequest_day = getattr(self, "offrequest_day", None)
            cap_full = (
                offrequest_day is not None
                and not can_request_oncall
                and not is_on_leave
                and self._fixed_offrequest_units(staff)
                >= int(offrequest_day * 2)
            )
            fixed_off_days = getattr(self, "_fixed_off_days", set())

            def must_work(day):
                """その日は休むと指定休の上限を超えるため出勤せざるを得ないか。"""
                if (staff, day) in fixed_off_days:
                    return False
                return not self._can_break_consecutive_without_counting(
                    staff, day
                )
            requests = {}
            forced_active = {}
            current_days = {}
            for day in range(1, self.days + 1):
                hope = self._get_hope_value(staff, day, default=7)
                requests[day] = (
                    not is_on_leave
                    and not self._hope_matches(hope, FORCED_OFF_HOPE_VALUES)
                    and (
                        self._hope_matches(hope, {1, 6, 9, 10, 11})
                        or (can_request_oncall and self._hope_matches(hope, {8}))
                    )
                )
                previous_hope = self._get_hope_value(staff, day - 1, default=7) if day > 1 else None
                recovery = (
                    day == 1 and staff in self.prev_month_oncall_staff_ids
                ) or (
                    day > 1 and can_request_oncall
                    and self._hope_matches(previous_hope, {8})
                    and not self._hope_matches(previous_hope, FORCED_OFF_HOPE_VALUES)
                )
                forced_active[day] = requests[day] or recovery
                active = self.model.NewBoolVar(f"work_or_oncall_recovery_{staff}_{day}")
                self.model.AddMaxEquality(
                    active,
                    [self._get_work_day_var(staff, day),
                    self._get_had_oncall_yesterday_var(staff, day)],
                )
                current_days[day] = active
                window = range(day - 6, day + 1)
                if (
                    any(requests[d] for d in window if d >= 1)
                    and all(
                        previous_days[d] if d <= 0 else forced_active[d]
                        for d in window
                    )
                ):
                    start_date = self._get_date(day) - datetime.timedelta(days=6)
                    print(
                        f"⚠️ {staff}: {start_date}〜{self._get_date(day)}は"
                        "希望により連続勤務が確定するため、連続勤務制約をスキップ"
                    )
                    continue
                if cap_full and all(
                    previous_days[d] if d <= 0 else must_work(d)
                    for d in window
                ):
                    start_date = self._get_date(day) - datetime.timedelta(days=6)
                    print(
                        f"⚠️ {staff}: {start_date}〜{self._get_date(day)}は"
                        "指定休の上限に余裕がなく連続勤務を切れないため、"
                        "連続勤務制約をスキップ"
                    )
                    continue
                self.model.Add(
                    sum(previous_days[d] if d <= 0 else current_days[d] for d in window)
                    <= 6
                )

    def _is_fixed_off_window(self, staff, window_days):
        """
        窓内の今月分の全日が勤務不可確定かを返す。
        勤務不可の例：
        - 休職中
        - 前月のオンコール
        - 今月の勤務不可が確定している日
        """
        fixed = getattr(self, '_fixed_off_days', set())
        prev_oncall = getattr(self, 'prev_month_oncall_staff_ids', set())
        current_days = [d for d in window_days if d >= 1]
        if not current_days:
            return False

        def is_fixed(d):
            if (staff, d) in fixed:
                return True
            if d == 1 and staff in prev_oncall:
                return True
            return self.optimizer.get_primary_work_var(staff, d) is None

        return all(is_fixed(d) for d in current_days)

    def add_consecutive_day_off_constraints(self)    :
        """
        4日以上の連続した休みを制限する(ハード制約)
        希望の休暇は制約の対象外（有・夏・希望の指・育・産・慶・特）
        休職中スタッフは制約の対象外
        勤務不可が確定している日は制約の対象外
        4日間のウィンドウが勤務不可確定の場合は制約の対象外とする
        ウィンドウ開始日前日に当直があれば、そのウィンドウは制約の対象外
        12/30〜1/3の年末年始期間内に収まる4日間のウィンドウは対象外
        日曜・祝日だけで構成される4日間のウィンドウは対象外
        """
        prev_month = getattr(self.optimizer, 'prev_month_shift', None)
        prev_rows = None
        #Name列のクリーニング処理
        if prev_month is not None:
            prev_rows = prev_month.copy()
            prev_rows["_key"] = prev_rows["Name"].map(normalize_staff_name)
            prev_rows["_key"] = prev_rows["_key"].replace(
                r"\(◎のみ\)", "",
                regex=True,
            )
        #前月希望（任意入力）があれば、スタッフ名のキーを前月シフトと同じ形に整える
        prev_hope = getattr(self.optimizer, 'prev_month_hope', None)
        prev_hope_rows = None
        if prev_hope is not None:
            prev_hope_rows = prev_hope.copy()
            prev_hope_rows["_key"] = prev_hope_rows["Name"].map(normalize_staff_name)
            prev_hope_rows["_key"] = prev_hope_rows["_key"].replace(
                r"\(◎のみ\)", "",
                regex=True,
            )
        def prev_month_hope_off_requested(staff,relative_day):
            """
            前月希望でその日に休み希望（指定休・有給・夏休等）を出していたかを返す（#157）。
            前月希望データがない・スタッフや列が見つからない場合はNoneを返し、
            呼び出し側で従来の記号判定にフォールバックする。
            """
            if prev_hope_rows is None:
                return None
            rows = prev_hope_rows.loc[prev_hope_rows["_key"] == normalize_staff_name(staff)]
            if rows.empty:
                return None
            column = str(relative_day)
            if column not in prev_hope_rows.columns:
                return None
            value = rows[column].values[0]
            if pd.isna(value):
                return None
            return self._hope_matches(value, FORCED_OFF_HOPE_VALUES)
        #希望にて除外する休み名称
        hope_off_texts = {"指","有","夏","特","慶","育","産"}
        def is_prev_month_day_off(staff,relative_day,check_sections):
            """
            前月の休みを判定
            希望休はカウントしない
            休みを＋１としてカウントする
            """
            if prev_rows is None:
                raise ValueError(
                    f"前月シフト表が未指定のため、{staff}の月初の連続休暇制約を判定できません。"
                )

            rows = prev_rows.loc[prev_rows["_key"] == normalize_staff_name(staff)]
            if rows.empty:
                raise ValueError(f"{staff}は前月シフト表に存在しません")

            #前月シフトcolumn は-1,-2,-3..に変換すみ
            #relative_dayが-2の場合、前月のmaxday-1を参照する
            column = str(relative_day)
            if column not in prev_rows.columns:
                raise ValueError(f"前月シフト表に列{column}が存在しません")

            value = rows[column].values[0]
            if pd.isna(value):
                return 0
            
            value_text = str(value).strip()#該当セルの値を文字列として取得
            
            # 前月CSVは「1」「4」「17」のような section ID、
            # または section 名を含む文字列として保存されている。
            
            #「指」は希望で取った指定休と割り当ての指定休の両方があり得る（#157）
            #前月希望データがあれば希望の有無で区別し、割り当ての指定休なら休みとして数える
            if value_text == "指":
                off_requested = prev_month_hope_off_requested(staff, relative_day)
                if off_requested is None:
                    return 0
                return 0 if off_requested else 1

            #希望休の場合カウントしない
            if value_text in hope_off_texts:
                return 0
            
            #勤務セクションIDは出勤のため加算しない
            for section in check_sections:
                if value_text == str(section):
                    return 0

            #休み("0"・"休み")のみ休みとしてカウントする
            return 1 if value_text in {"0", "休み"} else 0
        
        # 前月の指定日が当直かどうかを返す
        def is_prev_month_oncall_day(staff, relative_day):
            """指定した前月日について、当直なら1、それ以外は0を返す。"""
            if prev_rows is None:
                raise ValueError(
                    f"前月シフト表が未指定のため、{staff}の月初の連続休暇制約を判定できません。"
                )

            rows = prev_rows.loc[prev_rows["_key"] == normalize_staff_name(staff)]
            if rows.empty:
                raise ValueError(f"{staff}は前月シフト表に存在しません")

            column = str(relative_day)
            if column not in prev_rows.columns:
                raise ValueError(f"前月シフト表に列{column}が存在しません")

            value = rows[column].values[0]
            if pd.isna(value):
                return 0

            return int(is_oncall_mark(value))

        #制限する休暇のウィンドウサイズを設定
        window_size = 4
        
        #前月シフトを含む4日以上の連続休暇（希望休を除く）を制限するハード制約
        for staff in self.staff.index:
            # 休職中のスタッフは制約の対象外
            if self._is_enabled_value(
                self._get_staff_column_value(staff, '休職')
            ):
                continue
            check_sections = sorted(set(self.eligible_sections.get(staff,[])))
            work_sections = [section for section in check_sections if not section in {0}]#0以外を勤務セクションとして登録する
            
            for end_day in range(1,self.days +1):
                #4日以上の連続非出勤をチェック
                window_start = end_day - window_size + 1
                window_days = range(window_start,end_day + 1)
                
                #窓内に希望休があれば制約しない
                #希望の指（14）で構成された4日以上の休みも許容する
                #（2026-12-01決定、#223）。学会、研修も対象
                NON_COUNTED_HOPES = FORCED_OFF_HOPE_VALUES | {6, 11}
                if any(
                    d >=1 and self._hope_matches(
                        self._get_hope_value(staff,d,default = 7),
                        NON_COUNTED_HOPES,
                    )
                    for d in window_days
                ):
                    continue
                
                # 前月の休み内〜今月のウィンドウ内に希望休が含まれている場合は制約しない
                if any(
                    d < 1 and self._hope_matches(
                        self._get_hope_value(staff,d,default = 7),
                        NON_COUNTED_HOPES,
                    )
                    for d in window_days
                ):
                    continue

                dates = [
                    datetime.date(self.year, self.month, 1)
                    + datetime.timedelta(days=d - 1)
                    for d in window_days
                ]
                #年末年始（12/30〜1/3）にかかる窓は連続休暇制約の対象外（#123）
                #前月から続く窓や、年末年始を一部だけ含む窓も対象外とする
                if any(
                    self._is_year_end_holiday_date(date)
                    for date in dates
                ):
                    continue
                if all(
                    date.weekday() == 6 or date in self.holiday_dates
                    or jpholiday.is_holiday(date)
                    for date in dates
                ):
                    continue
                
                previous_off_count = 0
                day_off_vars=[]

                #勤務不可が確定している日だけで窓が埋まる場合は充足不能になるため対象外
                if self._is_fixed_off_window(staff, window_days):
                    print(
                        f"⚠️ {staff}: {window_days[0]}〜{window_days[-1]}日は"
                        "勤務不可が確定しているため連続休暇制約をスキップ"
                    )
                    continue
                
                for d in window_days:
                    if d>=1:
                        day_off_vars.append(self._get_dayoff_var(staff, d))
                    else:
                        # day=0が前月末日(列"-1"),day = -1は列"-2"に対応
                        previous_off_count += is_prev_month_day_off(staff,d-1,work_sections)
                off_count = previous_off_count + sum(day_off_vars)
                if window_start >= 1:
                    # ウィンドウ開始日の前日に当直があれば、この窓の非出勤は許容する
                    oncall_before_window = self._get_had_oncall_yesterday_var(
                        staff, window_start
                    )
                    self.model.Add(
                        off_count <= window_size - 1
                    ).OnlyEnforceIf(oncall_before_window.Not())
                else:
                    # 月初より前に始まる窓は、previous_shiftから参照する
                    # 前月列は当月の相対日より1小さいため、開始日前日はwindow_start - 2列
                    if is_prev_month_oncall_day(staff, window_start - 2):
                        continue
                    self.model.Add(off_count <= window_size - 1)
                
                    
    # 日曜・祝日の回数制限で「本人の希望で出た日」として数えない希望値（出・AM出・PM出）
    SUNDAY_HOLIDAY_EXEMPT_HOPES = {1, 9, 10}

    def _is_sunday_holiday_target_day(self, day):
        """日曜・祝日の回数制限の対象日かどうか（日曜・祝日・年末年始）。"""
        return (
            self._get_weekday(day) == 6
            or self._is_holiday(day)
            or self._is_year_end_holiday_date(self._get_date(day))
        )

    def _sunday_holiday_countable_day(self, staff, day):
        """そのスタッフにとって、その日が回数に数える対象日か。

        対象日であり、終日休みの希望・当直明け希望がなく、
        出勤希望（数えない日）でもない日を数える対象とする。
        """
        if not self._is_sunday_holiday_target_day(day):
            return False
        hope_value = self._get_hope_value(staff, day)
        if self._is_full_day_off_hope(hope_value):
            return False
        if self._hope_matches(hope_value, {16}):
            return False
        if self._hope_matches(hope_value, self.SUNDAY_HOLIDAY_EXEMPT_HOPES):
            return False
        return True

    def _is_on_leave_of_absence(self, staff):
        """スタッフ条件の「休職」が有効か。"""
        if '休職' not in self.staff.columns:
            return False
        value = self.staff.at[staff, '休職']
        return str(value).strip().lower() in {'true', '1', '1.0'}

    def _sunday_holiday_population(self):
        """均一化の対象スタッフと、その人の数える対象日の一覧を返す。

        戻り値: (対象日リスト, {スタッフ: [数える対象日]})
        外来スタッフ・休職中・数える対象日が1日もないスタッフは含めない。
        """
        eligible_sections = getattr(self, 'eligible_sections', None)
        if eligible_sections is None:
            eligible_sections = getattr(self, 'get_eligible_sections', {})
        # 回数を数えるのは作成する月の中だけとする。12月作成時は
        # 翌1月1〜3日も作成期間に含まれるが、ここでは数えない
        # （1月1〜3日は1月作成時に1月分として数える）
        days_in_month = calendar.monthrange(self.year, self.month)[1]
        target_days = [
            day for day in range(1, self.days + 1)
            if day <= days_in_month
            and self._is_sunday_holiday_target_day(day)
        ]
        population = {}
        for staff in self.staff.index:
            if 16 in eligible_sections.get(staff, []):
                continue
            if self._is_on_leave_of_absence(staff):
                continue
            countable_days = [
                day for day in target_days
                if self._sunday_holiday_countable_day(staff, day)
            ]
            if not countable_days:
                continue
            population[staff] = countable_days
        return target_days, population

    def add_sunday_holiday_work_constraints(self):
        """
        日曜・祝日の出勤（当直を含む）の回数を均一化する（#174、方針転換）
        - 対象日は日曜・国民の祝日・年末年始（12/30・12/31・1/1・1/2・1/3）
        - ただし数えるのは作成する月の中だけ。12月作成時の作成期間には
          翌1月1〜3日も含まれるが、その分は数えない（1月分として数える）
        - 出勤と当直のどちらかがある日を1回と数える
        - 本人が出勤希望（出・AM出・PM出）を出した日は数えない
        - 外来スタッフ（担当業務16）は対象外。本ツールでは全日出勤扱いで
          回数を数える意味がないため（当直は外来向けの月1回制限で別途管理）
        - 均一化の対象は、数える対象日が月内に1日以上あるスタッフ
          （休職中、および希望ですべての対象日が数えられないスタッフは除く）
        - ソフト制約：まだ k-1 回入っていない人が残っている状態で誰かが
          k 回目に入ると、残っている人数分のペナルティ
          （WEIGHT_SUNDAY_HOLIDAY_EXCESS × 人数）を付ける。
          全員が k-1 回入っていれば k 回目はペナルティなしで認める。
          ハード方式は12月の実データで解なしになったため採らない
          （2026-11-21 決定）
        """
        target_days, population = self._sunday_holiday_population()
        counts = {}
        for staff, countable_days in population.items():
            duty_vars = []
            for day in countable_days:
                work_var = self._get_work_day_var(staff, day)
                oncall_var = self._get_oncall_day_var(staff, day)
                if oncall_var is None:
                    duty_vars.append(work_var)
                    continue
                duty_var = self.model.NewBoolVar(
                    f'sunday_holiday_duty_{staff}_{day}'
                )
                self.model.AddMaxEquality(duty_var, [work_var, oncall_var])
                duty_vars.append(duty_var)
            #日曜祝日勤務（当直含む）をカウントする変数を作成
            sunday_holiday_work_count = self.model.NewIntVar(0, self.days, f'sunday_holiday_work_count_{staff}')
            self.model.Add(
                sunday_holiday_work_count == sum(duty_vars)
            )
            counts[staff] = sunday_holiday_work_count
        # レポート出力時の突き合わせ用にカウント変数を保持する
        self._sunday_holiday_count_vars = counts
        # 回数の段階（k回以上入っているか）を表す変数を作り、
        # 「まだ k-1 回入っていない人がいるのに k 回目に入る」組み合わせ
        # ごとにペナルティ変数を付ける。未使用の人が多いほど重くなる
        penalties = []
        max_level = len(target_days)
        if len(counts) > 1 and max_level >= 2:
            levels = {}
            for staff, count_var in counts.items():
                for k in range(1, max_level + 1):
                    level_var = self.model.NewBoolVar(
                        f'sunday_holiday_ge{k}_{staff}'
                    )
                    self.model.Add(count_var >= k).OnlyEnforceIf(level_var)
                    self.model.Add(count_var <= k - 1).OnlyEnforceIf(
                        level_var.Not()
                    )
                    levels[(staff, k)] = level_var
            staff_list = list(counts)
            for k in range(2, max_level + 1):
                for staff in staff_list:
                    for other in staff_list:
                        if other == staff:
                            continue
                        ahead_var = self.model.NewBoolVar(
                            f'sunday_holiday_ahead_{staff}_{other}_{k}'
                        )
                        self.model.Add(
                            ahead_var
                            >= levels[(staff, k)] - levels[(other, k - 1)]
                        )
                        penalties.append(ahead_var)
        return penalties

    def add_sunday_holiday_manager_limit(self):
        """日曜・祝日の主任は、希望者を除き1名までとする（#351）。

        - 対象日は日曜・国民の祝日・年末年始（12/30・12/31・
          1/1・1/2・1/3）。出勤人数の目標と同じ扱いにそろえる
        - 数えるのは主任以上=True のスタッフのうち、その日に
          出勤希望（出・AM出・PM出）も当直希望（◎）も出して
          いない人。希望を出した主任はカウントから除く
        - 出勤と当直のどちらかがある日を1名と数える。希望なしで
          当直に割り当てられた主任も数に入れる
        - 外来スタッフ（担当業務16）は対象外。本ツールでは全日
          出勤扱いのため
        - 12月からの引き継ぎで固定された勤務は決定済みのため
          カウントから除く（#326）
        - ハード制約。実データで厳しすぎる場合はソフト制約＋
          レポート記載へ変更する（2026-12-15 決定）
        """
        # 希望として数える値: 出(1)・当直(8)・AM出(9)・PM出(10)
        request_hopes = {1, 8, 9, 10}
        carryover = self._get_carryover_fixed_attendance()
        for day in range(1, self.days + 1):
            is_sunday_or_holiday = (
                self._get_weekday(day) == 6
                or self._is_holiday(day)
                or self._is_year_end_holiday_date(self._get_date(day))
            )
            if not is_sunday_or_holiday:
                continue
            counted_vars = []
            for staff in self.staff.index:
                if not self._is_enabled_value(
                    self._get_staff_column_value(staff, '主任以上')
                ):
                    continue
                if 16 in self.eligible_sections.get(staff, []):
                    continue
                if (staff, day) in carryover:
                    continue
                hope_value = self._get_hope_value(staff, day, default=7)
                if self._hope_matches(hope_value, request_hopes):
                    continue
                work_var = self._get_work_day_var(staff, day)
                oncall_var = self._get_oncall_day_var(staff, day)
                if oncall_var is None:
                    counted_vars.append(work_var)
                    continue
                duty_var = self.model.NewBoolVar(
                    f'sunday_holiday_manager_duty_{staff}_{day}'
                )
                self.model.AddMaxEquality(
                    duty_var, [work_var, oncall_var]
                )
                counted_vars.append(duty_var)
            if len(counted_vars) > 1:
                self.model.Add(sum(counted_vars) <= 1)

    def write_sunday_holiday_report(self, solver, output_path):
        """最適化結果を日曜・祝日の均一化ルールと突き合わせて検証し、
        テキストレポートを出力する。

        解の値（出勤・当直の変数）から回数を独立に数え直し、モデル内の
        カウント変数と一致するかも確認する。
        - 2回以上入ったスタッフ（他の制約との兼ね合いで均一化の
          ペナルティを受け入れた結果）と、その日・内訳
        - 1回も入らなかったスタッフ
        を記載する。
        """
        from pathlib import Path

        target_days, population = self._sunday_holiday_population()
        count_vars = getattr(self, '_sunday_holiday_count_vars', {})
        results = {}
        mismatches = []
        for staff, countable_days in population.items():
            details = []
            for day in countable_days:
                work_var = self._get_work_day_var(staff, day)
                oncall_var = self._get_oncall_day_var(staff, day)
                worked = solver.Value(work_var) == 1
                oncall = oncall_var is not None and solver.Value(oncall_var) == 1
                if worked and oncall:
                    details.append(f'{day}日（出勤＋当直）')
                elif worked:
                    details.append(f'{day}日（出勤）')
                elif oncall:
                    details.append(f'{day}日（当直）')
            results[staff] = details
            count_var = count_vars.get(staff)
            if count_var is not None and solver.Value(count_var) != len(details):
                mismatches.append(staff)

        over = sorted(
            ((staff, d) for staff, d in results.items() if len(d) >= 2),
            key=lambda item: (-len(item[1]), item[0]),
        )
        zero = sorted(staff for staff, d in results.items() if len(d) == 0)
        distribution = {}
        for details in results.values():
            distribution[len(details)] = distribution.get(len(details), 0) + 1

        year = getattr(self, 'year', getattr(self.optimizer, 'year', ''))
        month = getattr(self, 'month', getattr(self.optimizer, 'month', ''))
        lines = [
            f'日曜・祝日出勤レポート（{year}年{month}月）',
            '対象日: ' + '、'.join(f'{day}日' for day in target_days),
            '数え方: 出勤と当直のどちらかがある日を1回。本人が出勤希望'
            '（出・AM出・PM出）を出した日は数えない。'
            '外来スタッフ・休職中・対象日が全て希望で塞がっている'
            'スタッフは対象外。',
            f'対象スタッフ: {len(results)}名',
            '回数の分布: ' + '、'.join(
                f'{count}回 {num}名'
                for count, num in sorted(distribution.items())
            ),
            '',
            '■ 2回以上入ったスタッフ'
            '（他の制約との兼ね合いで、均一化のペナルティを受け入れた結果）',
        ]
        if over:
            for staff, details in over:
                lines.append(
                    f'{staff}: {len(details)}回（' + '、'.join(details) + '）'
                )
        else:
            lines.append('該当なし')
        lines += ['', '■ 1回も入らなかったスタッフ']
        if zero:
            lines.append('、'.join(zero) + f'（{len(zero)}名）')
        else:
            lines.append('該当なし')
        lines += ['', '■ 検証']
        if mismatches:
            lines.append(
                'モデル内のカウントと再集計が一致しないスタッフ: '
                + '、'.join(mismatches)
            )
        else:
            lines.append(
                '解の値から数え直した回数は、モデル内のカウントと'
                '全員分一致しました。'
            )
        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
        return path

    def add_primary_section_fairness_penalties(self):
        """
        Floor担当者間で配置の偏りを減らす
        - Floor列の主所属に対応するスタッフ間で計算する。
        - Floor2とFloor3は無視する
        - 外来スタッフは対象外（本ツールでは全て出勤として扱うため）
        """
        penalties = []
        floor_to_section = {
            FLOOR_MAPPING[floor_name]: section
            for floor_name, section in {
                '1-2': 4,
                'DI': 8,
                '3': 5,
                '4': 6,
                '5': 7,
                '化療': 9,
                '調剤': 1,
                '部長': 26,
                '入退院センター': 3,
                'RI': 22,
                '課長': 25,
                '医療安全・感染管理': 14,
            }.items()
        }

        fairness_sections = [
            section for section in self.primary_sections
            if section != 17 and section in floor_to_section.values()
        ]

        for section in fairness_sections:
            floor = next(
                floor for floor, mapped_section in floor_to_section.items()
                if mapped_section == section
            )
            fairness_staff = [
                staff for staff in self.staff.index
                if self.staff.loc[staff, 'Floor'] == floor
            ]
            if len(fairness_staff) <= 1:
                continue

            section_counts = []
            for staff in fairness_staff:
                count_var = self.model.NewIntVar(
                    0,
                    self.days,
                    f'primary_section_count_{section}_{staff}',
                )
                self.model.Add(
                    count_var == sum(
                        self.optimizer.get_primary_work_var(staff, day)
                        for day in range(1, self.days + 1)
                    )
                )
                section_counts.append(count_var)

            max_count = self.model.NewIntVar(
                0,
                self.days,
                f'primary_section_max_{section}',
            )
            min_count = self.model.NewIntVar(
                0,
                self.days,
                f'primary_section_min_{section}',
            )
            spread = self.model.NewIntVar(
                0,
                self.days,
                f'primary_section_spread_{section}',
            )

            self.model.AddMaxEquality(max_count, section_counts)
            self.model.AddMinEquality(min_count, section_counts)
            self.model.Add(spread == max_count - min_count)
            penalties.append(spread)
        
    
        print(f"専属業務の公平性ペナルティ変数: {len(penalties)}個作成")
        return penalties

    
    def _build_max_consecutive_streak_var(self, staff, indicator_getter, prefix):
        streak_vars = []
        prev_streak = None

        for day in range(1, self.days + 1):
            indicator = indicator_getter(day)
            streak = self.model.NewIntVar(0, self.days, f'{prefix}_streak_{staff}_{day}')

            if day == 1:
                self.model.Add(streak == 1).OnlyEnforceIf(indicator)
                self.model.Add(streak == 0).OnlyEnforceIf(indicator.Not())
            else:
                self.model.Add(streak == prev_streak + 1).OnlyEnforceIf(indicator)
                self.model.Add(streak == 0).OnlyEnforceIf(indicator.Not())

            streak_vars.append(streak)
            prev_streak = streak

        max_streak = self.model.NewIntVar(0, self.days, f'{prefix}_max_{staff}')
        self.model.AddMaxEquality(max_streak, streak_vars)
        return max_streak

    def _get_staff_max_consecutive_work_var(self, staff):
        """スタッフの最大連勤日数を表す変数を取得または作成する。"""
        if staff in self._staff_max_consecutive_work_vars:
            return self._staff_max_consecutive_work_vars[staff]
        # 最大連続日勤の変数を作成
        max_streak = self._build_max_consecutive_streak_var(
            staff=staff,
            indicator_getter=lambda day: self._get_work_day_var(staff, day),
            prefix='work',
        )
        #作成した変数を保存
        self._staff_max_consecutive_work_vars[staff] = max_streak
        return max_streak

    def _get_staff_max_consecutive_off_var(self, staff):
        """スタッフの最大連休日数を表す変数を取得または作成する。"""
        if staff in self._staff_max_consecutive_off_vars:
            return self._staff_max_consecutive_off_vars[staff]
        # 最大連休日数を表す変数を作成
        max_streak = self._build_max_consecutive_streak_var(
            staff=staff,
            indicator_getter=lambda day: self._get_work_day_var(staff, day).Not(),
            prefix='off',
        )
        # 作成した変数を保存
        self._staff_max_consecutive_off_vars[staff] = max_streak
        return max_streak

    def add_consecutive_streak_fairness_penalties(
        self,
        work_tolerance=CONSECUTIVE_WORK_FAIRNESS_TOLERANCE,
        off_tolerance=CONSECUTIVE_OFF_FAIRNESS_TOLERANCE,
    ):
        """
        同一セクション担当可能者間の連勤・連休偏りを抑える。
        「Floor」列対象スタッフ間で公平性を計算
        [Floor2]と[floor3]は対象外
        外来スタッフ（外来セクション16を担当可能な者）は対象外
        （本ツールでは全て出勤として扱うため、混ざると偏り計算が歪む）
        """
        work_penalties = []
        off_penalties = []
        fairness_sections = [
            section for section in self.primary_sections
            if section not in (0, 17)
        ]
        # 各セクションごとに連勤・連休の公平性を計算
        for section in fairness_sections:
            eligible_staff = [
                staff for staff in self.staff.index
                if section in self.eligible_sections.get(staff, [])
                and 16 not in self.eligible_sections.get(staff, [])
            ]
            if len(eligible_staff) <= 1:
                continue
            # 各スタッフの最大連勤・連休日数を取得
            max_work_by_staff = [
                self._get_staff_max_consecutive_work_var(staff)
                for staff in eligible_staff
            ]
            max_off_by_staff = [
                self._get_staff_max_consecutive_off_var(staff)
                for staff in eligible_staff
            ]

            # セクション内の最大連勤・連休の差を表す変数を作成
            section_work_max = self.model.NewIntVar(0, self.days, f'section_work_max_{section}')
            section_work_min = self.model.NewIntVar(0, self.days, f'section_work_min_{section}')
            section_work_spread = self.model.NewIntVar(0, self.days, f'section_work_spread_{section}')
            section_work_excess = self.model.NewIntVar(0, self.days, f'section_work_excess_{section}')

            # 最大連勤・連休の差を計算してペナルティを追加
            self.model.AddMaxEquality(section_work_max, max_work_by_staff)
            self.model.AddMinEquality(section_work_min, max_work_by_staff)
            self.model.Add(section_work_spread == section_work_max - section_work_min)
            self.model.Add(section_work_excess >= section_work_spread - work_tolerance)
            self.model.Add(section_work_excess >= 0)
            work_penalties.append(section_work_excess)

            # セクション内の最大連休の差を表す変数を作成
            section_off_max = self.model.NewIntVar(0, self.days, f'section_off_max_{section}')
            section_off_min = self.model.NewIntVar(0, self.days, f'section_off_min_{section}')
            section_off_spread = self.model.NewIntVar(0, self.days, f'section_off_spread_{section}')
            section_off_excess = self.model.NewIntVar(0, self.days, f'section_off_excess_{section}')

            # 最大連休の差を計算してペナルティを追加
            self.model.AddMaxEquality(section_off_max, max_off_by_staff)
            self.model.AddMinEquality(section_off_min, max_off_by_staff)
            self.model.Add(section_off_spread == section_off_max - section_off_min)
            self.model.Add(section_off_excess >= section_off_spread - off_tolerance)
            self.model.Add(section_off_excess >= 0)
            off_penalties.append(section_off_excess)

        print(f"連勤公平性ペナルティ変数: {len(work_penalties)}個作成")
        print(f"連休公平性ペナルティ変数: {len(off_penalties)}個作成")
        return work_penalties, off_penalties

    def add_porifa_pair_penalties(self):
        """
        金曜ポリファ（第W週）と火曜ポリファ（第W+1週）の連続週ペア開催を推奨するソフト制約。
        火曜・金曜ともに開催されるが、連続週ペアになっていない場合にペナルティを加算する。
        ペアの判定は作成する月の中だけで行う。12月作成時は作成期間に
        翌1月1〜3日も含まれるが、その金曜・火曜は対象にしない。
        """
        days_in_month = calendar.monthrange(self.year, self.month)[1]
        fri_vars = {
            day: var
            for day, var in self.optimizer.porifa_friday_vars.items()
            if day <= days_in_month
        }
        tue_vars = {
            day: var
            for day, var in self.optimizer.porifa_tuesday_vars.items()
            if day <= days_in_month
        }
        if not fri_vars or not tue_vars:
            return []

        pair_vars = []
        for fri_day, fri_hold in fri_vars.items():
            fri_week = (fri_day - 1) // 7 + 1
            for tue_day, tue_hold in tue_vars.items():
                tue_week = (tue_day - 1) // 7 + 1
                # 第W週金曜 と 第W+1週火曜 のペア
                if tue_week == fri_week + 1 and 0 < tue_day - fri_day <= 7:
                    is_pair = self.model.NewBoolVar(f'porifa_pair_fri_{fri_day}_tue_{tue_day}')
                    self.model.AddMinEquality(is_pair, [fri_hold, tue_hold])
                    pair_vars.append(is_pair)

        if not pair_vars:
            return []

        # ペアが成立しているかを判定
        any_pair_held = self.model.NewBoolVar('porifa_consecutive_pair_held')
        self.model.AddMaxEquality(any_pair_held, pair_vars)

        # 火曜・金曜それぞれで開催されるか
        any_fri = self.model.NewBoolVar('any_porifa_friday_held')
        self.model.AddMaxEquality(any_fri, list(fri_vars.values()))
        any_tue = self.model.NewBoolVar('any_porifa_tuesday_held')
        self.model.AddMaxEquality(any_tue, list(tue_vars.values()))

        # 両方開催されているのにペアになっていない場合にペナルティ
        both_held = self.model.NewBoolVar('both_porifa_held')
        self.model.AddMinEquality(both_held, [any_fri, any_tue])

        unpaired_penalty = self.model.NewBoolVar('penalty_porifa_not_paired')
        self.model.Add(unpaired_penalty == 1).OnlyEnforceIf([both_held, any_pair_held.Not()])
        self.model.Add(unpaired_penalty == 0).OnlyEnforceIf(both_held.Not())
        self.model.Add(unpaired_penalty == 0).OnlyEnforceIf(any_pair_held)

        return [unpaired_penalty]

    def _meeting_attendance_penalties(self):
        """
        会議出席に関するペナルティを計算
        - 外来を除く
        - 主任以上のスタッフが対象
        - 対象の会議：
        - 第二金曜日の会議ペナルティ（臨床薬剤課会議）、第三金曜日の医療安全ワーキング会議ペナルティ
        - 薬審
        """
        mondays = [day for day in range(1, self.days + 1) if self._get_weekday(day) == 0]
        fridays = [day for day in range(1, self.days + 1) if self._get_weekday(day) == 4]
        thursdays = [day for day in range(1, self.days + 1) if self._get_weekday(day) == 3]
        penalties = []
        for staff in self.staff.index:
            if not self._is_enabled_value(self._get_staff_column_value(staff, "主任以上")):
                continue
            floors = {
                self._get_staff_column_value(staff, column)
                for column in ("Floor", "Floor2", "Floor3")
            }
            events = []
            
            if 9 not in floors:
                events.extend(
                    (day, WEIGHT_FIXED_MANAGER_MEETING)
                    for index, day in enumerate(mondays)
                    if index % 2 == 0 and not self._is_holiday(day)
                )
                
            # 第2金曜日の会議ペナルティを追加
            if len(fridays) >= 2 and 13 in floors and 2 in floors:
                events.append((fridays[1], WEIGHT_SECOND_FRIDAY_CONFERENCE))
            floor = self._get_staff_column_value(staff, "Floor")
            floor_to_section = {1: 4, 2: 8, 3: 5, 4: 6, 5: 7, 11: 3, 12: 22, 13: 25, 14: 14}
            section = floor_to_section.get(floor) if pd.notna(floor) else None
            if len(fridays) >= 3 and section in self.get_eligible_sections.get(staff, []):
                # 第3金曜日の医療安全ワーキンググループ会議ペナルティを追加
                events.append((fridays[2], WEIGHT_FIXED_MEDICAL_SAFETY_WORKING_GROUP))
            if self.month in {2, 4, 6, 8, 10, 12} and thursdays:
                # 薬審会議ペナルティを追加
                events.append((thursdays[0], WEIGHT_FIXED_YAKUSHIN_MEETING))
            for day, weight in events:
                if self._hope_matches(
                    self._get_hope_value(staff, day, default=7),
                    FORCED_OFF_HOPE_VALUES | {6, 11},
                ):
                    continue #休み希望、学会・研修会希望の場合はペナルティを適用しない
                work = self.optimizer.get_primary_work_var(staff, day)
                if work is not None:# 出勤している場合にペナルティを適用
                    penalties.append(weight * (1 - work))
        return penalties

    def apply_weighted_dayworkpenalties(
        self,
        sunday_holiday_penalties=None,
        porifa_tuesday_penalties = None):
        """
        重みづけした目的関数を設定
        """
        #明けの翌日になるべく非出勤とするペナルティ
        oncall_nextday_penalties = self.add_day_off_oncallnextday()
        oncall_nextday_penalty_term = WEIGHT_ONCALL_NEXTDAY * sum(oncall_nextday_penalties)
        #結合した目的関数
        sunday_penalty_term = WEIGHT_SUNDAY_HOLIDAY * sum(sunday_holiday_penalties) if sunday_holiday_penalties else 0
        meeting_penalty_term = sum(self._meeting_attendance_penalties())
        
        
        primary_fairness_penalties = self.add_primary_section_fairness_penalties()
        primary_fairness_penalty_term = WEIGHT_PRIMARY_FAIRNESS * sum(primary_fairness_penalties) if primary_fairness_penalties else 0
        
        #課長かつDI所属スタッフの16日から23日までの出勤希望のペナルティを追加
        general_manager_penalties = self.meeting_constraints.day16to23()
        manager_penalty_term = WEIGHT_MANAGER * sum(general_manager_penalties) if general_manager_penalties else 0
        
        # 連続勤務・連続休暇の公平性ペナルティを追加
        streak_work_fairness_penalties, streak_off_fairness_penalties = self.add_consecutive_streak_fairness_penalties()
        streak_work_fairness_term = (
            WEIGHT_CONSECUTIVE_WORK_FAIRNESS * sum(streak_work_fairness_penalties)
            if streak_work_fairness_penalties
            else 0
        )
        # 連続休暇の公平性ペナルティを計算
        streak_off_fairness_term = (
            WEIGHT_CONSECUTIVE_OFF_FAIRNESS * sum(streak_off_fairness_penalties)
            if streak_off_fairness_penalties
            else 0
        )
        if self.month in [12,1]:
            #12月または1月シフト作成時にのみ有効
            #12月シフト作成時にのみ有効
            previous_year_december_30_penalties = [
                self.optimizer.get_primary_work_var(staff, 30)
                for staff in self.staff.index
                if 30 <= self.days
                and self._is_previous_year_december_30_staff(staff, 30)
            ]
            #12月シフト作成時にのみ有効にする
            previous_year_december_30_penalty_term = (
                WEIGHT_PREVIOUS_YEAR_DECEMBER_30_AVOIDANCE
                * sum(previous_year_december_30_penalties)
                if previous_year_december_30_penalties
                else 0
            )
            #12月シフト作成時にのみ有効にする
            previous_december_31_penalties = [
                self.optimizer.get_primary_work_var(staff, day)
                for day in range(1, self.days + 1)
                for staff in self.staff.index
                if self._get_date(day).month == 12
                and self._get_date(day).day == 31
                and self._is_previous_december_31_staff(staff, day)
            ]
            #12月シフト作成時にのみ有効にする
            previous_december_31_penalty_term = (
                WEIGHT_PREVIOUS_DECEMBER_31_AVOIDANCE
                * sum(previous_december_31_penalties)
                if previous_december_31_penalties
                else 0
            )
            #1月1日に去年と同じスタッフが出勤していた場合のペナルティを取得
            #1月シフト作成時にのみ有効にする
            previous_january_1_penalties = [
                self.optimizer.get_primary_work_var(staff, day)
                for day in range(1, self.days + 1)
                for staff in self.staff.index
                if self._get_date(day).month == 1
                and self._get_date(day).day == 1
                and self._is_previous_january_1_staff(staff, day)
            ]
            previous_january_1_penalty_term = (
                WEIGHT_PREVIOUS_JANUARY_1_AVOIDANCE
                * sum(previous_january_1_penalties)
                if previous_january_1_penalties
                else 0
            )
            #1月シフト作成時にのみ有効にする
            #1/2
            previous_january_2_penalties = [
                self.optimizer.get_primary_work_var(staff, day)
                for day in range(1, self.days + 1)
                for staff in self.staff.index
                if self._get_date(day).month == 1
                and self._get_date(day).day == 2
                and self._is_previous_january_2_staff(staff, day)
            ]
            previous_january_2_penalty_term = (
                WEIGHT_PREVIOUS_JANUARY_2_AVOIDANCE
                * sum(previous_january_2_penalties)
                if previous_january_2_penalties
                else 0
            )
            #1/3
            previous_january_3_penalties = [
                self.optimizer.get_primary_work_var(staff, day)
                for day in range(1, self.days + 1)
                for staff in self.staff.index
                if self._get_date(day).month == 1
                and self._get_date(day).day == 3
                and self._is_previous_january_3_staff(staff, day)
            ]
            previous_january_3_penalty_term = (
                WEIGHT_PREVIOUS_JANUARY_3_AVOIDANCE
                * sum(previous_january_3_penalties)
                if previous_january_3_penalties
                else 0
            )
        total_penalty = (
            oncall_nextday_penalty_term
            + sunday_penalty_term
            + meeting_penalty_term
            + primary_fairness_penalty_term
            + streak_work_fairness_term
            + streak_off_fairness_term
            + manager_penalty_term
        )
        if self.month in [12, 1]:
            total_penalty += (
                previous_year_december_30_penalty_term
                + previous_december_31_penalty_term
                + previous_january_1_penalty_term
                + previous_january_2_penalty_term
                + previous_january_3_penalty_term
            )
        self.optimizer.register_objective_term("work_constraints", total_penalty)