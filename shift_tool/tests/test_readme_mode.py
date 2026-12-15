"""README閲覧モード（モード3、#207）のテスト。

モード3を選ぶと、README専用のStreamlitアプリ（optimizer/mode3/readme_app.py）が
起動すること、およびシフト作成やスタッフ条件JSONの作成が
走らないことを確認する。アプリ本体は Streamlit の AppTest で
実際に実行して表示内容を確かめる。
"""
import builtins
import subprocess
import sys
from pathlib import Path

import main

REPO_ROOT = Path(main.__file__).resolve().parent


def test_readme_viewer_command_points_to_dedicated_app():
    """起動コマンドが専用アプリ readme_app.py を指している。"""
    command = main._readme_viewer_command()
    assert command[0] == sys.executable
    assert command[1:4] == ["-m", "streamlit", "run"]
    app_path = Path(command[4])
    assert app_path.name == "readme_app.py"
    assert app_path.exists()
    # スタッフ条件の編集アプリとは別アプリであること
    assert "staff_conditions" not in app_path.parts


def test_show_readme_launches_streamlit(monkeypatch):
    """show_readme が Streamlit の起動コマンドを実行する。"""
    calls = []
    monkeypatch.setattr(
        subprocess, "run", lambda cmd, check=False: calls.append(cmd)
    )
    main.show_readme()
    assert calls == [main._readme_viewer_command()]


def test_readme_app_renders_readme():
    """readme_app.py を実行すると README の内容が表示される。"""
    from streamlit.testing.v1 import AppTest

    app = AppTest.from_file(
        str(REPO_ROOT / "optimizer" / "mode3" / "readme_app.py")
    ).run()
    assert not app.exception
    assert not app.error
    rendered = "\n".join(element.value for element in app.markdown)
    assert "shift_tool" in rendered


def test_mode3_shows_readme_without_shift_creation(monkeypatch):
    """モード3ではREADME表示だけが行われ、JSON作成もシフト作成も走らない。"""
    calls = []
    monkeypatch.setattr(builtins, "input", lambda prompt="": "3")
    monkeypatch.setattr(main, "show_readme", lambda: calls.append("readme"))
    monkeypatch.setattr(
        main,
        "_create_staff_conditions_json_at_startup",
        lambda: calls.append("json"),
    )
    main.create_shift_schedule()
    assert calls == ["readme"]
