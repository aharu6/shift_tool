"""自前パッケージ名と PyPI requests の衝突防止（#300）のテスト。

リポジトリ直下に `requests` フォルダがあると、カレントフォルダ優先で
PyPI の requests ではなく自前フォルダが import され、Streamlit
（mode3 の README 閲覧）起動時に
`No module named requests.exceptions` になる。
自前パッケージは `shift_requests` に改名したので、その前提を守る。
"""

import importlib
import sys
from pathlib import Path


def test_repo_root_has_no_requests_package():
    """リポジトリ直下に requests パッケージが無いこと。"""
    repo_root = Path(__file__).resolve().parents[2]
    assert not (repo_root / "requests" / "__init__.py").exists()


def test_pypi_requests_exceptions_importable():
    """PyPI の requests.exceptions が import できること。"""
    module = importlib.import_module("requests.exceptions")
    assert module.__name__ == "requests.exceptions"
    requests = sys.modules["requests"]
    assert "site-packages" in str(requests.__file__)


def test_shift_requests_mk_requests_importable():
    """改名先の shift_requests から MkRequests が import できること。"""
    module = importlib.import_module("shift_requests.mk_requests")
    assert hasattr(module, "MkRequests")
