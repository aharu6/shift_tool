"""README閲覧専用のStreamlitアプリ（#207）。

起動方法（リポジトリのルートで）:
    .venv/bin/python -m streamlit run readme_app.py

main.py のモード3からもこのアプリが起動される。
スタッフ条件の編集アプリ（staff_conditions/app.py）とは別アプリに
してあり、READMEはここから参照する、と参照先が一意に決まるように
している。

表示内容はリポジトリ直下の README.md をそのまま読み込み、
st.markdown で整形表示する。README.md が無い場合はエラーを表示する。
"""
from pathlib import Path

import streamlit as st

README_PATH = Path(__file__).resolve().parent / "README.md"


def main():
    """README.md を読み込んでページに表示する。"""
    st.set_page_config(page_title="shift_tool README", layout="wide")
    if not README_PATH.exists():
        st.error(f"READMEが見つかりません: {README_PATH}")
        return
    st.markdown(README_PATH.read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
