import numbers 
import jpholiday
from optimizer.mode2.concurrent_shift import MeetingConstraints
from optimizer.mode2.concurrent_shift.concurrent_constraints import ConcurrentConstraints
from config.section_configs import make_section_configs
from optimizer.method.base_constraint import BaseConstraint

class WeeklyPlacementOptimizer(BaseConstraint):
    def __init__(self,model,optimizer):
        super().__init__(model,optimizer)
        self.mode1_attendance_list = optimizer.mode1_attendance_list
        

    """勤務に関する基本制約"""
    def apply(self):
        self.eligible_sections = self.get_eligible_sections
        self.apply_exclusive_assignment()
        self.add_daily_staffing_targets()
        
    #専属業務を1日１つ割り当てる
    def apply_exclusive_assignment(self):
        """専属業務を1日1つ割り当てる。

        - 通常の出勤日は、割り当て可能な実配置セクションの中から
          ちょうど1つを割り当てる。研修（28）・学会（29）は全員に
          割り当て可能として登録されているため、配置先のない
          出勤者の置き場になっていたので、通常日の割り当て先からは
          除外する。
        - 研修・学会希望の日は、そのセクション自体を専属業務として
          必ず割り当てる。mode2 では研修・学会の日を休み扱いとして
          きたため、希望者は週間予定表のどこにも表示されなかった。
          希望がある場合は曜日・祝日・ポリファーマシー等の
          絞り込みの対象外とする。配置人数の目標には数えない
          （人数目標は実配置セクションにのみ設定されている）。
        """
        placement_sections = [
            section
            for section in self.primary_sections
            if section not in {0,17}
        ]

        porifa_members = set(
            self.staff.index[self.staff["ポリファーマシーチーム"]]
        )

        for staff in self.staff.index:
            for day in range(1, self.days + 1):
                is_assignment_day = self.optimizer.get_attendance_status(staff, day)

                # 当日の希望が研修（コード6）・学会（コード11）なら、
                # そのセクションを専属業務とする
                hope_value = self._get_hope_value(staff, day, default=7)
                if self._hope_matches(hope_value, {6}):
                    training_section = 28  # 研修
                elif self._hope_matches(hope_value, {11}):
                    training_section = 29  # 学会
                else:
                    training_section = None

                if training_section is not None:
                    eligible_sections = [training_section]
                    is_sunday_manager = False
                else:
                    # 実習（20）とマスター管理（21）は希望入力
                    # どおりにのみ配置するため、専属業務の候補から
                    # 除外する（#365。除外しないと希望が無くても
                    # ソルバーが置き場として選んでしまう）
                    eligible_sections = [
                        section
                        for section in self.get_eligible_sections.get(staff,[])
                        if section in placement_sections
                        and section not in {12, 13, 18, 19, 20, 21, 22, 24, 27}
                        and section not in {28, 29}
                    ]

                    # 日曜日は課長（セクション25に配置可能なスタッフ）を
                    # 専属業務に配置しない（#38）。出勤していても専属業務は割り当てず、
                    # 下の「1日1つ割り当てる」制約の対象からも外す。
                    # ただし当日に出勤希望（出・AM出・PM出）がある場合は
                    # 通常どおり配置可能とする（本人の追加指示 2026-11-30）
                    is_sunday_manager = (
                        self._get_weekday(day) == 6
                        and 25 in eligible_sections
                        and not self._hope_matches(
                            self._get_hope_value(staff, day, default=7), {1, 9, 10}
                        )
                    )
                    if is_sunday_manager:
                        eligible_sections = []

                    if self._get_weekday(day) == 6 or self._is_holiday(day):
                        if 14 in eligible_sections:
                            eligible_sections = [14]
                        elif 26 in eligible_sections:
                            eligible_sections = [26]
                        elif 25 in eligible_sections:
                            eligible_sections = [25]
                        elif 1 in eligible_sections:
                            eligible_sections = [1]
                        else:
                            eligible_sections = [
                                section for section in eligible_sections
                                if section in {3, 4, 5, 6, 7, 8, 9, 14, 16}
                            ]

                    # 部長（26）と医療安全・感染管理（14）の両方に
                    # 配置できる人は、曜日によらず医療安全・感染管理へ
                    # 入れる（#278）。実物の週間予定表に部長行が無いため
                    # 部長配置自体をやめる。医療安全・感染管理には
                    # 配置目標人数が無いため、優先を付けないと連日
                    # 「部長」側が選ばれ、医療安全・感染管理が空欄に
                    # なっていた。14に入れない人だけ26を残す。
                    if 14 in eligible_sections:
                        eligible_sections = [
                            section for section in eligible_sections
                            if section != 26
                        ]

                    if day==self.optimizer.porifa_tuesday:
                        if staff in porifa_members:
                            eligible_sections = [
                                section for section in eligible_sections if section == 11
                            ]
                        else:
                            eligible_sections = [
                                section for section in eligible_sections if section !=11
                            ]
                    else:
                        eligible_sections = [
                            section for section in eligible_sections if section != 11
                        ]
                    if self._get_weekday(day) == 5 and not self._is_holiday(day):
                        eligible_sections = [
                            section for section in eligible_sections if section != 9
                        ]

                assignment_vars = [
                    self.shifts[(staff,day,section)]
                    for section in eligible_sections
                    if (staff,day,section) in self.shifts
                ]

                self.model.Add(
                    sum(assignment_vars)
                    == int(
                        (is_assignment_day or training_section is not None)
                        and not is_sunday_manager
                    )
                )

                # 専属業務の割り当てができないセクションの変数を0に設定
                #担当以外の専属業務が割り当てられないように
                eligible_sections_set = set(eligible_sections)
                ineligible_assignemet_vars = [
                    self.shifts[(staff, day, section)]
                    for section in placement_sections
                    if section not in eligible_sections_set
                ]
                self.model.Add(sum(ineligible_assignemet_vars) == 0)

    def _add_staffing_target(self, day, label, count, target):
        bound = len(self.staff) + target
        shortage = self.model.NewIntVar(0, target, f"staffing_shortage_{label}_{day}")
        excess = self.model.NewIntVar(0, bound, f"staffing_excess_{label}_{day}")
        self.model.Add(count - target == excess - shortage)
        self.optimizer.register_objective_term(
            f"staffing_{label}_{day}", 10000 * (shortage + excess)
        )
        self.optimizer.staffing_shortages.append((day, label, shortage, target))
        self.optimizer.staffing_excesses.append((day, label, excess, target))

    def add_daily_staffing_targets(self):
        self.optimizer.staffing_shortages = []
        self.optimizer.staffing_excesses = []
        eligible_sections_map = getattr(
            self, "eligible_sections", None
        ) or self.get_eligible_sections
        porifa_members = (
            set(self.staff.index[self.staff["ポリファーマシーチーム"]])
            if "ポリファーマシーチーム" in self.staff.columns
            else set()
        )
        porifa_tuesday = getattr(self.optimizer, "porifa_tuesday", None)
        section_targets = {
            "1-2F": 4,
            "3F": 5,
            "4F": 6,
            "5F": 7,
            "化療": 9,
            "DI": 8,
            "入退院センター": 3,
        }
        for day in range(1, self.days + 1):
            weekday = self._get_weekday(day)
            if weekday == 6 or self._is_holiday(day):
                continue
            previous_holiday = day > 1 and self._is_holiday(day - 1)
            di_target = 2 if weekday == 0 else 1
            if self.month in {1, 7, 9, 11} and day > self.days - 5:
                di_target = 2
            chemo_target = 2 if weekday == 5 else 4
            if weekday != 5 and any(
                self._hope_matches(self._get_hope_value(staff, day, default=7), {3})
                and 6 in {
                    self._get_staff_column_value(staff, column)
                    for column in ("Floor", "Floor2", "Floor3")
                }
                for staff in self.staff.index
            ):
                chemo_target = 3
            targets = {
                "1-2F": 3,
                "3F": 5 if weekday == 1 else 4,
                "4F": 5 if weekday == 0 else 4,
                "5F": 5 if weekday in (0, 2) or (weekday == 1 and previous_holiday) else 4,
                "化療": chemo_target,
                "DI": di_target,
                "入退院センター": 1,
            }
            for label, section in section_targets.items():
                for period in ("AM", "PM"):
                    counted_staff = []
                    chemo_available = 0
                    for staff in self.staff.index:
                        if not self.optimizer.get_period_attendance_status(staff, day, period):
                            continue
                        if section == 3 and weekday == 5 and period == "PM":
                            continue
                        assigned = (
                            self.concurrent_shifts[(staff, day, 11)]
                            if section == 9 and weekday == 5
                            else self.shifts[(staff, day, section)]
                        )
                        counted = self.model.NewBoolVar(
                            f"staffing_count_{staff}_{day}_{section}_{period}"
                        )
                        master = self.optimizer.master_shifts[(staff, day, period)]
                        if section == 9 and weekday == 5 and period == "PM":
                            self.model.Add(counted == assigned)
                        else:
                            self.model.Add(counted <= assigned)
                            self.model.Add(counted + master <= 1)
                            self.model.Add(counted >= assigned - master)
                        counted_staff.append(counted)
                        if section == 9 and weekday != 5:
                            # 平日の化療配置可能人数（ポリファーマシー実施日の
                            # 担当者は専属がポリファのみになるため数えない）
                            if 9 in eligible_sections_map.get(staff, []) and not (
                                day == porifa_tuesday and staff in porifa_members
                            ):
                                chemo_available += 1
                    if section == 3 and weekday == 5 and period == "PM":
                        # 土曜PMは入退院センターの配置対象外で、上記の
                        # 集計からも除外している。目標だけ登録すると
                        # 常に不足になるため、目標も登録しない（#156）。
                        continue
                    self._add_staffing_target(
                        day, f"{label}_{period}", sum(counted_staff), targets[label]
                    )
                    if (
                        section == 9
                        and weekday != 5
                        and chemo_available >= targets[label]
                    ):
                        # 配置可能な人数が目標以上いる日は、化療の最低人数
                        # （平日4名・育休該当者がいる日は3名）を必ず満たす。
                        # 候補が目標未満の日はソフト目標のままにする。
                        self.model.Add(sum(counted_staff) >= targets[label])

            required_members = [
                staff for staff in self.staff.index
                if self._is_enabled_value(self._get_staff_column_value(staff, "必須メンバー"))
                and 4 in self.eligible_sections.get(staff, [])
            ]
            member_shortage = self.model.NewBoolVar(f"required_12f_shortage_{day}")
            self.model.Add(
                sum(self.shifts[(staff, day, 4)] for staff in required_members)
                + member_shortage >= 1
            )
            self.optimizer.register_objective_term(
                f"required_12f_{day}", 10000 * member_shortage
            )
            self.optimizer.staffing_shortages.append(
                (day, "1-2F必須メンバー", member_shortage, 1)
            )

            morning = []
            afternoon = []
            for staff in self.staff.index:
                dispensing = self.shifts[(staff, day, 1)]
                admission = self.shifts[(staff, day, 3)]
                for period, counts in (
                    ("AM", morning), ("PM", afternoon)
                ):
                    if not self.optimizer.get_period_attendance_status(staff, day, period):
                        continue
                    base_sections = [dispensing, admission]
                    busy_sections = [2] if period == "AM" else [1, 3, 4, 8, 9, 12, 15]
                    if (weekday == 0 and period == "PM") or (
                        weekday == 3 and period == "AM"
                    ):
                        busy_sections.append(5)
                    if weekday == 4 and period == "PM":
                        busy_sections.append(10)
                        if 15 <= day <= 21:
                            busy_sections.append(7)
                    if weekday == 5 and period == "PM":
                        busy_sections.append(11)
                    busy = self.model.NewBoolVar(f"dispensing_busy_{staff}_{day}_{period}")
                    self.model.AddMaxEquality(
                        busy,
                        [self.concurrent_shifts[(staff, day, section)] for section in busy_sections]
                        + [self.optimizer.master_shifts[(staff, day, period)]],
                    )
                    counted = self.model.NewBoolVar(f"dispensing_count_{staff}_{day}_{period}")
                    self.model.Add(counted <= sum(base_sections))
                    self.model.Add(counted + busy <= 1)
                    self.model.Add(counted >= sum(base_sections) - busy)
                    counts.append(counted)
            if weekday == 4:
                am_target, pm_target = (7, 6) if (day - 1) // 7 % 2 == 0 else (6, 5)
            elif weekday == 5:
                am_target, pm_target = 6, 5
            else:
                am_target = pm_target = 7
            self._add_staffing_target(day, "調剤AM", sum(morning), am_target)
            self._add_staffing_target(day, "調剤PM", sum(afternoon), pm_target)