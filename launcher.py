"""tkinter起動画面（#374）。

モード選択と、mode1/mode2の対象年月・指定休日数の入力を
小さなウィンドウで行う。途中の確認入力（y/nや選択肢）は
従来どおりコンソールで行う。

tkinterが使えない環境では None を返し、呼び出し側が
コンソール入力にフォールバックする。
"""
from dataclasses import dataclass
from datetime import date


@dataclass
class LaunchSettings:
    """起動画面で選ばれた設定。"""

    mode: int
    year: int | None = None
    month: int | None = None
    offrequest_day: float | None = None


def validate_settings(mode, year_text, month_text, offrequest_text):
    """入力文字列を検証して LaunchSettings を返す。

    不正な場合は ValueError を送出する（メッセージはそのまま
    画面に表示できる日本語）。
    mode3（README）・mode4（スタッフ条件編集）は年月不要。
    """
    if mode not in (1, 2, 3, 4):
        raise ValueError("モードを選択してください。")
    if mode in (3, 4):
        return LaunchSettings(mode=mode)
    try:
        year = int(str(year_text).strip())
        month = int(str(month_text).strip())
    except ValueError:
        raise ValueError("対象年と対象月は数字で入力してください。") from None
    if not 2000 <= year <= 2100:
        raise ValueError("対象年を確認してください。")
    if not 1 <= month <= 12:
        raise ValueError("対象月は1から12の範囲で入力してください。")
    offrequest_day = None
    if mode == 1:
        try:
            offrequest_day = float(str(offrequest_text).strip())
        except ValueError:
            raise ValueError("指定休日数は数字で入力してください。") from None
        if offrequest_day < 0 or (offrequest_day * 2) % 1 != 0:
            raise ValueError("指定休日数は0.5日単位で入力してください。")
    return LaunchSettings(
        mode=mode, year=year, month=month, offrequest_day=offrequest_day
    )


def show_launcher():
    """起動画面を表示し、選択結果を返す。

    キャンセル・ウィンドウを閉じた場合は None。
    tkinterが使えない場合も None（コンソール入力へフォールバック）。
    """
    try:
        import tkinter as tk
        from tkinter import messagebox, ttk
    except Exception:
        return None

    today = date.today()
    # 翌月分を作成することが多いので、初期値は翌月
    default_year = today.year + (1 if today.month == 12 else 0)
    default_month = 1 if today.month == 12 else today.month + 1

    try:
        root = tk.Tk()
    except Exception:
        return None
    root.title("シフト作成ツール")
    root.resizable(False, False)

    # Flet風の見た目: 白背景にセルリアンブルーを基調にする
    cerulean = "#007BA7"
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure("TFrame", background="white")
    style.configure("TLabel", background="white", font=("Yu Gothic UI", 11))
    style.configure(
        "TRadiobutton", background="white", font=("Yu Gothic UI", 11),
        foreground="#1A1A1A",
    )
    style.map("TRadiobutton", background=[("active", "#E6F2F7")])
    style.configure("TEntry", font=("Yu Gothic UI", 11), padding=4)
    style.configure(
        "Accent.TButton", background=cerulean, foreground="white",
        font=("Yu Gothic UI", 11, "bold"), padding=(16, 6), borderwidth=0,
    )
    style.map("Accent.TButton", background=[("active", "#00608A")])
    style.configure(
        "TButton", background="#E6F2F7", foreground=cerulean,
        font=("Yu Gothic UI", 11), padding=(16, 6), borderwidth=0,
    )
    root.configure(background="white")

    result = {}
    mode_var = tk.IntVar(value=1)
    year_var = tk.StringVar(value=str(default_year))
    month_var = tk.StringVar(value=str(default_month))
    offrequest_var = tk.StringVar(value="")

    frame = ttk.Frame(root, padding=16)
    frame.grid(sticky="nsew")

    ttk.Label(
        frame,
        text="開始前に、スタッフ条件が最新の内容になっているか確認してください。\n"
        "（当直月1回・日曜出勤・Floorなどの変更が反映されているか）",
    ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 12))

    modes = [
        (1, "モード1: 初回の当直・出勤有無を決める"),
        (2, "モード2: 調整後の週間配置を決める"),
        (3, "モード3: 使い方（README）を見る"),
        (4, "モード4: スタッフ条件を編集する"),
    ]
    for i, (value, label) in enumerate(modes):
        ttk.Radiobutton(frame, text=label, variable=mode_var, value=value).grid(
            row=1 + i, column=0, columnspan=2, sticky="w"
        )

    ttk.Label(frame, text="対象年").grid(row=5, column=0, sticky="e", pady=(12, 0))
    ttk.Entry(frame, textvariable=year_var, width=10).grid(
        row=5, column=1, sticky="w", pady=(12, 0)
    )
    ttk.Label(frame, text="対象月").grid(row=6, column=0, sticky="e")
    ttk.Entry(frame, textvariable=month_var, width=10).grid(
        row=6, column=1, sticky="w"
    )
    ttk.Label(frame, text="指定休日数（モード1のみ、0.5日単位）").grid(
        row=7, column=0, sticky="e"
    )
    ttk.Entry(frame, textvariable=offrequest_var, width=10).grid(
        row=7, column=1, sticky="w"
    )

    def on_start():
        try:
            settings = validate_settings(
                mode_var.get(), year_var.get(), month_var.get(), offrequest_var.get()
            )
        except ValueError as e:
            messagebox.showerror("入力エラー", str(e), parent=root)
            return
        result["settings"] = settings
        root.destroy()

    buttons = ttk.Frame(frame)
    buttons.grid(row=8, column=0, columnspan=2, pady=(16, 0))
    ttk.Button(buttons, text="開始", command=on_start, style="Accent.TButton").grid(row=0, column=0, padx=4)
    ttk.Button(buttons, text="キャンセル", command=root.destroy).grid(
        row=0, column=1, padx=4
    )
    root.bind("<Return>", lambda _event: on_start())

    root.mainloop()
    return result.get("settings")
