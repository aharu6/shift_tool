"""入力ファイルの自動選択（#336）のテスト。

スタッフ条件JSONと同じように、希望表・シフト表も
「読み込み用ファイル」フォルダから年月で自動選択する。
候補が1つなら自動、複数なら番号で選択、無ければダイアログ。
"""
from pathlib import Path

import pytest

import get_previous_data
from get_previous_data import GetPreviousData


def _make_folder(tmp_path, monkeypatch, folder_name, file_names):
    """読み込み用ファイル配下のフォルダを作り、iDirを差し替える。"""
    folder = tmp_path / "読み込み用ファイル" / folder_name
    folder.mkdir(parents=True)
    for name in file_names:
        (folder / name).touch()
    monkeypatch.setattr(get_previous_data, "iDir", str(tmp_path))
    return folder


def test_single_candidate_is_used_automatically(tmp_path, monkeypatch, capsys):
    """候補が1つだけなら、自動でそのファイルを使う。"""
    _make_folder(tmp_path, monkeypatch, "希望表", ["hope_2026_12.xlsx"])
    chosen = GetPreviousData._choose_dated_input_file(
        "希望表", "希望表", 2026, 12
    )
    assert isinstance(chosen, Path)
    assert chosen.name == "hope_2026_12.xlsx"
    assert "自動で使います" in capsys.readouterr().out


def test_no_candidate_falls_back_to_dialog(tmp_path, monkeypatch):
    """候補が無ければ "dialog" を返す（呼び出し側がダイアログを出す）。"""
    _make_folder(tmp_path, monkeypatch, "希望表", ["hope_2026_11.xlsx"])
    chosen = GetPreviousData._choose_dated_input_file(
        "希望表", "希望表", 2026, 12
    )
    assert chosen == "dialog"


def test_missing_folder_falls_back_to_dialog(tmp_path, monkeypatch):
    """フォルダ自体が無くても "dialog" を返す。"""
    monkeypatch.setattr(get_previous_data, "iDir", str(tmp_path))
    chosen = GetPreviousData._choose_dated_input_file(
        "希望表", "希望表", 2026, 12
    )
    assert chosen == "dialog"


def test_multiple_candidates_choose_by_number(tmp_path, monkeypatch):
    """候補が複数あれば、番号入力で選ぶ。"""
    _make_folder(
        tmp_path, monkeypatch, "シフト表",
        ["shift_2026_11_a.xlsx", "shift_2026_11_b.xlsx"],
    )
    monkeypatch.setattr("builtins.input", lambda prompt="": "2")
    chosen = GetPreviousData._choose_dated_input_file(
        "前月シフト", "シフト表", 2026, 11
    )
    assert isinstance(chosen, Path)
    assert chosen.name == "shift_2026_11_b.xlsx"


def test_multiple_candidates_enter_means_dialog(tmp_path, monkeypatch):
    """複数候補でEnterのみならダイアログにフォールバックする。"""
    _make_folder(
        tmp_path, monkeypatch, "シフト表",
        ["shift_2026_11_a.xlsx", "shift_2026_11_b.xlsx"],
    )
    monkeypatch.setattr("builtins.input", lambda prompt="": "")
    chosen = GetPreviousData._choose_dated_input_file(
        "前月シフト", "シフト表", 2026, 11
    )
    assert chosen == "dialog"


def test_year_month_notation_variants_match(tmp_path, monkeypatch):
    """ファイル名の年月表記ゆれ（#232）でも候補として拾う。"""
    _make_folder(tmp_path, monkeypatch, "シフト表", ["勤務表2026年11月.xlsx"])
    candidates = GetPreviousData._find_dated_input_candidates(
        "シフト表", 2026, 11
    )
    assert [p.name for p in candidates] == ["勤務表2026年11月.xlsx"]


def test_past_folder_auto_used_when_shift_folder_exists(tmp_path, monkeypatch):
    """「読み込み用ファイル/シフト表」があれば過去フォルダとして自動で使う。"""
    folder = _make_folder(tmp_path, monkeypatch, "シフト表", ["x_2026_11.xlsx"])
    result = GetPreviousData._load_previous_month_shifts_files_path()
    assert result == str(folder)


def test_past_folder_dialog_when_shift_folder_missing(tmp_path, monkeypatch):
    """シフト表フォルダが無ければ従来どおりフォルダ選択ダイアログを使う。"""
    monkeypatch.setattr(get_previous_data, "iDir", str(tmp_path))
    monkeypatch.setattr(
        get_previous_data.filedialog, "askdirectory",
        lambda **kwargs: "chosen-by-dialog",
    )
    result = GetPreviousData._load_previous_month_shifts_files_path()
    assert result == "chosen-by-dialog"
