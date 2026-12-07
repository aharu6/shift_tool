"""起動時のスタッフ条件JSON不足月追記（#304）のテスト。

main.py の起動時処理で、既存JSONがある場合にスタッフ条件フォルダの
xlsxから「JSONに無い月」だけが追記されること（編集アプリ起動時の
追記 #232 と同じ関数を使う）を確認する。
"""
from pathlib import Path

import main


def test_startup_appends_missing_months_when_json_exists(monkeypatch, capsys):
    """既存JSONがあるとき、追記関数が呼ばれて結果が表示されること。"""
    calls = []

    def fake_append(folder, output):
        calls.append((folder, output))
        return output, [("2025-12", "スタッフ条件_2025_12.xlsx", 53)], []

    monkeypatch.setattr(main, "append_missing_months_from_xlsx", fake_append)
    main._create_staff_conditions_json_at_startup()
    assert len(calls) == 1
    folder, output = calls[0]
    # 対象フォルダはリポジトリ直下の読み込み用ファイル/スタッフ条件
    assert folder == Path(main.__file__).resolve().parent / main.DEFAULT_FOLDER
    assert Path(output).name == "staff_conditions.json"
    out = capsys.readouterr().out
    assert "不足月を追記しました" in out
    assert "2025-12: 53名" in out


def test_startup_append_skipped_without_folder(monkeypatch):
    """スタッフ条件フォルダが無い場合は追記を試みないこと。"""
    calls = []
    monkeypatch.setattr(
        main,
        "append_missing_months_from_xlsx",
        lambda folder, output: calls.append((folder, output)),
    )
    monkeypatch.setattr(
        main, "DEFAULT_FOLDER", Path("存在しないフォルダ") / "スタッフ条件"
    )
    main._create_staff_conditions_json_at_startup()
    assert calls == []


def test_startup_append_failure_does_not_block(monkeypatch, capsys):
    """追記に失敗しても例外にならず、処理が続行できること。"""

    def failing_append(folder, output):
        raise RuntimeError("boom")

    monkeypatch.setattr(main, "append_missing_months_from_xlsx", failing_append)
    main._create_staff_conditions_json_at_startup()  # 例外が出ないこと
    assert "追記に失敗しました" in capsys.readouterr().out
