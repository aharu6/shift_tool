import calendar
import random
import subprocess
import sys
from optimizer.mode1.mode1 import Mode1Optimizer
from optimizer.mode1.shift_optimizer import ShiftOptimizer
from tkinter import filedialog
from ortools.sat.python import cp_model
from required_staff import RequiredStaff
import pandas as pd
pd.set_option('display.max_columns', None)
pd.set_option('display.max_rows', None)
pd.set_option('display.width', None)
pd.set_option('display.max_colwidth', None)
from config.sections import PRIMARY_SECTIONS
from config.concurrent_sections import CONCURRENT_SECTIONS
import jpholiday
from pathlib import Path
from mk_staff_column import MkStafflist
from shift_requests.mk_requests import MkRequests
from optimizer.method.staff_name_matching import (
    normalize_name_index,
    normalize_staff_name,
    validate_name_alignment,
)
from create_calender import CalendarCreator
import tkinter.filedialog
import os
from openpyxl import load_workbook
from openpyxl.styles import Border
from run_log import RunLog,TeeStream
from launcher import show_launcher
from get_previous_data import GetPreviousData
from optimizer.mode2.mode2 import Mode2Optimizer
from staff_conditions.convert_staff_conditions import (
    DEFAULT_FOLDER,
    append_missing_months_from_xlsx,
    create_staff_conditions_json,
)
from staff_conditions.staff_conditions_json import prune_old_staff_records

iDir = os.path.abspath(os.path.dirname(__file__))

_PREVIOUS_JANUARY_WORK_MARKERS = (
    "休", "休み", "指", "有", "夏",
    "慶", "慶弔", "育", "育休", "特",
)

def _print_fairness_summary(df_result: pd.DataFrame):
    """専属業務・当直の偏りサマリを表示する。"""
    print("\n===== 公平性サマリ =====")

    primary_df = df_result[df_result['専属業務'].isin(['休み', '明け']) == False]
    if primary_df.empty:
        print("専属業務: 対象データなし")
    else:
        primary_counts = primary_df.groupby(['専属業務', 'Name']).size().unstack(fill_value=0)
        for section_name, row in primary_counts.iterrows():
            max_count = int(row.max())
            min_count = int(row.min())
            diff = max_count - min_count
            print(f"専属業務[{section_name}] max={max_count} min={min_count} diff={diff}")

    oncall_series = df_result.groupby('Name')['当直'].apply(
        lambda values: sum(1 for val in values if ('当直担当' in val or '当直相方' in val))
    )
    if oncall_series.empty:
        print("当直: 対象データなし")
    else:
        oncall_max = int(oncall_series.max())
        oncall_min = int(oncall_series.min())
        oncall_diff = oncall_max - oncall_min
        print(f"当直回数 max={oncall_max} min={oncall_min} diff={oncall_diff}")

README_APP_PATH = (
    Path(__file__).resolve().parent / "optimizer" / "mode3" / "readme_app.py"
)


def _readme_viewer_command():
    """README閲覧用Streamlitアプリの起動コマンド（引数リスト）を返す。

    スタッフ条件の編集アプリとは別アプリ（optimizer/mode3/readme_app.py）を
    起動する。
    スタッフ条件アプリ内に組み込むと、利用者がREADMEの参照先を
    迷うため、あえて専用アプリにしている（#207）。
    """
    return [sys.executable, "-m", "streamlit", "run", str(README_APP_PATH)]


def show_readme():
    """README閲覧用のStreamlitアプリを起動する（モード3、#207）。

    ブラウザが開き、README.md が整形表示される。閲覧を終えるときは
    ブラウザのタブを閉じ、このコンソールで Ctrl+C を押す。
    このプロセスは Streamlit が終了するまで待機する。
    """
    print("README閲覧アプリを起動します。終了するには Ctrl+C を押してください。")
    try:
        subprocess.run(_readme_viewer_command(), check=False)
    except KeyboardInterrupt:
        pass


STAFF_CONDITIONS_APP_PATH = (
    Path(__file__).resolve().parent / "optimizer" / "mode4" / "app.py"
)


def _staff_conditions_app_command():
    """スタッフ条件編集アプリの起動コマンド（引数リスト）を返す。

    起動方式はモード3（README閲覧）とそろえ、現在のPythonで
    Streamlit をモジュール実行する（#305）。
    """
    return [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(STAFF_CONDITIONS_APP_PATH),
    ]


def show_staff_conditions_app():
    """スタッフ条件編集アプリを起動する（モード4、#305）。

    ブラウザが開き、スタッフ条件の編集画面が表示される。JSONの
    作成・不足月の追記はアプリ側の起動処理で行われるため、
    ここでは main.py 側のJSON作成は行わない。終了するときは
    ブラウザのタブを閉じ、このコンソールで Ctrl+C を押す。
    このプロセスは Streamlit が終了するまで待機する。
    """
    print("スタッフ条件アプリを起動します。終了するには Ctrl+C を押してください。")
    try:
        subprocess.run(_staff_conditions_app_command(), check=False)
    except KeyboardInterrupt:
        pass


def _create_staff_conditions_json_at_startup():
    """起動時にスタッフ条件JSONを作成・追記する（#152、#304）。

    作成は初回のみ（#291、2026-12-06 決定）: JSONがまだ無い場合に
    スタッフ条件フォルダのxlsxから取り込んで作成する（無ければ
    列名のみの空JSON）。既存のJSONがある場合は、xlsxの方が新しく
    ても再作成しない。以後の更新はWebアプリ（スタッフ条件編集
    アプリ）での操作を基本とする。

    既存のJSONがある場合は、フォルダ内のxlsxから「JSONに無い月」
    だけを追記する（#304）。前年同月などのレコードが無いと
    mode1が開始前に止まってしまうため、編集アプリを開かなくても
    起動時に不足月を補えるようにする。既にある月は上書きしない。
    失敗してもシフト作成は続行する。
    """
    json_path = (
        Path(__file__).resolve().parent
        / "staff_conditions"
        / "staff_conditions.json"
    )
    if json_path.exists():
        print(f"スタッフ条件JSONは既存のものを使います: {json_path}")
        _append_missing_staff_conditions_months(json_path)
        _prune_old_staff_conditions_months(json_path)
        return
    try:
        output_path, source_name, count, created = create_staff_conditions_json()
    except Exception as e:
        print(f"スタッフ条件JSONの作成に失敗しました（処理は続行します）: {e}")
        return
    if source_name is None:
        print(f"スタッフ条件のxlsxが無いため、空のスタッフ条件JSONを作成しました: {output_path}")
    elif not created:
        print(f"スタッフ条件JSONは既存のものを使います（xlsxより新しいため再作成しません）: {output_path}")
    else:
        print(f"スタッフ条件JSONを作成しました（{source_name} から {count}名）: {output_path}")


def _append_missing_staff_conditions_months(json_path):
    """既存JSONに無い月を、スタッフ条件フォルダのxlsxから追記する（#304）。

    編集アプリ起動時の追記（#232）と同じ関数を使い、対象フォルダは
    リポジトリ直下の「読み込み用ファイル/スタッフ条件」にそろえる。
    追記した月がある場合だけ知らせる。失敗しても処理は続行する。
    """
    folder = Path(__file__).resolve().parent / DEFAULT_FOLDER
    if not folder.exists():
        return
    try:
        _, imported, _ = append_missing_months_from_xlsx(folder, json_path)
    except Exception as e:
        print(f"スタッフ条件の不足月の追記に失敗しました（処理は続行します）: {e}")
        return
    if imported:
        parts = [
            f"{year_month}: {count}名"
            for year_month, _, count in imported
        ]
        total = sum(count for _, _, count in imported)
        print(
            "スタッフ条件JSONに不足月を追記しました"
            f"（合計{total}名: " + "、".join(parts) + "）"
        )


def _prune_old_staff_conditions_months(json_path):
    """保存期間を超えた古い月のレコードを削除する（#233）。

    保存期間はJSONの設定（編集アプリで変更可能、既定25か月、
    安全側の下限13か月）。削除した月がある場合だけ知らせる。
    失敗しても処理は続行する。
    """
    try:
        removed = prune_old_staff_records(json_path)
    except Exception as e:
        print(f"スタッフ条件の古いレコードの削除に失敗しました（処理は続行します）: {e}")
        return
    if removed:
        parts = [
            f"{year_month}: {count}名"
            for year_month, count in removed.items()
        ]
        total = sum(removed.values())
        print(
            "保存期間を超えた古いスタッフ条件を削除しました"
            f"（合計{total}名: " + "、".join(parts) + "）"
        )

def create_shift_schedule():
    """
    ========================================
    1. データ読み込み
    ========================================
    """    
    # 初期ディレクトリをスクリプトのあるディレクトリに設定
    iDir = os.path.abspath(os.path.dirname(__file__))
    
    print("================================================================================")
    print("シフト作成を開始します。\n")
    print("開始前に、スタッフ条件が最新の内容になっているか確認してください。")
    print("（当直月1回・日曜出勤・Floorなどの変更が反映されているか）\n")
    # 起動画面（tkinter）でモード・対象年月・指定休日数を選ぶ（#374）。
    # 画面が使えない環境では従来のコンソール入力にフォールバックする。
    settings = show_launcher()
    if settings is None:
        print("初回の当直・出勤有無を決める場合は1を。\n")
        print("調整後の週間配置を決める場合は2を選択してください")
        print("使い方（README）を見る場合は3を選択してください")
        print("スタッフ条件を編集する場合は4を選択してください")
        mode = int(input("モードを選択してください（1、2、3または4）: "))
        if mode not in [1, 2, 3, 4]:
            raise ValueError("エラー: 1、2、3または4を入力してください。最初からやり直してください")
    else:
        mode = settings.mode
    print(f"選択されたモード: {mode}")

    if mode == 3:
        # README閲覧モードではスタッフ条件JSONの作成は行わない
        show_readme()
        return

    if mode == 4:
        # スタッフ条件アプリ側でJSONの作成・追記を行うため、
        # main.py 側のJSON作成は行わない
        show_staff_conditions_app()
        return

    _create_staff_conditions_json_at_startup()
    print("\n")
    if mode == 1:
        if settings is not None:
            Mode1Optimizer.mode1_initial_shift(
                year=settings.year,
                month=settings.month,
                offrequest_day=settings.offrequest_day,
            )
        else:
            Mode1Optimizer.mode1_initial_shift()

    elif mode == 2:
        if settings is not None:
            Mode2Optimizer.mode2_adjust_shift(
                year=settings.year, month=settings.month
            )
        else:
            Mode2Optimizer.mode2_adjust_shift()

if __name__ == "__main__":
    RunLog._setup_run_log()
    create_shift_schedule()