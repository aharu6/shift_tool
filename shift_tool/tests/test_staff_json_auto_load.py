"""スタッフ条件JSONの自動利用（#291）のテスト。

mode1・mode2 はファイル選択ダイアログを使わず、既定パスの
staff_conditions/staff_conditions.json を自動で使う。
"""

from pathlib import Path

import pytest

from optimizer.method import staff_conditions as loader


def test_default_path_points_to_repo_staff_conditions_json():
    """既定パスはリポジトリ直下の staff_conditions/staff_conditions.json。"""
    path = loader.default_staff_conditions_json_path()
    assert path.name == "staff_conditions.json"
    assert path.parent.name == "staff_conditions"


def test_read_default_staff_conditions_filters_by_month(monkeypatch):
    """対象年月のレコードだけが返る（サンプルJSONで確認）。"""
    sample = (
        Path(__file__).resolve().parents[2]
        / "staff_conditions"
        / "staff_conditions_sample.json"
    )
    monkeypatch.setattr(
        loader, "default_staff_conditions_json_path", lambda: sample
    )
    december = loader.read_default_staff_conditions(2026, 12)
    january = loader.read_default_staff_conditions(2027, 1)
    assert len(december) > 0
    assert len(january) > 0
    assert set(december["Name"]) != set(january["Name"]) or len(december) != len(january)


def test_read_default_staff_conditions_missing_file(monkeypatch, tmp_path):
    """JSONが無い場合は初回作成の案内つきエラーになる。"""
    missing = tmp_path / "staff_conditions.json"
    monkeypatch.setattr(
        loader, "default_staff_conditions_json_path", lambda: missing
    )
    with pytest.raises(FileNotFoundError, match="自動作成されます"):
        loader.read_default_staff_conditions(2026, 12)
