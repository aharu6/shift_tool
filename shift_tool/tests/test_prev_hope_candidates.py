"""前月希望表の候補提示とコンソール選択のテスト（#210）。

「読み込み用ファイル/希望表」フォルダ内の xlsx から、ファイル名の
年月が作成月の前月と一致するものを候補にし、コンソールの番号入力で
選べること（Enterはダイアログ、0は使わない）を確認する。
"""

import pandas as pd
import pytest

import get_previous_data
from get_previous_data import GetPreviousData


@pytest.fixture
def hope_folder(tmp_path, monkeypatch):
    """iDir を tmp に差し替え、希望表フォルダを用意する。"""
    monkeypatch.setattr(get_previous_data, "iDir", str(tmp_path))
    folder = tmp_path / "読み込み用ファイル" / "希望表"
    folder.mkdir(parents=True)
    return folder


def test_candidates_match_previous_month(hope_folder):
    """前月の年月を持つファイルだけが候補になること。"""
    for name in (
        "希望表_2026_11.xlsx",
        "希望_2026年11月.xlsx",
        "希望表_2026_12.xlsx",
        "メモ.xlsx",
    ):
        (hope_folder / name).touch()
    candidates = GetPreviousData._find_previous_month_hope_candidates(2026, 12)
    assert [p.name for p in candidates] == [
        "希望_2026年11月.xlsx",
        "希望表_2026_11.xlsx",
    ]


def test_candidates_across_year_boundary(hope_folder):
    """1月作成では前年12月が候補になること。"""
    (hope_folder / "希望表_2026_12.xlsx").touch()
    candidates = GetPreviousData._find_previous_month_hope_candidates(2027, 1)
    assert [p.name for p in candidates] == ["希望表_2026_12.xlsx"]


def test_no_folder_means_dialog(hope_folder, monkeypatch):
    """候補が無い場合はダイアログにフォールバックすること。"""
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("input不要"))
    assert (
        GetPreviousData._choose_previous_month_hope_path(2026, 12) == "dialog"
    )


def test_choose_by_number(hope_folder, monkeypatch, capsys):
    """番号入力で候補が選ばれ、操作案内が表示されること。"""
    (hope_folder / "希望表_2026_11.xlsx").touch()
    (hope_folder / "希望_2026_11.xlsx").touch()
    monkeypatch.setattr("builtins.input", lambda _: "2")
    chosen = GetPreviousData._choose_previous_month_hope_path(2026, 12)
    assert chosen.name == "希望表_2026_11.xlsx"
    out = capsys.readouterr().out
    assert "番号を入力すると" in out
    assert "ファイル選択ダイアログ" in out
    assert "従来通りの記号判定" in out


def test_choose_enter_means_dialog(hope_folder, monkeypatch):
    """Enterのみの入力ではダイアログになること。"""
    (hope_folder / "希望表_2026_11.xlsx").touch()
    monkeypatch.setattr("builtins.input", lambda _: "")
    assert (
        GetPreviousData._choose_previous_month_hope_path(2026, 12) == "dialog"
    )


def test_choose_zero_means_skip(hope_folder, monkeypatch):
    """0の入力では前月希望を使わないこと。"""
    (hope_folder / "希望表_2026_11.xlsx").touch()
    monkeypatch.setattr("builtins.input", lambda _: "0")
    assert GetPreviousData._choose_previous_month_hope_path(2026, 12) is None


def test_load_uses_chosen_candidate(hope_folder, monkeypatch):
    """番号で選んだ候補ファイルがそのまま読み込まれること。"""
    hope_path = hope_folder / "希望表_2026_11.xlsx"
    pd.DataFrame(
        {
            "blank": [None, None],
            "○月": ["曜日行（読み飛ばされる）", "Name1"],
            30.0: [None, "なし"],
        }
    ).to_excel(hope_path, index=False)
    monkeypatch.setattr("builtins.input", lambda _: "1")
    loaded = GetPreviousData._load_previous_month_hope(year=2026, month=12)
    assert list(loaded.columns) == ["Name", "-1"]
    assert loaded.iloc[0]["-1"] == "なし"
