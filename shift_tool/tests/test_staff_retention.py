"""スタッフ条件JSONの保存期間と古いレコード削除のテスト（#233）。

- 既定の保存期間は25か月、設定で変更でき、JSONに保存される
- 安全側の下限は13か月（1月作成で前年12月・前年1月が必要なため）
- 年月が未設定のレコードと未来のレコードは削除しない
"""

import json
from datetime import date

from staff_conditions.staff_conditions_json import (
    DEFAULT_RETENTION_MONTHS,
    MIN_RETENTION_MONTHS,
    load_retention_months,
    load_staff_conditions,
    prune_old_staff_records,
    save_retention_months,
    save_staff_conditions,
)


def _record(year_month, name="Name1"):
    """全列そろったレコードを作る（任意列は未設定、必須列は最小値）。"""
    from staff_conditions.staff_conditions_json import COLUMNS

    record = {}
    for column in COLUMNS:
        if column["type"] == "bool":
            record[column["name"]] = False
        elif column["type"] == "int":
            record[column["name"]] = None
        else:
            record[column["name"]] = None
    record.update(
        {
            "年月": year_month,
            "Name": name,
            "Sex": "F",
            "Floor": "調剤室",
        }
    )
    return record


def _write_json(tmp_path, records, settings=None):
    path = tmp_path / "staff_conditions.json"
    save_staff_conditions(path, records, settings=settings)
    return path


def test_default_retention_is_25_months(tmp_path):
    """設定が無いファイルでは既定値（25か月）が返ること。"""
    path = _write_json(tmp_path, [_record("2026-12")])
    assert load_retention_months(path) == DEFAULT_RETENTION_MONTHS == 25


def test_retention_setting_round_trip_and_floor(tmp_path):
    """設定の保存・読み戻しと、下限への切り上げを確認する。"""
    path = _write_json(tmp_path, [_record("2026-12")])
    assert save_retention_months(path, 36) == 36
    assert load_retention_months(path) == 36
    # 通常の保存でも設定が引き継がれること
    save_staff_conditions(path, [_record("2026-12")])
    assert load_retention_months(path) == 36
    # 下限より短い設定は下限に切り上げられること
    assert save_retention_months(path, 6) == MIN_RETENTION_MONTHS
    assert load_retention_months(path) == MIN_RETENTION_MONTHS


def test_prune_removes_months_beyond_retention(tmp_path):
    """保存期間（25か月）を超えた月だけが削除されること。"""
    records = [
        _record("2024-11", "NameOld"),    # 25か月より前 → 削除
        _record("2024-12", "NameCutoff"), # ちょうど25か月分目 → 保持
        _record("2026-12", "NameNow"),
        _record("2027-01", "NameFuture"), # 未来 → 保持
        _record(None, "NameNoMonth"),     # 年月なし → 保持
    ]
    path = _write_json(tmp_path, records)
    removed = prune_old_staff_records(path, today=date(2026, 12, 9))
    assert removed == {"2024-11": 1}
    kept = {r["Name"] for r in load_staff_conditions(path)}
    assert kept == {"NameCutoff", "NameNow", "NameFuture", "NameNoMonth"}


def test_prune_never_goes_below_safety_floor(tmp_path):
    """保存期間を最短にしても、13か月前より新しい月は残ること。"""
    records = [
        _record("2025-12", "Name12"),  # 12か月前（前年同月）→ 保持
        _record("2025-11", "Name13"),  # 13か月前 → 削除
    ]
    path = _write_json(
        tmp_path, records, settings={"retention_months": 13}
    )
    removed = prune_old_staff_records(path, today=date(2026, 12, 9))
    assert removed == {"2025-11": 1}
    kept = {r["Name"] for r in load_staff_conditions(path)}
    assert kept == {"Name12"}


def test_prune_uses_saved_setting(tmp_path):
    """引数を省略すると、JSONに保存された保存期間が使われること。"""
    records = [
        _record("2025-05", "NameIn"),   # 20か月前、設定36か月では保持
        _record("2023-11", "NameOut"),  # 37か月前 → 削除
    ]
    path = _write_json(
        tmp_path, records, settings={"retention_months": 36}
    )
    removed = prune_old_staff_records(path, today=date(2026, 12, 9))
    assert removed == {"2023-11": 1}


def test_prune_missing_file_returns_empty(tmp_path):
    """ファイルが無い場合は何もせず空を返すこと。"""
    assert prune_old_staff_records(tmp_path / "none.json") == {}
