"""スタッフ条件アプリ起動モード（モード4、#305）のテスト。

モード4を選ぶと、スタッフ条件編集アプリ（staff_conditions/app.py）が
Streamlit で起動すること、およびシフト作成や main.py 側のスタッフ条件
JSON作成が走らないことを確認する。起動方式はモード3（README閲覧）と
そろえている。
"""
import builtins
import subprocess
import sys
from pathlib import Path

import main


def test_staff_conditions_app_command_points_to_staff_app():
    """起動コマンドがスタッフ条件アプリ app.py を指している。"""
    command = main._staff_conditions_app_command()
    assert command[0] == sys.executable
    assert command[1:4] == ["-m", "streamlit", "run"]
    app_path = Path(command[4])
    assert app_path.name == "app.py"
    assert app_path.parent.name == "staff_conditions"
    assert app_path.exists()


def test_show_staff_conditions_app_launches_streamlit(monkeypatch):
    """show_staff_conditions_app が Streamlit の起動コマンドを実行する。"""
    calls = []
    monkeypatch.setattr(
        subprocess, "run", lambda cmd, check=False: calls.append(cmd)
    )
    main.show_staff_conditions_app()
    assert calls == [main._staff_conditions_app_command()]


def test_mode4_launches_staff_app_without_shift_creation(monkeypatch):
    """モード4ではアプリ起動だけが行われ、JSON作成もシフト作成も走らない。"""
    calls = []
    monkeypatch.setattr(builtins, "input", lambda prompt="": "4")
    monkeypatch.setattr(
        main, "show_staff_conditions_app", lambda: calls.append("app")
    )
    monkeypatch.setattr(
        main,
        "_create_staff_conditions_json_at_startup",
        lambda: calls.append("json"),
    )
    monkeypatch.setattr(
        main.Mode1Optimizer,
        "mode1_initial_shift",
        staticmethod(lambda: calls.append("mode1")),
    )
    monkeypatch.setattr(
        main.Mode2Optimizer,
        "mode2_adjust_shift",
        staticmethod(lambda: calls.append("mode2")),
    )
    main.create_shift_schedule()
    assert calls == ["app"]
