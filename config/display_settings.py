"""表示設定（#373・#377・#378・#379）。

週間表の最下段にまとめる業務・表示しない業務、mode1月間表の
Floor順番、同期変数と表示順の昇順・降順を、PCごとのローカル
JSON（display_settings.json）で管理する。ファイルが無い・
壊れている場合は既定値で動く（今までの固定値と同じ）。

設定画面は mode4（スタッフ条件編集アプリ）の「表示設定」。
"""

import json
from pathlib import Path

SETTINGS_PATH = Path(__file__).resolve().parent / "display_settings.json"

DEFAULT_SETTINGS = {
    # 週間表の最下段「その他」行にまとめる業務（#372・#373）
    "bottom_sections": [
        "緩和回診", "緩和回診(専任)", "ポリファーマシーチーム",
        "認知症せん妄ラウンド", "心不全回診", "NST回診", "実習",
        "マスター管理", "医薬品安全使用WG", "学会", "研修",
        "ICT回診", "薬審",
    ],
    # 週間表に表示しない業務（#373）
    "hidden_sections": ["役職者会議", "臨床薬剤課会議"],
    # mode1月間表のFloorグループ順（#377）
    "floor_order": [
        "部長", "化療", "課長", "DI", "1-2", "3", "4", "5",
        "調剤", "外来",
    ],
    # 同期変数は降順（大きい人が上）か（#378）
    "sync_descending": True,
    # 表示順は昇順（小さい番号が上）か（#379）
    "display_order_ascending": True,
}

# 設定画面で選べる業務名（週間表に出る可能性のあるもの）
SECTION_CHOICES = [
    "緩和回診", "緩和回診(専任)", "ポリファーマシーチーム",
    "認知症せん妄ラウンド", "心不全回診", "NST回診", "実習",
    "マスター管理", "医薬品安全使用WG", "学会", "研修",
    "ICT回診", "薬審", "役職者会議", "臨床薬剤課会議",
    "薬剤部連絡会",
]


def load_display_settings(path=None):
    """表示設定を読み込む。無ければ既定値を返す。

    壊れたJSONや型の違う値は、その項目だけ既定値に戻す。
    """
    settings = {
        key: (list(value) if isinstance(value, list) else value)
        for key, value in DEFAULT_SETTINGS.items()
    }
    path = Path(path) if path else SETTINGS_PATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return settings
    if not isinstance(data, dict):
        return settings
    for key in ("bottom_sections", "hidden_sections", "floor_order"):
        value = data.get(key)
        if isinstance(value, list) and all(
            isinstance(item, str) for item in value
        ):
            settings[key] = list(value)
    for key in ("sync_descending", "display_order_ascending"):
        if isinstance(data.get(key), bool):
            settings[key] = data[key]
    return settings


def save_display_settings(settings, path=None):
    """表示設定をJSONへ保存する。"""
    path = Path(path) if path else SETTINGS_PATH
    merged = load_display_settings(path)
    merged.update(settings)
    path.write_text(
        json.dumps(merged, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return merged
