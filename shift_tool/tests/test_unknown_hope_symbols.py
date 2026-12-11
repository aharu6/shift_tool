"""希望表の未知の記号を警告して続行確認する機能（#342）のテスト。

「出× / 出当×」のように書き方が少し違う希望は、現行の変換では
文字列のまま素通しされ、黙って無視されてしまう（希望の漏れ）。
読み込み直後にチェックして警告し、続行するか確認する。
"""

import pandas as pd
import pytest

from config.hope_mapping import HOPE_MAPPING
from optimizer.method.hope_symbol_check import (
    confirm_unknown_hope_symbols,
    find_unknown_hope_symbols,
    is_known_hope_symbol,
)


def _hope_list(cells, days=34):
    """スタッフ2名×日数分の希望表DataFrameを作る（未指定セルは「なし」）。

    cells: {(スタッフ名, 日の位置1始まり): 記号}
    """
    staff = ["Name1", "Name2"]
    data = {day: ["なし", "なし"] for day in range(1, days + 1)}
    for (name, day), symbol in cells.items():
        data[day][staff.index(name)] = symbol
    return pd.DataFrame(data, index=staff)


class TestIsKnownHopeSymbol:
    """記号単体の判定が、現行の変換ロジックと一致すること。"""

    def test_all_mapped_symbols_are_known(self):
        for symbol in HOPE_MAPPING:
            assert is_known_hope_symbol(symbol), symbol

    @pytest.mark.parametrize(
        "symbol",
        [
            "AM出",
            "PM出",
            "AM指",
            "PM指×",
            "×PM出",
            "AM夏PM有",
            "AM有PM指",
            "AM出◎",
            "PM出◎",
            "なし",
            "",
            None,
        ],
    )
    def test_half_day_and_empty_are_known(self, symbol):
        assert is_known_hope_symbol(symbol)

    def test_nan_is_known(self):
        assert is_known_hope_symbol(float("nan"))
        assert is_known_hope_symbol(pd.NA)

    @pytest.mark.parametrize(
        "symbol",
        [
            "出× / 出当×",  # 実際に2027年1月希望表にあった書き方
            "出×/出当×",
            "会議",
            "1",
            1,
            "AM会議",
        ],
    )
    def test_unknown_symbols(self, symbol):
        assert not is_known_hope_symbol(symbol)


class TestFindUnknownHopeSymbols:
    """希望表全体から未知記号のセルを列挙できること。"""

    def test_no_unknown(self):
        hope_list = _hope_list({("Name1", 1): "指", ("Name2", 22): "出×"})
        assert find_unknown_hope_symbols(hope_list, 2027, 1) == []

    def test_finds_unknown_with_staff_and_day(self):
        hope_list = _hope_list({("Name2", 22): "出× / 出当×"})
        assert find_unknown_hope_symbols(hope_list, 2027, 1) == [
            ("Name2", "1月22日", "出× / 出当×")
        ]

    def test_spillover_day_label(self):
        # 1月は31日まで。32列目は翌月1日として表示する
        hope_list = _hope_list({("Name1", 32): "会議"})
        assert find_unknown_hope_symbols(hope_list, 2027, 1) == [
            ("Name1", "翌月1日", "会議")
        ]

    def test_name_column_is_skipped(self):
        # mode1・mode2 の読み込み直後は先頭に Name 列が残っている。
        # その列を希望記号として誤検出せず、日付もずらさないこと
        hope_list = _hope_list({("Name2", 22): "出× / 出当×"})
        hope_list.insert(0, "Name", hope_list.index)
        assert find_unknown_hope_symbols(hope_list, 2027, 1) == [
            ("Name2", "1月22日", "出× / 出当×")
        ]


class TestConfirmUnknownHopeSymbols:
    """警告と続行確認の挙動。"""

    def test_no_unknown_returns_true_without_asking(self, monkeypatch):
        def fail_input(prompt=""):
            raise AssertionError("確認を求めてはいけない")

        monkeypatch.setattr("builtins.input", fail_input)
        hope_list = _hope_list({("Name1", 1): "指"})
        assert confirm_unknown_hope_symbols(hope_list, 2027, 1) is True

    def test_unknown_and_yes_continues(self, monkeypatch, capsys):
        monkeypatch.setattr("builtins.input", lambda prompt="": "y")
        hope_list = _hope_list({("Name2", 22): "出× / 出当×"})
        assert confirm_unknown_hope_symbols(hope_list, 2027, 1) is True
        out = capsys.readouterr().out
        assert "Name2" in out
        assert "1月22日" in out
        assert "出× / 出当×" in out

    @pytest.mark.parametrize("answer", ["n", "", "yes"])
    def test_unknown_and_not_yes_aborts(self, monkeypatch, answer):
        monkeypatch.setattr("builtins.input", lambda prompt="": answer)
        hope_list = _hope_list({("Name2", 22): "出× / 出当×"})
        assert confirm_unknown_hope_symbols(hope_list, 2027, 1) is False
