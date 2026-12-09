from optimizer.method.base_constraint import BaseConstraint
from datetime import datetime
from optimizer.mode2.concurrent_shift import MeetingConstraints
from config.objective_weights import (
    WEIGHT_AUDIT_FAIRNESS,
    WEIGHT_HEART_TEAM_FAIRNESS,
)
import pandas as pd

class ConcurrentConstraints(BaseConstraint):
    def __init__(self, model, optimizer):
        super().__init__(model, optimizer)
        self.meeting_constraints = MeetingConstraints(model, optimizer)

    def apply(self):
        """
        兼務業務の制約を適用する関数
        - 兼務業務は専属業務をもつスタッフ飲みに割り当てる
        - スタッフの業務可能な条件.xlsxの条件に基づいて割り当てる
        - 各兼務業務の必要人数を確保する
        """
        self.eligible_sections = self.get_eligible_sections#割り当て可能な業務名の制約を取得
        self.eligible_concurrent_sections = self._get_eligible_concurrent_sections()
        self.add_concurrent_base() #配置可能なセクション以外への配置を禁止
        self.add_concurrent_attendance_base() #mode1で非出勤の日への配置を禁止（#96・#40・#100）
        self.add_selected_porifa_friday()#金曜日のポリファ対応
        self.add_mode2_ri()#RIの制約追加
        self.add_mode2_nst()
        self.add_mode2_ict()
        self.add_mode2_saturday_chemo()
        # 医薬品安全使用WGの制約追加し、ペナルティを集約
        safety_wg_penalties = self.add_mode2_safety_wg()
        dem_round_penalties = self.add_mode2_dem_round()#認知症せん妄ラウンド
        heart_team_penalties = self.add_mode2_heart_team()
        self.add_mode2_kanwa_staff()
        infection_control_penalties = self.add_mode2_infection_control()
        if infection_control_penalties:
            WEIGHT_INFECTION_CONTROL_FAIRNESS = 6
            infection_control_penalty_term = WEIGHT_INFECTION_CONTROL_FAIRNESS * sum(infection_control_penalties) if infection_control_penalties else 0
            self.optimizer.register_objective_term("infection_control", infection_control_penalty_term)
        if safety_wg_penalties:
            WEIGHT_SAFETY_WG = 10  # 他の制約と同等の優先度
            safety_wg_penalty_term = WEIGHT_SAFETY_WG * sum(safety_wg_penalties) if safety_wg_penalties else 0
            self.optimizer.register_objective_term("safety_wg", safety_wg_penalty_term)
        if dem_round_penalties:
            WEIGHT_DEM_ROUND = 4
            dem_round_penalty_term = WEIGHT_DEM_ROUND * sum(dem_round_penalties) if dem_round_penalties else 0
            self.optimizer.register_objective_term("dem_round", dem_round_penalty_term)
        if heart_team_penalties:
            WEIGHT_HEART_TEAM = 4
            heart_team_penalty_term = WEIGHT_HEART_TEAM * sum(heart_team_penalties) if heart_team_penalties else 0
            self.optimizer.register_objective_term("heart_team", heart_team_penalty_term)
        self.add_porifa_tuesday_concurrent_exclusion()#開催火曜はポリファメンバーを兼務に入れない
        self.add_audit_staff()
        
        audit_fairness_penalties = self.add_audit_fairness_penalties()
        if audit_fairness_penalties:
            self.optimizer.register_objective_term("audit_fairness",
                                                WEIGHT_AUDIT_FAIRNESS * sum(audit_fairness_penalties) if audit_fairness_penalties else 0)

        heart_team_fairness_penalties = self.add_heart_team_fairness_penalties()
        if heart_team_fairness_penalties:
            self.optimizer.register_objective_term("heart_team_fairness",
                                                WEIGHT_HEART_TEAM_FAIRNESS * sum(heart_team_fairness_penalties) if heart_team_fairness_penalties else 0)

    def add_concurrent_base(self):
        """資格表で管理する兼務業務だけ、資格外スタッフへの配置を禁止する。

        監査・会議・薬審などは別制約が候補者を生成するため、資格表に
        列がないことを理由にここで0固定しない。
        """
        managed_sections = set(
            section
            for eligible_sections in self.eligible_concurrent_sections.values()
            for section in eligible_sections
        )
        for staff in self.staff.index:
            #配置対象外のセクション
            eligible_sections = self.eligible_concurrent_sections.get(staff, [])
            ineligible_sections = [
                section
                for section in managed_sections
                if section not in eligible_sections
            ]
            
            for day in range(1,self.days + 1):
                self.model.Add(
                    sum(self.concurrent_shifts[(staff,day,section)] for section in ineligible_sections)==0
                )

    def add_concurrent_attendance_base(self):
        """mode1の出勤表で非出勤の日には、兼務業務を一切配置しない（#96・#40・#100）。

        兼務業務の出勤有無は「希望の有無」と「mode1での出勤・非出勤」を前提とする
        決定（2026-11-30）に基づく基底制約。個別の兼務制約が希望ベースで候補者を
        組み立てる場合でも、mode1で非出勤になった日には兼務を置かない。これにより
        「兼務業務が出勤となっているのに専属業務が休み」という不整合（#40）と、
        専属が休みの日への兼務配置（#96）を防ぐ。RIについても、専属の担当者が
        休みの日はその人が候補から外れ、出勤している他のスタッフが入る（#100）。
        """
        for staff in self.staff.index:
            for day in range(1, self.days + 1):
                if self.optimizer.get_attendance_status(staff, day):
                    continue
                self.model.Add(
                    sum(
                        self.concurrent_shifts[(staff, day, section)]
                        for section in self.optimizer.concurrent_sections
                    )
                    == 0
                )

    def _get_mode2_available_staff(self,day,section_id,period=None):
        """mode1の出勤表とスタッフ条件から、当日の兼務候補者を返す"""
        available_staff = []
        
        for staff in self.staff.index:
            if section_id not in self.get_eligible_sections.get(staff,[]):
                continue
            
            if not self.optimizer.get_attendance_status(staff,day):
                continue
            if period is not None and not self.optimizer.get_period_attendance_status(
                staff, day, period
            ):
                continue
            
            hope_value = self._get_hope_value(staff,day,default = 7)
            if self._hope_matches(hope_value,{0,3,5,6,11}):
                continue
            
            available_staff.append(staff)
            
        return available_staff
    
    def add_concurrent_ri(self):
        """
        RI
        - 月〜土は1名
        - 日曜祝日は0名、上で定義済み
        - 休み希望の日は配置しない、build_section_availabilityで判定済み
        - 学会希望の日は配置しない、build_section_availabilityで判定済み
        - 研修希望の日は配置しない、build_section_availabilityで判定済み
        - 配置可能なスタッフがいない場合は0人でも許容
        - 割り振りの優先度 name == > name == > name == > 条件シートの優先度 RI優先度1>2>3
        """
        penalties = []
        for day in range(1,self.days +1):
            floor_ri_id = 22#ge_eligible_sectionsでRI対応可能に割り当てているセクションID,sections.py
            concurrent_ri_id = 4#兼務業務のセクションID,concurrent_sections.py
            assigned_staff_ri = []#RIに割り当てる候補者リスト
            assigned_ri_ids = []#perstaff制約用
            #セクション設定を定義
            section_configs = {
                'RI':{
                    'section_id': floor_ri_id,
                    'assigned_list': assigned_staff_ri,
                    'assigned_ids': assigned_ri_ids,
                    'available_list': [],
                    'check_day_off':True,
                    'check_oncall_next':True,
                }
            }
            self._build_section_availability(
                section_configs=section_configs,day = day,year=self.year,
                required_staff_12=None,
                required_staff_12_assigned=None,
                required_staff_12_available=None,
                di_eligible_staff_ids=None,
                porifa_staff_ids=None,
                ri_staff_ids=assigned_ri_ids,
            )
            #曜日、祝日、前日祝日を取得
            weekday = self._get_weekday(day)
            is_wekday = weekday <=4 #月〜金
            is_holiday = self._is_holiday(day)
            is_saturday = weekday == 5
            is_sunday = weekday == 6
            prev_day_is_holiday = day >1 and self._is_holiday(day-1)    
            
            if not is_sunday and not is_holiday:
                if assigned_staff_ri:
                    required = 1
                    available_ri_vars = section_configs['RI']['available_list']
                    if available_ri_vars:
                        any_ri_available = self.model.NewBoolVar(f'any_ri_available_{day}')
                        self.model.AddMaxEquality(any_ri_available, available_ri_vars)#配置可能なスタッフの中に1人でも配置可能なスタッフがいればany_ri_available=1

                        ri_assign_vars = []
                        priority_buckets = {}
                        for idx, ri_staff in enumerate(assigned_ri_ids):
                            assign_var = self.concurrent_shifts[(ri_staff,day,concurrent_ri_id)]#RIに割り当てる変数
                            available_var = available_ri_vars[idx]#RIに割り当てるスタッフが配置可能かを示す変数
                            self.model.Add(assign_var <= available_var)#配置する場合は配置可能でなければならない
                            ri_assign_vars.append(assign_var)

                            priority = self.get_ri_priority(ri_staff)#RIの優先度を取得する関数を定義して、優先度ごとにスタッフをバケット分けする
                            priority_buckets.setdefault(priority, []).append((assign_var, available_var))#優先度ごとにスタッフをバケット分けする辞書　例: {1: [(assign_var1, available_var1), (assign_var2, available_var2)], 2: [(assign_var3, available_var3)]} 優先度1のスタッフが複数いる場合も考慮

                        self.model.Add(sum(ri_assign_vars) <= required).OnlyEnforceIf(any_ri_available)
                        self.model.Add(sum(ri_assign_vars) == 0).OnlyEnforceIf(any_ri_available.Not())#配置可能なスタッフがいなければ0人を配置する制約を追加

                        ri_shortage = self.model.NewIntVar(
                            0, required, f'ri_shortage_{day}'
                        )
                        self.model.Add(
                            ri_shortage == required - sum(ri_assign_vars)
                        )
                        penalties.append(ri_shortage)

                        sorted_priorities = sorted(priority_buckets.keys())
                        for priority in sorted_priorities:
                            current_bucket = priority_buckets[priority]#現在の優先度のバケット　例: [(assign_var1, available_var1), (assign_var2, available_var2)]
                            current_available = [available_var for _, available_var in current_bucket]#現在の優先度のスタッフの配置可能変数のリスト　例: [available_var1, available_var2]
                            lower_assign_vars = [
                                assign_var
                                for lower_priority in sorted_priorities
                                if lower_priority > priority#現在の優先度より低い優先度のバケットのスタッフの割り当て変数のリスト　例: [assign_var3] 優先度2のスタッフがいる場合
                                for assign_var, _ in priority_buckets[lower_priority]#現在の優先度より低い優先度のバケットのスタッフの割り当て変数のリスト　例: [assign_var3] 優先度2のスタッフがいる場合
                            ]

                            higher_available = self.model.NewBoolVar(f'ri_priority_{priority}_available_{day}')#現在の優先度のスタッフの中に1人でも配置可能なスタッフがいればhigher_available=1
                            self.model.AddMaxEquality(higher_available, current_available)#現在の優先度のスタッフの中に1人でも配置可能なスタッフがいればhigher_available=1
                            if lower_assign_vars:
                                self.model.Add(sum(lower_assign_vars) == 0).OnlyEnforceIf(higher_available)#現在の優先度のスタッフの中に配置可能なスタッフがいれば、より低い優先度のスタッフは配置しない制約を追加

                        print(f"Day{day}: RI は優先度が高いスタッフから1人を配置")
                else:
                    print(f"⚠️ [RI] Day {day}: RIに対応可能なスタッフが登録されていません。配置可能なスタッフがいない場合は0人でも許容します。")
                    # 配置可能なスタッフがいない場合は0人でも許容するため、特に制約は追加しない
            else:
                pass#日曜祝日のRI対応は0人の制約を追加する必要がないためここでは制約を追加しない

        if penalties:
            self.optimizer.register_objective_term(
                'ri_shortage',
                100 * sum(penalties),
            )
    
        
    def add_concurrent_porifa(self):
        """
        火曜・金曜のポリファーマシーを兼務業務に配置する
        - 火曜は主勤務側で決定した開催フラグに従い、チーム全員を兼務配置する
        - 金曜午後はメンバー全員が出勤可能な日に配置する（CP-SAT変数で最適週を決定）
        - 1人でも参加不可（休み希望/研修希望/学会希望、または当直明け）のスタッフがいればその日は開催しない
        - 原則として月1回開催
        - 開催時は専属業務をなるべく出勤とする
        """
        penalties = []
        hold_porifa_friday_vars = []
        porifa_friday_schedulable_vars = []
        floor_porifa_id = 11  # 専属業務のセクションID
        concurrent_porifa_id = 10  # 兼務業務のセクションID
        all_porifa_staff_ids = [
            staff
            for staff in self.staff.index
            if floor_porifa_id in self.get_eligible_sections.get(staff, [])
        ]
        
        for day in range(1, self.days + 1):            
            assigned_staff_porifa = []
            assigned_porifa_ids = []  # perstaff制約用
            required_porifa_staff = []
            section_configs = {
                'ポリファーマシー': {
                    'section_id': floor_porifa_id,
                    'assigned_list': assigned_staff_porifa,
                    'available_list': [],
                    'check_day_off': True,
                    'check_oncall_next': True,
                    'required_staff': required_porifa_staff,
                }
            }
            self._build_section_availability(
                section_configs=section_configs,
                day=day,
                year=self.year,
                required_staff_12=None,
                required_staff_12_assigned=None,
                required_staff_12_available=None,
                di_eligible_staff_ids=None,
                porifa_staff_ids=assigned_porifa_ids,
            )
            
            weekday = self._get_weekday(day)
            is_tuesday = (weekday == 1)
            is_friday = (weekday == 4)
            is_holiday = self._is_holiday(day)

            if is_tuesday and not is_holiday:
                self._add_tuesday_porifa(
                    day,
                    all_porifa_staff_ids,
                    concurrent_porifa_id,
                )
            elif is_friday and not is_holiday:
                hold_porifa_friday, porifa_friday_schedulable = (
                    self._add_friday_porifa(
                        day,
                        assigned_porifa_ids,
                        section_configs['ポリファーマシー']['available_list'],
                        concurrent_porifa_id,
                        penalties,
                    )
                )
                hold_porifa_friday_vars.append(hold_porifa_friday)
                porifa_friday_schedulable_vars.append(porifa_friday_schedulable)
            else:
                # 開催対象日以外は兼務業務配置は不要
                for porifa_staff in all_porifa_staff_ids:
                    continue
                
        self._add_monthly_friday_porifa_constraint(
            hold_porifa_friday_vars,
            porifa_friday_schedulable_vars,
        )

        return penalties

    def _add_tuesday_porifa(
        self,
        day,
        porifa_staff_ids,
        concurrent_porifa_id,
    ):
        """
        メンバーに学会・研修・休み希望,当直明けのスタッフが1人でもいれば、その日は開催しない
        →primary_shift、concurrent_shift両方を0にする
        全員参加可能であればwork_varとmeeting_varを1にする
        """
        hold_porifa_tuesday = self.optimizer.porifa_tuesday_vars.get(day)
        if hold_porifa_tuesday is not None and porifa_staff_ids:
            for porifa_staff in porifa_staff_ids:
                work_var = self.optimizer.get_primary_work_var(porifa_staff,day)
                meeting_var = self.optimizer.get_concurrent_work_var(porifa_staff, day)
                
                #　全員参加可能であればwork_varとmeeting_varを1にする
                self.model.Add(work_var == 1).OnlyEnforceIf(hold_porifa_tuesday)
                self.model.Add(meeting_var == 1).OnlyEnforceIf(hold_porifa_tuesday)
                #　1人でも学会・研修・休み希望があれば0にする
                self.model.Add(work_var == 0).OnlyEnforceIf(hold_porifa_tuesday.Not())
                self.model.Add(meeting_var == 0).OnlyEnforceIf(hold_porifa_tuesday.Not())
        else:
            if hold_porifa_tuesday is not None:
                self.model.Add(hold_porifa_tuesday == 0)
            for porifa_staff in porifa_staff_ids:
                self.model.Add(
                    self.optimizer.get_concurrent_work_var(porifa_staff, day) == 0
                )

    def _add_friday_porifa(
        self,
        day,
        porifa_staff_ids,
        available_porifa,
        concurrent_porifa_id,
        penalties,
    ):
        """
        
        金曜日のポリファ開催制約を追加する
        配置可能メンバーが全員参加可能であればwork_var,meeting_varを1にする

        Args:
            day (_type_): 対象の日付
            porifa_staff_ids (_type_): ポリファに参加可能なスタッフIDリスト
            available_porifa (_type_): 配置可能メンバー情報
            concurrent_porifa_id (_type_): 同時開催ポリファのID
            penalties (_type_): ペナルティ情報

        Returns:
            _type_: _description_
        """
        hold_porifa_friday = self.optimizer.porifa_friday_vars.get(
            day, self.model.NewBoolVar(f'hold_porifa_friday_{day}')
        )
        self.optimizer.porifa_friday_vars[day] = hold_porifa_friday
        porifa_friday_schedulable = self.model.NewBoolVar(
            f'porifa_friday_schedulable_{day}'
        )

        if porifa_staff_ids:
            if available_porifa:
                all_porifa_available = self.model.NewBoolVar(
                    f'all_porifa_available_{day}'
                )
                self.model.AddMinEquality(all_porifa_available, available_porifa)
                self.model.Add(porifa_friday_schedulable == all_porifa_available)
                self.model.Add(hold_porifa_friday <= porifa_friday_schedulable)

                for porifa_staff in porifa_staff_ids:
                    work_var = self.optimizer.get_primary_work_var(porifa_staff, day)
                    concurrent_var = self.optimizer.get_concurrent_work_var(
                        porifa_staff, day
                    )
                    self.model.Add(
                        work_var == 1
                    ).OnlyEnforceIf(hold_porifa_friday)
                    self.model.Add(
                        concurrent_var == 1
                    ).OnlyEnforceIf(hold_porifa_friday)
                    self.model.Add(
                        concurrent_var == 0
                    ).OnlyEnforceIf(hold_porifa_friday.Not())

                    penalty_var = self.model.NewBoolVar(
                        f'penalty_friday_porifa_{porifa_staff}_{day}'
                    )
                    self.model.Add(
                        work_var == 1
                    ).OnlyEnforceIf([hold_porifa_friday, penalty_var.Not()])
                    penalties.append(penalty_var)
            else:
                self.model.Add(hold_porifa_friday == 0)
                self.model.Add(porifa_friday_schedulable == 0)
                for porifa_staff in porifa_staff_ids:
                    self.model.Add(
                        self.optimizer.get_concurrent_work_var(porifa_staff, day) == 0
                    )
        else:
            self.model.Add(hold_porifa_friday == 0)
            self.model.Add(porifa_friday_schedulable == 0)

        return hold_porifa_friday, porifa_friday_schedulable

    def _add_monthly_friday_porifa_constraint(
        self,
        hold_porifa_friday_vars,
        porifa_friday_schedulable_vars,
    ):
        # 月内で金曜ポリファ開催を原則1回行う
        if hold_porifa_friday_vars:
            any_schedulable_friday_porifa = self.model.NewBoolVar('any_schedulable_friday_porifa')
            if porifa_friday_schedulable_vars:
                self.model.AddMaxEquality(any_schedulable_friday_porifa, porifa_friday_schedulable_vars)
                self.model.Add(sum(hold_porifa_friday_vars) == 1).OnlyEnforceIf(any_schedulable_friday_porifa)
                self.model.Add(sum(hold_porifa_friday_vars) == 0).OnlyEnforceIf(any_schedulable_friday_porifa.Not())
            else:
                self.model.Add(sum(hold_porifa_friday_vars) == 0)
        else:
            print("金曜ポリファ開催候補がないため、月内制約をスキップします。")

    
    #認知症せん妄ラウンド
    def add_dem_round(self):
        """
        認知症せん妄ラウンド
        - 火曜、金曜
        - 条件.xlsx['認知症せん妄ラウンド']==TRUEのスタッフが対象
        - 対象日以外には配置しない
        - 兼務業務に配置
        - 最低1名以上配置する,
        - 当直制約へ明けが配置対象日にならないように設定
        - 休み希望・研修希望・学会希望の日は配置しない、build_section_availabilityで判定済み
        """
        penalties = []
        for day in range(1,self.days +1):
            floor_dem_round_id = 12#専属業務のセクションID
            concurrent_dem_round_id = 12#兼務業務のセクションID
            
            #配置可能なスタッフリスト
            assigned_staff_dem_round = []
            assigned_dem_round_ids = []#perstaff制約用
            
            #セクション設定を定義
            section_configs = {
                '認知症せん妄ラウンド':{
                    'section_id':floor_dem_round_id,
                    'assigned_list':assigned_staff_dem_round,
                    'assigned_ids':assigned_dem_round_ids,
                    'available_list': [],
                    'check_day_off':True,
                    'check_oncall_next':True,
                }
            }
            self._build_section_availability(
                section_configs=section_configs,day = day,year=self.year,
                required_staff_12=None,
                required_staff_12_assigned=None,
                required_staff_12_available=None,
                di_eligible_staff_ids=None,
                porifa_staff_ids=None,
                chemo_staff_ids=None,
                ri_staff_ids=None,
                safety_wg_staff_ids=None,
                dem_round_staff_ids=assigned_dem_round_ids,
            )
            #曜日、祝日、前日祝日を取得
            weekday = self._get_weekday(day)
            is_wekday = weekday <=4 #月〜金
            is_holiday = self._is_holiday(day)
            is_tuesday = weekday == 1
            is_friday = weekday == 4
            prev_day_is_holiday = day >1 and self._is_holiday(day-1)
            if (is_tuesday or is_friday) and not is_holiday:
                print(f"day{day}認知症せん妄ラウンドの配置対象日です")
                print(f"day{day}認知症せん妄ラウンドに対応可能なスタッフ{assigned_dem_round_ids}です")
                if assigned_staff_dem_round:#対応可能なスタッフがいる場合のみ制約を追加
                    available_dem_round = section_configs['認知症せん妄ラウンド']['available_list']
                    dem_round_assign_vars = []
                    for idx, dem_round_staff in enumerate(assigned_dem_round_ids):
                        # 対応可能なスタッフから、現在のインデックスの利用可能性フラグを取得
                        available_var = available_dem_round[idx]
                        # このスタッフの当該日のWG兼務割り当て決定変数を取得
                        assign_var = self.concurrent_shifts[(dem_round_staff,day,concurrent_dem_round_id)]

                        self.model.Add(assign_var <= available_var)
                        dem_round_assign_vars.append(assign_var)
                    #当日配置可能かを確認
                    any_available_dem_round = self.model.NewBoolVar(f'any_available_dem_round_{day}')
                    self.model.AddMaxEquality(any_available_dem_round, available_dem_round)
                    #配置可能であれば1人以上配置する
                    self.model.Add(sum(dem_round_assign_vars) >= 1).OnlyEnforceIf(any_available_dem_round)

                    if available_dem_round:
                        # ペナルティ計算: 対応可能スタッフ数 - 配置スタッフ数
                        unallocated_penalty = self.model.NewIntVar(0, len(available_dem_round), f'unallocated_penalty_dem_round_{day}')
                        self.model.Add(unallocated_penalty == len(available_dem_round) - sum(dem_round_assign_vars))
                        penalties.append(unallocated_penalty)
                        
                        allocated_count = sum(dem_round_assign_vars)
                        available_count = len(available_dem_round)
                        print(f"Day{day}: 認知症せん妄ラウンド 可用なスタッフ数={available_count}, 配置目標スタッフ数={available_count}")
                    else:
                        print(f"Day{day}: 認知症せん妄ラウンド 対応可能なスタッフがいません")
                else:
                    print(f"⚠️ [認知症せん妄ラウンド] Day {day}: 認知症せん妄ラウンドに対応可能なスタッフが登録されていません")
            else:
                #対象日以外には配置しない
                for dem_round_staff in assigned_dem_round_ids:
                    self.model.Add(self.concurrent_shifts[(dem_round_staff,day,concurrent_dem_round_id)]==0)
        return penalties
    
    def add_mode2_dem_round(self):
        """
        認知症せん妄ラウンド
        mode2用配置制約
        """
        section_id = 12 # 認知症せん妄ラウンドの兼務業務セクションID
        penalties = []
        
        for day in range(1,self.days +1):
            is_target_day = (
                self._get_weekday(day) in (1,4)
                and not self._is_holiday(day)
            )
            available_staff = (
                self._get_mode2_available_staff(day,section_id, "PM")
                if is_target_day
                else []
            )
            available_set = set(available_staff)
            
            for staff in self.staff.index:
                if staff not in available_set:
                    self.model.Add(
                        self.concurrent_shifts[(staff,day,section_id)]==0
                    )
            
            if available_staff:
                assignment_vars = [
                    self.concurrent_shifts[(staff,day,section_id)]
                    for staff in available_staff
                ]
                self.model.add(sum(assignment_vars) >=1)
                penalties.append(len(assignment_vars)- sum(assignment_vars))
                
        return penalties
    
    def add_safety_wg(self):
        """
        医薬品安全使用WG（ソフト制約版）
        - 休み希望/研修希望/学会希望があれば優先,build_section_availabilityのcheck_day_offで対応
        - 第4金曜日に開催
        - 条件.xlsx[,"医薬品安全使用WG"]==TRUEのスタッフが対象
        - 対象日以外には配置しない
        - 兼務業務に配置
        - メンバーはなるべく全員配置（ソフト制約）
        - 未配置スタッフ数をペナルティとして目的関数に追加
        - 当直制約へ明けが配置対象日にならないように設定
        - TODO:対象者はwork_requestsにてなるべく休みにならないようにペナルティを加算,fxed_manager_meetingを参考に
        Returns:
            list: ペナルティ項のリスト（目的関数に追加される）
        """
        penalties = []
        for day in range(1,self.days +1):
            floor_safety_wg_id = 24#専属業務のセクションID
            concurrent_safety_wg_id = 8#兼務業務のセクションID
            
            #配置可能なスタッフリスト
            assigned_staff_safety_wg = []
            assigned_safety_wg_ids = []#perstaff制約用
            #セクション設定を定義
            section_configs = {
                '医薬品安全使用WG':{
                    'section_id':floor_safety_wg_id,
                    'assigned_list':assigned_staff_safety_wg,
                    'assigned_ids':assigned_safety_wg_ids,
                    'available_list': [],
                    'check_day_off':True,
                    'check_oncall_next':True,
                }
            }
            self._build_section_availability(
                section_configs=section_configs,day = day,year=self.year,
                required_staff_12=None,
                required_staff_12_assigned=None,
                required_staff_12_available=None,
                di_eligible_staff_ids=None,
                porifa_staff_ids=None,
                safety_wg_staff_ids=assigned_safety_wg_ids,
            )
            #曜日、祝日、前日祝日を取得
            weekday = self._get_weekday(day)
            is_weekday = weekday <=4 #月〜金
            is_holiday = self._is_holiday(day)
            is_friday = weekday == 4
            prev_day_is_holiday = day >1 and self._is_holiday(day-1)
            if is_friday and not is_holiday and (day-1)//7 +1 == 4:#第４金曜日
                print(f"day{day}医薬品安全使用WGの配置対象日です")
                print(f"day{day}医薬品安全使用WGに対応可能なスタッフ{assigned_safety_wg_ids}です")
                if assigned_staff_safety_wg:
                    available_safety_wg = section_configs['医薬品安全使用WG']['available_list']
                    wg_assign_vars = []
                    for idx, safety_wg_staff in enumerate(assigned_safety_wg_ids):
                        # 対応可能なスタッフから、現在のインデックスの利用可能性フラグを取得
                        available_var = available_safety_wg[idx]
                        # このスタッフの当該日のWG兼務割り当て決定変数を取得
                        assign_var = self.concurrent_shifts[(safety_wg_staff,day,concurrent_safety_wg_id)]

                        self.model.Add(assign_var <= available_var)
                        wg_assign_vars.append(assign_var)

                    if available_safety_wg:
                        # ペナルティ計算: 対応可能スタッフ数 - 配置スタッフ数
                        # sum(wg_assign_vars) = 配置スタッフ数
                        # len(available_safety_wg) = 対応可能スタッフ数
                        unallocated_penalty = len(available_safety_wg) - sum(wg_assign_vars)
                        penalties.append(unallocated_penalty)
                        
                        allocated_count = sum(wg_assign_vars)
                        available_count = len(available_safety_wg)
                        print(f"Day{day}: 医薬品安全使用WG 可用なスタッフ数={available_count}, 配置目標スタッフ数={available_count}")
                    else:
                        print(f"Day{day}: 医薬品安全使用WG 対応可能なスタッフがいません")
                else:
                    print(f"⚠️ [医薬品安全使用WG] Day {day}: 医薬品安全使用WGに対応可能なスタッフが登録されていません")
            else:
                #対象日以外には配置しない
                for safety_wg_staff in assigned_safety_wg_ids:
                    self.model.Add(self.concurrent_shifts[(safety_wg_staff,day,concurrent_safety_wg_id)]==0)
        
        return penalties

    def add_mode2_safety_wg(self):
        penalties = []
        for day in range(1, self.days + 1):
            target = (
                self._get_weekday(day) == 4
                and (day - 1) // 7 + 1 == 4
                and not self._is_holiday(day)
            )
            available = self._get_mode2_available_staff(day, 24, "PM") if target else []
            available_set = set(available)
            for staff in self.staff.index:
                if staff not in available_set:
                    self.model.Add(self.concurrent_shifts[(staff, day, 8)] == 0)
            if available:
                penalties.append(
                    len(available)
                    - sum(self.concurrent_shifts[(staff, day, 8)] for staff in available)
                )
            elif target:
                print(f"⚠️ [医薬品安全使用WG] Day {day}: 配置可能なスタッフがいません。")
        return penalties

    def add_mode2_heart_team(self):
        for day in range(1, self.days + 1):
            target = self._get_weekday(day) == 1 and not self._is_holiday(day)
            available = self._get_mode2_available_staff(day, 18, "PM") if target else []
            available_set = set(available)
            for staff in self.staff.index:
                if staff not in available_set:
                    self.model.Add(self.concurrent_shifts[(staff, day, 1)] == 0)
            if available:
                self.model.Add(
                    sum(self.concurrent_shifts[(staff, day, 1)] for staff in available) == 1
                )
            elif target:
                print(f"⚠️ [心不全回診] Day {day}: 配置可能なスタッフがいません。")
        return []

    def add_mode2_nst(self):
        for day in range(1, self.days + 1):
            target = self._get_weekday(day) in (1, 3) and not self._is_holiday(day)
            available = self._get_mode2_available_staff(day, 19, "AM") if target else []
            available_set = set(available)
            for staff in self.staff.index:
                if staff not in available_set:
                    self.model.Add(self.concurrent_shifts[(staff, day, 2)] == 0)
            if available:
                self.model.Add(
                    sum(self.concurrent_shifts[(staff, day, 2)] for staff in available) == 1
                )
            elif target:
                print(f"⚠️ [NST] Day {day}: 配置可能なスタッフがいません。")

    def _mode2_ict_available_staff(self, day):
        if "ICT" not in self.staff.columns:
            raise ValueError("スタッフ条件に 'ICT' 列がありません。")
        if self._get_weekday(day) != 1 or self._is_holiday(day):
            return []
        return [
            staff for staff in self.staff.index
            if self._is_enabled_value(self._get_staff_column_value(staff, "ICT"))
            and not self._is_enabled_value(self._get_staff_column_value(staff, "休職"))
            and self.optimizer.get_attendance_status(staff, day)
            and self.optimizer.get_period_attendance_status(staff, day, "PM")
            and not self._hope_matches(
                self._get_hope_value(staff, day, default=7), {0, 3, 5, 6, 9, 11}
            )
        ]

    def add_mode2_ict(self):
        penalties = []
        for day in range(1, self.days + 1):
            target = self._get_weekday(day) == 1 and not self._is_holiday(day)
            available = self._mode2_ict_available_staff(day)
            for staff in self.staff.index:
                var = self.concurrent_shifts[(staff, day, 3)]
                if staff in available:
                    penalties.append(1 - var)
                else:
                    self.model.Add(var == 0)
            if target and not available:
                print(f"⚠️ [ICT回診] Day {day}: 配置可能なスタッフがいません。")
        if penalties:
            self.optimizer.register_objective_term("ict_unassigned", 10 * sum(penalties))

    def _saturday_chemo_available_staff(self, day):
        """
        土曜化療（兼務業務11）に配置可能なスタッフを返す。

        条件は、化療（9）に配置可能で、調剤室（1）にも配置可能で、
        mode1の出勤表で AM・PM の両時間帯とも出勤していること。
        """
        return [
            staff for staff in self._get_mode2_available_staff(day, 9)
            if 1 in self.get_eligible_sections.get(staff, [])
            and all(
                self.optimizer.get_period_attendance_status(staff, day, period)
                for period in ("AM", "PM")
            )
        ]

    def _saturday_chemo_unavailable_reasons(self, day):
        """
        土曜化療の候補にならない理由を、化療（9）に配置できる
        スタッフ全員分について文章のリストで返す（#58）。

        候補者0名で停止するときに、誰が・なぜ配置できないのかを
        ユーザーへ提示するためのもの。理由は次の観点で組み立てる:
        - 調剤室（1）に配置できない
        - 希望の内容（休み系と指定休）
        - 終日出勤かどうか
        - mode1出勤表の記号（そのまま載せ、理由が追えるようにする）
        """
        hope_names = {0: "休み", 3: "育", 5: "慶", 6: "研", 11: "学", 14: "指"}
        lines = []
        for staff in self.staff.index:
            if 9 not in self.get_eligible_sections.get(staff, []):
                continue
            reasons = []
            if 1 not in self.get_eligible_sections.get(staff, []):
                reasons.append("調剤室に配置できない")
            hope = self._get_hope_value(staff, day, default=7)
            hope_codes = hope if isinstance(hope, (list, tuple)) else [hope]
            hope_labels = [hope_names[code] for code in hope_codes if code in hope_names]
            if hope_labels:
                reasons.append(f"希望が{'・'.join(hope_labels)}")
            attending = all(
                self.optimizer.get_period_attendance_status(staff, day, period)
                for period in ("AM", "PM")
            )
            if not attending:
                reasons.append("終日出勤ではない")
            mark = self.optimizer._normalize_attendance_mark(
                self.optimizer._attendance_value(staff, day)
            )
            reasons.append(f"出勤表の記号は「{mark if mark else '（空白）'}」")
            lines.append(f"- {staff}: {'、'.join(reasons)}")
        return lines

    def add_mode2_saturday_chemo(self):
        """
        土曜化療の配置制約（#204）。

        - 対象は土曜日（祝日を除く）で、候補者の中から1〜2名を配置する
        - 候補者が0名の日があると「1名以上」の制約が成立せず、
          ソルバー全体が解なし（INFEASIBLE）になり、原因が分かりにくい。
          そのため制約を作る前に候補者を確認し、0名の日があれば
          停止する。停止時は、化療に配置できるスタッフ全員の
          不可理由（希望・出勤表の記号など）を提示する
          （#58、2026-12-05 決定: 理由を提示した上で止める）
        """
        # 候補者がいない土曜がないか、制約を作る前に確認する
        empty_days = [
            day
            for day in range(1, self.days + 1)
            if self._get_weekday(day) == 5
            and not self._is_holiday(day)
            and not self._saturday_chemo_available_staff(day)
        ]
        if empty_days:
            details = []
            for day in empty_days:
                date_text = self._get_date(day).strftime('%Y-%m-%d')
                details.append(f"{date_text}（土）:")
                details.extend(
                    "  " + line
                    for line in self._saturday_chemo_unavailable_reasons(day)
                )
            raise ValueError(
                "土曜化療の配置可能なスタッフがいないため停止します。\n"
                + "\n".join(details)
                + "\n出勤表または希望を確認してください。"
                + "\n※ ここでいう出勤表は、mode2が読み込んだ月間シフト表のことです。"
            )

        for day in range(1, self.days + 1):
            target = self._get_weekday(day) == 5 and not self._is_holiday(day)
            available = (
                self._saturday_chemo_available_staff(day) if target else []
            )
            available_set = set(available)
            for staff in self.staff.index:
                var = self.concurrent_shifts[(staff, day, 11)]
                if staff in available_set:
                    self.model.Add(var <= self.shifts[(staff, day, 1)])
                else:
                    self.model.Add(var == 0)
            if target:
                assignments = [
                    self.concurrent_shifts[(staff, day, 11)] for staff in available
                ]
                self.model.Add(sum(assignments) >= 1)
                self.model.Add(sum(assignments) <= 2)
                self.optimizer.register_objective_term(
                    f"saturday_chemo_{day}", 10000 * (2 - sum(assignments))
                )

    def add_mode2_infection_control(self):
        """感染管理,AST（午後の兼務業務）の配置（#48）。

        - 対象日は月・水・金（祝日を除く）で、最大1名まで配置する。
        - 配置可能スタッフの中に、出勤希望（希望コード1）または
          午後出勤希望（希望コード10）を出している人がいれば、
          その人たちだけを配置候補にする。
        - 希望を出している人がいない日は、配置可能スタッフ全員が
          候補になる（フォールバック）。
        - 配置できない場合はペナルティを返し、最適化で未配置が
          なるべく避けられるようにする。
        """
        penalties = []
        for day in range(1, self.days + 1):
            target = self._get_weekday(day) in (0, 2, 4) and not self._is_holiday(day)
            available = self._get_mode2_available_staff(day, 27, "PM") if target else []
            requested = [
                staff for staff in available
                if self._hope_matches(self._get_hope_value(staff, day, default=7), {1, 10})
            ]
            selected = requested or available
            selected_set = set(selected)
            for staff in self.staff.index:
                if staff not in selected_set:
                    self.model.Add(self.concurrent_shifts[(staff, day, 15)] == 0)
            if selected:
                assignments = [self.concurrent_shifts[(staff, day, 15)] for staff in selected]
                self.model.Add(sum(assignments) <= 1)
                penalties.append(1 - sum(assignments))
            elif target:
                print(f"⚠️ [感染管理,AST] Day {day}: 配置可能なスタッフがいません。")
        return penalties
    
    def add_heart_team(self):
        """
        心不全回診
        - 火曜午後
        - 条件.xlsx[,"心不全回診"]==TRUEのスタッフが対象
        - 対象日以外には配置しない
        - 兼務業務に配置
        - 最低1名いれば良い
        - 配置可能スタッフがなるべく均等に配置される
        """
        penalties = []
        for day in range(1,self.days +1):
            if (weekday := self._get_weekday(day)) != 1:  # 火曜午後以外はスキップ
                continue
            floor_heart_team_id = 18 #専属業務のセクションID
            concurrent_heart_team_id = 1 #兼務業務のセクションID
            
            #配置可能なスタッフリスト
            assigned_staff_heart_team = []
            assigned_heart_team_ids = []#perstaff制約用
            
            #セクション設定を定義
            section_configs = {
                '心不全回診':{
                    'section_id':floor_heart_team_id,
                    'assigned_list':assigned_staff_heart_team,
                    'assigned_ids':assigned_heart_team_ids,
                    'available_list': [],
                    'check_day_off':True,
                    'check_oncall_next':True,
                }
            }
            self._build_section_availability(
                section_configs=section_configs,day = day,year=self.year,
                required_staff_12=None,
                required_staff_12_assigned=None,
                required_staff_12_available=None,
                di_eligible_staff_ids=None,
                porifa_staff_ids=None,
                heart_team_staff_ids=assigned_heart_team_ids,
            )
            
            if assigned_staff_heart_team:
                available_heart_team = section_configs['心不全回診']['available_list']
                heart_team_assign_vars = []
                for idx,heart_team_staff in enumerate(assigned_heart_team_ids):
                    available_var = available_heart_team[idx]
                    assign_var = self.concurrent_shifts[(heart_team_staff,day,concurrent_heart_team_id)]
                    self.model.Add(assign_var <= available_var)
                    heart_team_assign_vars.append(assign_var)
                if available_heart_team:
                    self.model.Add(sum(heart_team_assign_vars) <= 1)  # 火曜午後は最大1名まで配置
                    unallocated_penalty = len(available_heart_team) - sum(heart_team_assign_vars)
                    penalties.append(unallocated_penalty)
                else:
                    print(f"Day{day}: 心不全回診 対応可能なスタッフがいません")
            else:
                print(f"⚠️ [心不全回診] Day {day}: 心不全回診に対応可能なスタッフが登録されていません")
        return penalties

    def add_heart_team_fairness_penalties(self):
        """心不全回診の公平性ペナルティ"""
        heart_team_id = 18  # 心不全回診の専属業務のセクションID
        concurrent_heart_team_id = 1  # 心不全回診の兼務業務のセクションID
        
        eligible_staff = [
            staff for staff in self.staff.index
            if heart_team_id in self.eligible_sections.get(staff, [])
        ]
        if len(eligible_staff) < 2:
            print("⚠️ [心不全回診] 対応可能なスタッフが2名未満のため、公平性ペナルティは適用されません。")
            return []
        
        heart_team_counts = {
            staff: sum(
                self.concurrent_shifts[(staff, day, concurrent_heart_team_id)]
                for day in range(1, self.days + 1)
            )
            for staff in eligible_staff
        }
        
        max_heart_team_count = self.model.NewIntVar(0, self.days, 'max_heart_team_count')
        min_heart_team_count = self.model.NewIntVar(0, self.days, 'min_heart_team_count')
        spread = self.model.NewIntVar(0, self.days, 'heart_team_spread')
        
        self.model.AddMaxEquality(max_heart_team_count, heart_team_counts.values())
        self.model.AddMinEquality(min_heart_team_count, heart_team_counts.values())
        self.model.Add(spread == max_heart_team_count - min_heart_team_count)   
        
        return [spread]  # 公平性のペナルティとして、最大割り当て数と最小割り当て数の差を返す
    
    def add_infection_control(self):
        """感染管理,ASTの配置
        - 月・水・金に1名ずつ
        - 当日午後出勤希望 (hopelist:10) かつ感染管理,ASTの配置が可能なスタッフを特に優先
        - staff.loc[staff,'感染管理,AST'] ==TRUEのスタッフが対象
        """
        penalties = []
    
        for day in range(1,self.days +1):
            weekday = self._get_weekday(day)
            if (weekday == 0 or weekday == 2 or weekday == 4):  # 月・水・金
                infection_control_id = 27  # 感染管理,ASTの専属業務のセクションID
                concurrent_infection_control_id = 15  # 感染管理,ASTの兼務業務のセクションID
                
                #配置可能なスタッフリスト
                assigned_infection_control_staff = []
                assigned_infection_control_ids = []
                
                #セクション設定を定義
                section_configs = {
                    '感染管理,AST':{
                        'section_id': infection_control_id,
                        "assigned_list": assigned_infection_control_staff,
                        'assigned_ids': assigned_infection_control_ids,
                        'available_list':[],
                        'check_day_off': True,
                        'check_oncall_next': True,
                    }
                }
                assigned_infection_control_pm_ids = []
                self._build_section_availability(
                    section_configs = section_configs,
                    day = day,year = self.year,
                    infection_control_staff_ids=assigned_infection_control_ids,
                    infection_control_pm_staff_ids=assigned_infection_control_pm_ids
                )
                
                if assigned_infection_control_staff:
                    available_infection_control_staff = dict(zip(
                        assigned_infection_control_ids,
                        section_configs['感染管理,AST']['available_list']
                    ))
                    
                    selected_staff_ids = (
                        assigned_infection_control_pm_ids
                        if assigned_infection_control_pm_ids
                        else assigned_infection_control_ids
                    )
                    
                    infection_control_vars = []
                    
                    for infection_control_staff in assigned_infection_control_ids:                        
                        assigned_var = self.concurrent_shifts[
                            (infection_control_staff, day, concurrent_infection_control_id)
                        ]
                        if infection_control_staff not in selected_staff_ids:
                            self.model.Add(assigned_var == 0)
                            continue
                        
                        available_var = available_infection_control_staff[infection_control_staff]
                        self.model.Add(assigned_var <= available_var)
                        infection_control_vars.append(assigned_var)
                        
                    if available_infection_control_staff:
                        self.model.Add(sum(infection_control_vars) <= 1) #最大1名まで配置
                        unallocated_penalty = len(available_infection_control_staff) - sum(infection_control_vars)
                        penalties.append(unallocated_penalty)
                    else:
                        print(f"No available infection control staff for day {day}")
                else:
                    print(f"No infection control staff assigned for day {day}")
                    penalties.append(1)  # ペナルティを追加
        return penalties
    
    def add_kanwa_staff(self):
        """
        月曜日午前は調剤室、午後は緩和回診の兼務業務を配置する
        火曜日は1日中専属で緩和回診
        木曜日は兼務午前緩和回診、午後は調剤室もしくは所属するフロアの専属業務に配置する
        """
        concurrent_kanwa_id = 5  # 緩和回診兼務業務のセクションID
        sections_kanwa_id = 10  # 緩和回診専属業務のセクションID
        sections_dispending_id = 1 # 調剤室専属業務のセクションID
        
        penalties = []
        for day in range(1,self.days +1):
            weekday = self._get_weekday(day)
            is_holiday = self._is_holiday(day)
            is_sunday = weekday == 0
            is_saturday = weekday == 6
            prev_day_is_holiday = day > 1 and self._is_holiday(day - 1)
            
            #配置可能なスタッフリスト
            assigned_kanwa_control_staff = []
            assigned_kanwa_ids = []
            
            #
            section_configs = {
                '緩和回診':{
                    'section_id': sections_kanwa_id,
                    'assigned_list': assigned_kanwa_control_staff,
                    'assigned_staff': assigned_kanwa_ids,
                    'available_list':[],
                    'check_day_off':True,
                    'check_oncall_next':True,
                }
            }
            self._build_section_availability(
                section_configs=section_configs,
                day=day,year=self.year,
                kanwa_staff_ids = assigned_kanwa_ids,
            )
            

            # 月曜日午前は調剤室、午後は緩和回診の兼務業務を配置する
            if weekday == 0 and not is_holiday:
                if assigned_kanwa_control_staff:
                # 午前の調剤室配置　専属業務
                    available_kanwa_team = section_configs['緩和回診']['available_list']
                    kanwa_team_assign_vars = []
                    for idx,kanwa_team_staff in enumerate(assigned_kanwa_ids):
                        available_var = available_kanwa_team[idx]
                        assign_var = self.shifts[(kanwa_team_staff, day, sections_dispending_id)]
                        self.model.Add(assign_var <= available_var)
                        kanwa_team_assign_vars.append(assign_var)
                    if available_kanwa_team:
                        any_kanwa_dispensing_available = self.model.NewBoolVar(
                            f'any_kanwa_dispensing_available_{day}'
                        )
                        self.model.AddMaxEquality(
                            any_kanwa_dispensing_available,
                            available_kanwa_team,
                        )
                        self.model.Add(
                            sum(kanwa_team_assign_vars) == 1
                        ).OnlyEnforceIf(any_kanwa_dispensing_available)
                        self.model.Add(
                            sum(kanwa_team_assign_vars) == 0
                        ).OnlyEnforceIf(any_kanwa_dispensing_available.Not())
                # 午後の緩和回診配置　兼務業務
                if assigned_kanwa_control_staff:
                    available_kanwa_team = section_configs['緩和回診']['available_list']
                    kanwa_team_assign_vars = []
                    for idx,kanwa_team_staff in enumerate(assigned_kanwa_ids):
                        available_var = available_kanwa_team[idx]
                        assign_var = self.concurrent_shifts[(kanwa_team_staff, day, concurrent_kanwa_id)]
                        self.model.Add(assign_var <= available_var)
                        kanwa_team_assign_vars.append(assign_var)
                    if available_kanwa_team:
                        self.model.Add(sum(kanwa_team_assign_vars) <= 1) # 最大1名まで配置
                        unallocated_penalty = len(available_kanwa_team) - sum(kanwa_team_assign_vars)
                        penalties.append(unallocated_penalty)

            
            # 火曜日は1日中専属で緩和回診
            if weekday == 1 and not is_holiday:
                if assigned_kanwa_control_staff:
                    available_kanwa_team = section_configs['緩和回診']['available_list']
                    kanwa_team_assign_vars = []
                    for idx,kanwa_team_staff in enumerate(assigned_kanwa_ids):
                        available_var = available_kanwa_team[idx]
                        assign_var = self.shifts[(kanwa_team_staff, day, sections_kanwa_id)]
                        self.model.Add(assign_var <= available_var)
                        kanwa_team_assign_vars.append(assign_var)
                    if kanwa_team_assign_vars:
                        self.model.Add(sum(kanwa_team_assign_vars) <= 1)#最大1名まで配置
                        unallocated_penalty = len(available_kanwa_team) - sum(kanwa_team_assign_vars)
                        penalties.append(unallocated_penalty)
                    else:
                        print(f"No available kanwa team for day {day}")
                else:
                    print(f"No assigned kanwa control staff for day {day}")
        
            # 木曜日は兼務午前緩和回診、午後は調剤室もしくは所属するフロアの専属業務に配置する
            #TODO:専属業務の方は所属可能なフロアに配置する
            if weekday == 3 and not is_holiday:
                if assigned_kanwa_control_staff:
                # 午前の調剤室配置
                    available_kanwa_team = section_configs['緩和回診']['available_list']
                    kanwa_team_assign_vars = []
                    for idx,kanwa_team_staff in enumerate(assigned_kanwa_ids):
                        available_var = available_kanwa_team[idx]
                        assign_var = self.shifts[(kanwa_team_staff, day, sections_dispending_id)]
                        self.model.Add(assign_var <= available_var)
                        kanwa_team_assign_vars.append(assign_var)
                    if available_kanwa_team:
                        self.model.Add(sum(kanwa_team_assign_vars) <= 1) # 最大1名まで配置
                        unallocated_penalty = len(available_kanwa_team) - sum(kanwa_team_assign_vars)
                        penalties.append(unallocated_penalty)
                # 午後の緩和回診配置
                if assigned_kanwa_control_staff:
                    available_kanwa_team = section_configs['緩和回診']['available_list']
                    kanwa_team_assign_vars = []
                    for idx,kanwa_team_staff in enumerate(assigned_kanwa_ids):
                        available_var = available_kanwa_team[idx]
                        assign_var = self.concurrent_shifts[(kanwa_team_staff, day, concurrent_kanwa_id)]
                        self.model.Add(assign_var <= available_var)
                        kanwa_team_assign_vars.append(assign_var)
                    if available_kanwa_team:
                        self.model.Add(sum(kanwa_team_assign_vars) <= 1) # 最大1名まで配置
                        unallocated_penalty = len(available_kanwa_team) - sum(kanwa_team_assign_vars)
                        penalties.append(unallocated_penalty)


        return penalties

    def add_mode2_kanwa_staff(self):
        """確定すみの出勤表に基づいて緩和回診を配置する
        月曜	同じ人を午前の調剤室と午後の緩和回診に配置
        火曜	緩和回診の専任を1名配置
        木曜	同じ人を午前の緩和回診と午後の調剤室または所属フロアに配置

        候補者がいない日は警告して配置なしを許容する
        月曜に回診候補者がいても調剤室に配置可能な人がいない場合も同様です。

        """
        kanwa_primary_id = 10  # 緩和回診(専任）専属業務のセクションID
        kanwa_concurrent_id = 5  # 緩和回診兼務業務のセクションID
        dispensing_section_id = 1  # 調剤室専属業務のセクションID

        #Floor/Flor2/Floor3の値と専属業務IDの対応
        floor_to_section = {
            1:4,#1-2F
            2: 8,    # DI
            3: 5,    # 3階
            4: 6,    # 4階
            5: 7,    # 5階
            6: 9,    # 化療
            8: 1,    # 調剤室
            9: 16,   # 外来
            10: 26,  # 部長
            11: 3,   # 入退院センター
            12: 22,  # RI
            13: 25,  # 課長
            14: 14,  # 医療安全・感染管理
        }

        porifa_members = set(
            self.staff.index[self.staff["ポリファーマシーチーム"]]
        )

        for day in range(1,self.days +1):
            weekday = self._get_weekday(day)
            is_target_day = (
                weekday in (0,1,3)
                and not self._is_holiday(day)
            )

            available_staff = (
                self._get_mode2_available_staff(
                    day, kanwa_primary_id, "AM" if weekday == 3 else "PM"
                )
                if is_target_day
                else []
            )
            if weekday == 1:
                available_staff = [
                    staff for staff in available_staff
                    if self.optimizer.get_period_attendance_status(staff, day, "AM")
                ]

            candidates = []
            thursday_sections = {}

            for staff in available_staff:
                eligible_sections = set(
                    self.get_eligible_sections.get(staff, [])
                )

                if weekday == 0:#月曜
                    # 月曜は調剤室にも配置できる人が対象
                    if dispensing_section_id in eligible_sections:
                        candidates.append(staff)

                elif weekday == 1:
                    #火曜ポリファ開催日は、メンバーを候補から除外
                    if (
                        day ==self.optimizer.porifa_tuesday
                        and staff in porifa_members
                    ):
                        continue
                    candidates.append(staff)

                elif weekday ==3:
                    sections = set()

                    for column in ("Floor","Floor2","Floor3"):
                        floor = self._get_staff_column_value(staff,column)
                        if pd.notna(floor):
                            section = floor_to_section.get(floor)
                            if section is not None:
                                sections.add(section)

                    if dispensing_section_id in eligible_sections:
                        sections.add(dispensing_section_id)

                    sections &= eligible_sections

                    if sections:
                        candidates.append(staff)
                        thursday_sections[staff] = sections

            candidate_set = set(candidates)

            for staff in self.staff.index:
                primary_var = self.shifts[(staff,day,kanwa_primary_id)]
                concurrent_var = self.concurrent_shifts[
                    (staff,day,kanwa_concurrent_id)

                ]

                #専任は火曜の候補者のみ
                if weekday != 1 or staff not in candidate_set:
                    self.model.Add(primary_var == 0)

                #兼務は月曜・木曜の候補者のみ
                if weekday not in (0,3) or staff not in candidate_set:
                    self.model.Add(concurrent_var == 0)

            if not is_target_day:
                continue

            if not candidates:
                print(
                    f"⚠️[緩和回診] Day {day} に候補者がいません"
                    "配置可能なスタッフがいないため、配置を見送ります"
                )
                continue

            if weekday == 1:
                assignment_vars = [
                    self.shifts[(staff, day, kanwa_primary_id)]
                    for staff in candidates
                ]
            else:
                assignment_vars =[
                    self.concurrent_shifts[
                        (staff,day,kanwa_concurrent_id)
                    ]
                    for staff in candidates
                ]

                for staff in candidates:
                    concurrent_var = self.concurrent_shifts[(
                        staff,day,kanwa_concurrent_id
                    )]

                    if weekday == 0:
                        self.model.Add(
                            concurrent_var
                            <= self.shifts[(staff,day,dispensing_section_id)]
                        )
                    else:
                        self.model.Add(
                            concurrent_var
                            <= sum(
                                self.shifts[(staff,day,section)]
                                for section in thursday_sections[staff]
                            )
                        )

            self.model.Add(sum(assignment_vars) == 1)

    def add_porifa_tuesday_concurrent_exclusion(self):
        """ポリファーマシー開催火曜は、メンバーを他の兼務業務に配置しない（#238）。

        開催火曜のメンバーは1日中ポリファーマシー専属になる
        （専属側で配置先をポリファーマシーチームだけに制限済み）。
        監査は当日調剤室に配置されたスタッフだけが対象のため
        従来でも入らなかったが、心不全回診・NST・ICTなどの兼務業務には
        明示的な禁止がなく、配置可能なメンバーなら同じ日に付く可能性が
        あった。そのため開催火曜はメンバーの兼務変数をすべて0にする。
        """
        porifa_tuesday = getattr(self.optimizer, "porifa_tuesday", None)
        if porifa_tuesday is None:
            return
        if "ポリファーマシーチーム" not in self.staff.columns:
            return
        members = self.staff.index[
            self.staff["ポリファーマシーチーム"].fillna(False)
        ]
        for staff in members:
            for section in self.optimizer.concurrent_sections:
                var = self.concurrent_shifts.get((staff, porifa_tuesday, section))
                if var is not None:
                    self.model.Add(var == 0)

    def add_audit_staff(self):
        """
        監査スタッフの配置
        - 当日調剤室に配置されたスタッフの中から1日1人を選ぶ
        - 必ず1名選択される
        - 監査は兼務業務として AM/PM の変数に割り当てる
        - 1日に同じ人が AM と PM の両方に入ることはなく、合計で1名のみとする
        - 当日RI担当の場合は監査PMに割り当てられないようにする
        - 当日緩和ケア担当の場合には監査PMに割り当てられないようにする
        - 月曜の緩和回診担当は、午前を調剤室にするため監査AMにも割り当てない（#74）
        - 監査の公平性を考慮し、過去の割り当て回数に基づいてペナルティを追加する
        - 土曜午前の監査は、当日化療に実配置された調剤室候補から選ぶ
        - 土曜午後の監査は、化療フロアが調剤室にいる場合には化療フロアのスタッフは割り当てられないようにする
        - 7月前半までは0年目のスタッフが監査に割り当てられないようにする
        """
        concurrent_audit_id_AM = 13  # 監査AM兼務業務のセクションID
        concurrent_audit_id_PM = 14  # 監査PM兼務業務のセクションID
        dispensing_section_id = 1  # 調剤室専属業務のセクションID
        ri_concurrent_id = 4  # RI兼務業務のセクションID
        ri_section_id = 22  # RI専属業務（兼務業務だが、eligible_sectionsでは専属業務のセクションIDとして扱われる）のセクションID
        chemo_section_id = 9  # 化療フロア専属業務のセクションID
        palliative_section_id = 10  # 緩和回診(専任）専属業務のセクションID
        palliative_concurrent_id = 5  # 緩和回診兼務業務のセクションID
        
        for day in range(1, self.days + 1):
            # 曜日、祝日、前日祝日を取得
            weekday = self._get_weekday(day)
            is_holiday = self._is_holiday(day)
            is_sunday = weekday == 6
            is_saturday = weekday == 5
            is_palliative_floor = False  # 緩和回診フロアに配置可能かどうかのフラグ
            prev_day_is_holiday = day > 1 and self._is_holiday(day - 1)
            
            if is_sunday or is_holiday:
                # 日曜祝日は監査を配置しない
                for staff in self.staff.index:
                    self.model.Add(self.concurrent_shifts[(staff, day, concurrent_audit_id_AM)] == 0)
                    self.model.Add(self.concurrent_shifts[(staff, day, concurrent_audit_id_PM)] == 0)
                continue
            
            is_july_early = (self.month >= 4 and self.month <= 7 and day <= 15)  # 4-7月の前半までの期間を判定するフラグ
            
            # 監査候補者と、土曜日のAM監査で使用するフロア別候補者を保持する。
            # candidate_staff_ids は調剤室に配置可能な全候補者であり、化療・非化療の
            # リストは後続の土曜日ルールで候補範囲を絞り込むために使用する。
            candidate_staff_ids = []#監査候補者
            chemo_candidate_staff_ids = [] # 化療フロアの監査候補者
            non_chemo_candidate_staff_ids = [] # 非化療フロアの監査候補者
            audit_vars_am = []
            audit_vars_pm = []
            chemo_dispensing_vars = []
            palliative_vars = []
            non_chemo_audit_vars_am = []
            chemo_audit_vars_pm = []
            dispensing_vars = []
            ri_vars = []

            for staff in self.staff.index:
                is_ri_floor = 22 in self.eligible_sections.get(staff, [])# RI兼務業務に配置可能かどうかのフラグ(使用IDはeligivle_sections使用の関係で専属業務のID)
                is_chemo_floor = 9 in self.eligible_sections.get(staff, [])# 化療フロアに配置可能かどうかのフラグ
                is_palliative_floor = palliative_section_id in self.eligible_sections.get(staff, [])# 緩和回診兼務業務に配置可能かどうかのフラグ
                print(f"Staff {staff} is_ri_floor: {is_ri_floor}, is_chemo_floor: {is_chemo_floor}, is_palliative_floor: {is_palliative_floor}")
                
                
                assign_var_AM = self.concurrent_shifts[(staff, day, concurrent_audit_id_AM)]
                assign_var_PM = self.concurrent_shifts[(staff, day, concurrent_audit_id_PM)]
                
                #4-7月前半
                if is_july_early :
                    sync_value = self.staff.loc[staff, '同期変数']
                    if pd.notna(sync_value) and sync_value == 0:
                        self.model.Add(assign_var_AM == 0)
                        self.model.Add(assign_var_PM == 0)
                        continue
                    
                if dispensing_section_id not in self.eligible_sections[staff]:
                    self.model.Add(assign_var_AM == 0)
                    self.model.Add(assign_var_PM == 0)
                    continue

                dispensing_var = self.shifts.get((staff, day, dispensing_section_id))
                
                #当日の化学療法配置を取得する
                chemo_dispensing_var = (
                    self.concurrent_shifts[(staff, day, 11)] if is_saturday
                    else self.shifts.get((staff, day, chemo_section_id))
                )
                if (dispensing_var is None) and (chemo_dispensing_var is None):
                    self.model.Add(assign_var_AM == 0)
                    self.model.Add(assign_var_PM == 0)
                    continue
                    
                #当日のRI配置を取得
                ri_var = self.concurrent_shifts.get((staff, day, ri_concurrent_id))
                # 当日RI配置が存在し、かつRIフロアの場合はPMの監査に割り当てられないように制約を追加する。
                if is_ri_floor and ri_var is not None:
                    self.model.Add(assign_var_PM == 0).OnlyEnforceIf(ri_var)
                
                #当日の緩和回診配置を取得
                palliative_var = self.concurrent_shifts.get((staff, day, palliative_concurrent_id))
                # 当日緩和回診担当の場合は午後の監査に割り当てない。
                # 月曜は午前に調剤室へ配置する決まり（#74）のため、
                # 午前の監査にも割り当てない（午前の監査が入ると
                # 調剤室が午後表示にずれてしまう）。
                if is_palliative_floor and palliative_var is not None:
                    self.model.Add(assign_var_PM == 0).OnlyEnforceIf(palliative_var)
                    if weekday == 0:
                        self.model.Add(assign_var_AM == 0).OnlyEnforceIf(palliative_var)
                    
                candidate_staff_ids.append(staff)
                if dispensing_var is not None:
                    dispensing_vars.append(dispensing_var)
                else:
                    no_dispensing_var = self.model.NewBoolVar(f'no_dispensing_{staff}_{day}')
                    self.model.Add(no_dispensing_var == 0)
                    dispensing_vars.append(no_dispensing_var)
                if is_chemo_floor:
                    chemo_candidate_staff_ids.append(staff)
                else:
                    non_chemo_candidate_staff_ids.append(staff)

                if is_chemo_floor:
                    chemo_dispensing_vars.append(dispensing_var)
                    chemo_audit_vars_pm.append(assign_var_PM)
                else:
                    non_chemo_audit_vars_am.append(assign_var_AM)
                
                
                
                if is_saturday and not is_holiday:
                    # 土曜AMは化療、PMは調剤室の当日配置を参照する。
                    if chemo_dispensing_var is not None:
                        self.model.Add(assign_var_AM <= chemo_dispensing_var)
                    else:
                        self.model.Add(assign_var_AM == 0)
                    if dispensing_var is not None:
                        self.model.Add(assign_var_PM <= dispensing_var)
                    else:
                        self.model.Add(assign_var_PM == 0)
                    self.model.Add(assign_var_AM + assign_var_PM <= 1)
                elif dispensing_var is not None:
                    # 平日・土曜以外は当日の調剤室配置者だけを監査候補にする。
                    self.model.Add(assign_var_AM <= dispensing_var)
                    self.model.Add(assign_var_PM <= dispensing_var)
                    self.model.Add(assign_var_AM + assign_var_PM <= dispensing_var)
                else:
                    self.model.Add(assign_var_AM == 0)
                    self.model.Add(assign_var_PM == 0)
                
                audit_vars_am.append(assign_var_AM)
                audit_vars_pm.append(assign_var_PM)

            if candidate_staff_ids:
                if is_saturday and not is_holiday:
                    # 土曜午前は、当日実際に化学療法に配置されたスタッフに限定
                    chemo_assigned_vars = [
                        self.concurrent_shifts[(staff, day, 11)]
                        for staff in candidate_staff_ids
                        if self.shifts.get((staff, day, chemo_section_id)) is not None
                    ]
                    any_chemo_assigned = self.model.NewBoolVar(f'any_chemo_assigned_{day}')

                    if chemo_assigned_vars:
                        self.model.AddMaxEquality(any_chemo_assigned, chemo_assigned_vars)
                    else:
                        self.model.Add(any_chemo_assigned == 0)
                    
                    for staff in candidate_staff_ids:
                        assign_var_am = self.concurrent_shifts[(staff, day, concurrent_audit_id_AM)]#土曜午前
                        chemo_assignment_var = self.concurrent_shifts[(staff, day, 11)]
                        staff_is_chemo_floor = chemo_section_id in self.eligible_sections.get(staff, [])

                        if staff_is_chemo_floor and chemo_assignment_var is not None:#当日化学療法に配置されている場合
                            print(f"Day{day}: Staff{staff} は当日化学療法に配置されている")
                            self.model.Add(assign_var_am <= chemo_assignment_var)
                        else:
                            self.model.Add(assign_var_am == 0)
                            

                    # 化療配置者がいる場合のみ、土曜午前の監査を1名選択する。
                    self.model.Add(sum(audit_vars_am) == 1).OnlyEnforceIf(any_chemo_assigned)
                    self.model.Add(sum(audit_vars_am) == 0).OnlyEnforceIf(any_chemo_assigned.Not())

                    # 土曜午後は当日実際に調剤室に配置されたスタッフから選ぶ
                    # ここは既存の `assign_var_PM <= dispensing_var` によって実際の配置を参照している
                any_audit_schedulable = self.model.NewBoolVar(
                    f'any_audit_schedulable_{day}'
                )
                self.model.AddMaxEquality(any_audit_schedulable, dispensing_vars)
                if not (is_saturday and not is_holiday):
                    self.model.Add(sum(audit_vars_am) == 1).OnlyEnforceIf(any_audit_schedulable)
                    self.model.Add(sum(audit_vars_am) == 0).OnlyEnforceIf(any_audit_schedulable.Not())
                self.model.Add(sum(audit_vars_pm) == 1).OnlyEnforceIf(any_audit_schedulable)
                self.model.Add(sum(audit_vars_pm) == 0).OnlyEnforceIf(any_audit_schedulable.Not())
                print(f"Day{day}: 監査候補={candidate_staff_ids} から 1 人を選択")
            else:
                print(f"Day{day}: 監査候補がいないため 0 人とする")
                for staff in self.staff.index:
                    self.model.Add(self.concurrent_shifts[(staff, day, concurrent_audit_id_AM)] == 0)
                    self.model.Add(self.concurrent_shifts[(staff, day, concurrent_audit_id_PM)] == 0)
    
    def add_audit_fairness_penalties(self):
        """
        監査の公平性ペナルティ

        4〜7月は0年目（同期変数=0）のスタッフを公平性の算出から
        除外する（#34）。0年目は7月前半まで監査に割り当てられないため、
        算出に含めると最小回数が0に張り付き、公平性が正しく効かない。
        割当の除外は7月前半までだが、公平性の除外は7月末まで
        （月全体）とする決まり。
        """
        audit_section_ids = (13,14)  # 監査AM兼務業務のセクションIDと監査PM兼務業務のセクションID
        dispending_section_id = 1  # 調剤室専属業務のセクションID

        eligible_staff = [
            staff for staff in self.staff.index
            if dispending_section_id in self.eligible_sections.get(staff,[])
        ]
        if 4 <= self.month <= 7 and "同期変数" in self.staff.columns:
            eligible_staff = [
                staff
                for staff in eligible_staff
                if not (
                    pd.notna(self.staff.loc[staff, "同期変数"])
                    and self.staff.loc[staff, "同期変数"] == 0
                )
            ]
        if len(eligible_staff) < 2:
            print("⚠️ 監査の公平性ペナルティを計算するには、調剤室に対応可能なスタッフが2名以上必要です。")
            return []
        
        audit_counts = {
            staff: sum(
                self.concurrent_shifts[(staff, day, section)]
                for day in range(1, self.days + 1)
                for section in audit_section_ids
            )
            for staff in eligible_staff
        }
        
        max_audit_count = self.model.NewIntVar(0,2 * self.days,f'max_audit_count')
        min_audit_count = self.model.NewIntVar(0,2 * self.days,f'min_audit_count')
        spread = self.model.NewIntVar(0,2 * self.days,f'audit_spread')
        
        self.model.AddMaxEquality(max_audit_count,audit_counts.values())
        self.model.AddMinEquality(min_audit_count,audit_counts.values())
        self.model.Add(spread == max_audit_count - min_audit_count)
        
        return [spread]  # 監査の公平性ペナルティとして、最大割り当て数と最小割り当て数の差を返す
    
    def add_selected_porifa_friday(self):
        """
        ポリファーマシーチームの金曜日
        """
        porifa_section_id = 10#ポリファーマシーチームの兼務業務のセクションID
        team_column = "ポリファーマシーチーム"
        
        if team_column not in self.staff.columns:
            raise KeyError(f"スタッフ情報に '{team_column}' 列がありません")
        
        for staff in self.staff.index:
            for day in range(1,self.days +1):
                var = self.concurrent_shifts.get(
                    (staff,day,porifa_section_id)
                )
                if var is None:
                    raise KeyError(
                        f"ポリファーマシー兼務変数がありません:{staff},{day}"
                    )
                    
                self.model.Add(
                    var == int(
                        bool(self.staff.loc[staff, team_column])
                        and day == self.optimizer.porifa_friday
                    )
                )
    
    def add_mode2_ri(self):
        """確定済みの出勤表に基づいてRI兼務を配置する。"""
        eligible_section_id = 22# RI専属
        concurrent_section_id = 4#兼務業務のID
        penalties = []

        for day in range(1, self.days + 1):
            is_target_day = (
                self._get_weekday(day) != 6
                and not self._is_holiday(day)
            )
            available_staff = (
                self._get_mode2_available_staff(day, eligible_section_id, "PM")
                if is_target_day
                else []
            )

            if available_staff:
                best_priority = min(
                    self.get_ri_priority(staff)
                    for staff in available_staff
                )
                candidates = {
                    staff for staff in available_staff
                    if self.get_ri_priority(staff) == best_priority
                }
            else:
                candidates = set()
                if is_target_day:
                    print(f"Day{day}: RIに配置可能なスタッフがいません")

            for staff in self.staff.index:
                if staff not in candidates:
                    self.model.Add(
                        self.concurrent_shifts[
                            (staff, day, concurrent_section_id)
                        ] == 0
                    )

            if candidates:
                assignment_vars = [
                    self.concurrent_shifts[
                        (staff, day, concurrent_section_id)
                    ]
                    for staff in available_staff
                    if staff in candidates
                ]
                self.model.Add(sum(assignment_vars) <= 1)

                shortage = self.model.NewBoolVar(f"ri_shortage_{day}")
                self.model.Add(shortage == 1 - sum(assignment_vars))
                penalties.append(shortage)

        if penalties:
            self.optimizer.register_objective_term(
                "ri_shortage",
                100 * sum(penalties),
            )