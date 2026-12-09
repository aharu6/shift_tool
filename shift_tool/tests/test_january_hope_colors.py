"""1月希望表の色区別（#326）のテスト。

1月作成時、希望表の1月1〜3日は「赤字=本人の希望、黒字=12月の決定の
転記」として区別する。ここではフォント色の読み取りと、黒字セルから
固定データ（carryover）を組み立てる処理を検証する。
"""
import openpyxl
import pandas as pd
import pytest
from openpyxl.styles import Font

from get_previous_data import GetPreviousData

RED = Font(color="FFFF0000")
BLACK = Font(color="FF000000")


def _write_hope_file(path, rows):
    """希望表の並び（1行目見出し・2行目読み飛ばし・3行目からスタッフ、
    B列が名前、C列から日付）で小さな希望表を作る。

    rows: [(名前, {日: (記号, フォント)})]
    """
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.cell(row=1, column=2, value="1月")
    for day in (1, 2, 3):
        sheet.cell(row=1, column=2 + day, value=day)
    sheet.cell(row=2, column=2, value="指定休：11日")
    for offset, (name, cells) in enumerate(rows):
        row = 3 + offset
        sheet.cell(row=row, column=2, value=name)
        for day, (mark, font) in cells.items():
            cell = sheet.cell(row=row, column=2 + day, value=mark)
            cell.font = font
    workbook.save(path)


def test_read_hope_font_colors(tmp_path):
    """赤字・黒字の区別と、空欄セルが対象外になることを確認する。"""
    path = tmp_path / "hope.xlsx"
    _write_hope_file(path, [
        ("StaffA", {1: ("◎", BLACK), 2: ("指", RED)}),
        ("StaffB", {1: ("◎", BLACK)}),
    ])
    entries = GetPreviousData._read_hope_font_colors(path)
    assert entries[("StaffA", 1)] == ("◎", False)
    assert entries[("StaffA", 2)] == ("指", True)
    assert entries[("StaffB", 1)] == ("◎", False)
    assert ("StaffB", 2) not in entries


def test_build_carryover_from_black_cells(tmp_path):
    """黒字だけが固定データになり、赤字は希望として残ることを確認する。"""
    path = tmp_path / "hope.xlsx"
    _write_hope_file(path, [
        ("StaffA", {1: ("◎", BLACK), 2: ("指", RED), 3: ("AM出PM指", BLACK)}),
        ("StaffB", {1: ("◎", BLACK), 2: ("出", BLACK)}),
        ("StaffC", {1: ("指", BLACK), 3: ("○", BLACK)}),
    ])
    carryover, black_cells = GetPreviousData._build_hope_color_carryover(
        path, ["StaffA", "StaffB", "StaffC"]
    )
    assert carryover["partial"] is True
    assert carryover["attendance"][("StaffA", 1)] is True
    assert carryover["attendance"][("StaffB", 1)] is True
    assert carryover["attendance"][("StaffC", 1)] is False
    assert carryover["attendance"][("StaffB", 2)] is True
    assert carryover["attendance"][("StaffC", 3)] is False
    # 半日記号は時間帯まで固定する
    assert carryover["period_attendance"][("StaffA", 3)] == (True, False)
    assert carryover["attendance"][("StaffA", 3)] is True
    # 黒字の当直2名がペアとして固定される
    assert carryover["oncall_pairs"] == {1: ("StaffA", "StaffB")}
    # 赤字の指（StaffAの2日）は固定データにも黒字セルにも入らない
    assert ("StaffA", 2) not in carryover["attendance"]
    assert ("StaffA", 2) not in black_cells
    assert ("StaffA", 1) in black_cells


def test_build_carryover_rejects_single_oncall(tmp_path):
    """黒字の当直が1名だけの日は、ペアにならないためエラーにする。"""
    path = tmp_path / "hope.xlsx"
    _write_hope_file(path, [
        ("StaffA", {1: ("◎", BLACK)}),
        ("StaffB", {1: ("出", BLACK)}),
    ])
    with pytest.raises(ValueError, match="2名になっていません"):
        GetPreviousData._build_hope_color_carryover(path, ["StaffA", "StaffB"])


def test_build_carryover_returns_none_without_black(tmp_path):
    """黒字セルが無ければ carryover は作らない（現行どおりに倒す）。"""
    path = tmp_path / "hope.xlsx"
    _write_hope_file(path, [
        ("StaffA", {1: ("指", RED)}),
    ])
    carryover, black_cells = GetPreviousData._build_hope_color_carryover(
        path, ["StaffA"]
    )
    assert carryover is None
    assert black_cells == set()


def test_fixed_pair_exempt_from_pairing_bans():
    """引き継ぎで固定されたペアは、同フロア・異性の禁止制約の対象外。

    年末年始のペアは通常のルールを人の判断で上書きして決められている
    場合があるため、決定済みのペアを禁止すると再現できなくなる（#326）。
    """
    from types import SimpleNamespace

    from ortools.sat.python import cp_model

    from optimizer.mode1.night_shift.oncall_constraints import OncallConstraints

    def build(carryover):
        constraint = OncallConstraints.__new__(OncallConstraints)
        constraint.model = cp_model.CpModel()
        constraint.days = 1
        # 同フロア（3）・異性（W/M）のペアを用意する
        constraint.staff = pd.DataFrame(
            {"Floor": [3, 3], "Sex": ["W", "M"]}, index=["StaffA", "StaffB"]
        )
        pair_var = constraint.model.NewBoolVar("pair")
        constraint.optimizer = SimpleNamespace(
            get_oncall_pair=lambda s1, s2, day: pair_var,
            previous_december_carryover=carryover,
        )
        constraint.add_oncall_paring_constraints()
        constraint.oncall_paring_floor()
        return constraint, pair_var

    # 固定ペアあり: 禁止されず、ペアを成立させられる
    constraint, pair_var = build({"oncall_pairs": {1: ("StaffA", "StaffB")}})
    constraint.model.Add(pair_var == 1)
    assert cp_model.CpSolver().Solve(constraint.model) == cp_model.OPTIMAL

    # 固定ペアなし（対照）: 同フロア・異性のため禁止され、成立させられない
    constraint, pair_var = build(None)
    constraint.model.Add(pair_var == 1)
    assert cp_model.CpSolver().Solve(constraint.model) == cp_model.INFEASIBLE


def test_year_end_rule_exempts_carryover_fixed_days():
    """引き継ぎで固定された日は、前年の年末年始ルールの対象外（#326）。

    前年1月1日に出勤した人は、通常は今年の1月1日を休みに固定される。
    しかし12月からの引き継ぎで1月1日が決定済みの場合は、
    ルールより決定内容を優先し、休み固定を付けない。
    """
    from types import SimpleNamespace

    from ortools.sat.python import cp_model

    from optimizer.mode1.primary_shift.work_constraints import WorkConstraints

    def build(carryover):
        constraint = WorkConstraints.__new__(WorkConstraints)
        constraint.model = cp_model.CpModel()
        constraint.year = 2027
        constraint.month = 1
        constraint.previous_year_december_30_staff = set()
        constraint.previous_december_31_staff = set()
        constraint.previous_january_1_staff = {"StaffA"}
        constraint.previous_january_2_staff = set()
        constraint.previous_january_3_staff = set()
        constraint.optimizer = SimpleNamespace(
            previous_december_carryover=carryover
        )
        work_var = constraint.model.NewBoolVar("work")
        # 希望なし（7=なし）で呼び出す
        constraint._is_year_end_or_new_year(
            1, "StaffA", work_var, 7, {1, 8, 9, 10}
        )
        return constraint, work_var

    # 引き継ぎで固定された日: 休み固定が付かず、出勤を選べる
    constraint, work_var = build({"attendance": {("StaffA", 1): True}})
    constraint.model.Add(work_var == 1)
    assert cp_model.CpSolver().Solve(constraint.model) == cp_model.OPTIMAL
    assert ("StaffA", 1) not in getattr(constraint, "_fixed_off_days", set())

    # 引き継ぎなし（対照）: 前年出勤者は休みに固定され、出勤を選べない
    constraint, work_var = build(None)
    constraint.model.Add(work_var == 1)
    assert cp_model.CpSolver().Solve(constraint.model) == cp_model.INFEASIBLE


def test_carryover_fixed_day_detection():
    """引き継ぎで固定された日の判定（#326）。

    引き継ぎの勤務固定に含まれる日だけが「固定された日」になり、
    引き継ぎ自体がない場合はどの日も固定扱いにならない。
    人数目標（祝日の人数一致）の免除判定に使う。
    """
    from types import SimpleNamespace

    from optimizer.mode1.primary_shift.work_constraints import WorkConstraints

    def build(carryover):
        constraint = WorkConstraints.__new__(WorkConstraints)
        constraint.optimizer = SimpleNamespace(
            previous_december_carryover=carryover
        )
        return constraint

    constraint = build(
        {"attendance": {("StaffA", 1): True, ("StaffB", 2): False}}
    )
    assert constraint._is_carryover_fixed_day(1)
    assert constraint._is_carryover_fixed_day(2)
    assert not constraint._is_carryover_fixed_day(3)

    constraint = build(None)
    assert not constraint._is_carryover_fixed_day(1)
    assert constraint._get_carryover_fixed_attendance() == {}
