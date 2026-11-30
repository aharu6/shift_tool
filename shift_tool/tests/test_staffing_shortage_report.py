"""配置不足レポート（#156）のテスト。

mode2 の配置目標に対する不足を、週間予定表と同じフォルダへ
レポートとして出力する機能を検証する。
- レポート行の組み立て（build_staffing_shortage_rows）:
  不足のある項目だけが残り、ラベルがフロアと時間帯に分かれ、
  配置人数 = 必要人数 − 不足数 になること。並び順も確認する。
- レポートの書き出し（CalendarCreator.mk_staffing_shortage_report）:
  不足がある場合だけファイルができ、内容が一致すること。
"""
import sys
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from create_calender import CalendarCreator
from optimizer.mode2.mode2 import build_staffing_shortage_rows


class _FakeSolver:
    """変数名から不足数を返すだけの solver 代替。"""

    def __init__(self, values):
        self._values = values

    def Value(self, variable):
        return self._values[variable]


class _FakeOptimizer:
    year = 2026
    month = 12

    def __init__(self, shortages):
        self.staffing_shortages = shortages


def test_build_rows_keeps_only_shortages_and_splits_label():
    optimizer = _FakeOptimizer([
        (2, "化療_PM", "chemo_pm", 4),
        (1, "DI_AM", "di_am", 1),
        (1, "DI_PM", "di_pm", 1),
        (3, "1-2F必須メンバー", "member", 1),
        (1, "調剤PM", "dispensing_pm", 5),
    ])
    solver = _FakeSolver(
        {"chemo_pm": 1, "di_am": 0, "di_pm": 1, "member": 1,
         "dispensing_pm": 1}
    )

    rows = build_staffing_shortage_rows(optimizer, solver)

    # 不足0の DI_AM は含まれない。並びは日付→フロア→AM/PM。
    assert rows == [
        {
            "日付": "12/01", "曜日": "火曜日", "フロア": "調剤",
            "時間帯": "PM", "必要人数": 5, "配置人数": 4, "不足数": 1,
        },
        {
            "日付": "12/01", "曜日": "火曜日", "フロア": "DI",
            "時間帯": "PM", "必要人数": 1, "配置人数": 0, "不足数": 1,
        },
        {
            "日付": "12/02", "曜日": "水曜日", "フロア": "化療",
            "時間帯": "PM", "必要人数": 4, "配置人数": 3, "不足数": 1,
        },
        {
            "日付": "12/03", "曜日": "木曜日", "フロア": "1-2F必須メンバー",
            "時間帯": "", "必要人数": 1, "配置人数": 0, "不足数": 1,
        },
    ]


def test_report_file_written_only_when_shortages_exist(tmp_path):
    rows = [
        {
            "日付": "12/01", "曜日": "火曜日", "フロア": "DI",
            "時間帯": "PM", "必要人数": 1, "配置人数": 0, "不足数": 1,
        },
    ]

    report_file = CalendarCreator.mk_staffing_shortage_report(
        rows, 2026, 12, tmp_path
    )

    assert report_file == tmp_path / "配置不足レポート_2026_12.xlsx"
    written = pd.read_excel(report_file)
    assert written.to_dict("records") == rows

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    assert (
        CalendarCreator.mk_staffing_shortage_report([], 2026, 12, empty_dir)
        is None
    )
    assert list(empty_dir.iterdir()) == []
