"""時短の監査者への補充者併記のテスト（#311）。

週間表（ピボット済み）で、監査者が時短者のときに、その日の
調剤室担当者から補充者を選んで監査欄に併記することを確認する。
- 午前監査は「補充者 → 時短者」、午後監査は「時短者 → 補充者」
- 補充者は非時短の調剤室担当者から、その週の補充回数が少ない順
- 補充者の名前は調剤室欄に残る
"""

import pandas as pd

from create_calender import _add_jitan_audit_supplements


def _week(dispensing, audit_am, audit_pm):
    """1週間分のピボット済み表（2日分）を組み立てる。"""
    return pd.DataFrame(
        {
            "12月7日（月）": [dispensing[0], audit_am[0], audit_pm[0]],
            "12月8日（火）": [dispensing[1], audit_am[1], audit_pm[1]],
        },
        index=["調剤室", "監査_AM", "監査_PM"],
    )


def test_am_supplement_comes_before_jitan():
    """午前監査は「補充者 → 時短者」になり、調剤室欄は変わらないこと。"""
    week = _week(
        dispensing=["PMName1(時短)\nName2\nName3", "Name2"],
        audit_am=["Name1(時短)", None],
        audit_pm=["Name4", None],
    )
    result = _add_jitan_audit_supplements(week)
    assert result.loc["監査_AM", "12月7日（月）"] == "Name2 → Name1(時短)"
    assert result.loc["調剤室", "12月7日（月）"] == "PMName1(時短)\nName2\nName3"
    # 時短でない監査者には補充者を付けない
    assert result.loc["監査_PM", "12月7日（月）"] == "Name4"


def test_pm_supplement_comes_after_jitan():
    """午後監査は「時短者 → 補充者」になること。"""
    week = _week(
        dispensing=["Name2\nAMName5(時短)", "Name2"],
        audit_am=["Name4", None],
        audit_pm=["Name5(時短)", None],
    )
    result = _add_jitan_audit_supplements(week)
    assert result.loc["監査_PM", "12月7日（月）"] == "Name5(時短) → Name2"


def test_fewest_supplements_in_week_wins():
    """補充回数が少ない人が優先され、同数なら調剤室の並び順になること。"""
    week = _week(
        dispensing=[
            "PMName1(時短)\nName2\nName3",
            "PMName1(時短)\nName2\nName3",
        ],
        audit_am=["Name1(時短)", "Name1(時短)"],
        audit_pm=[None, None],
    )
    result = _add_jitan_audit_supplements(week)
    assert result.loc["監査_AM", "12月7日（月）"] == "Name2 → Name1(時短)"
    assert result.loc["監査_AM", "12月8日（火）"] == "Name3 → Name1(時短)"


def test_no_candidate_keeps_name_only():
    """補充できる人がいなければ、時短者の名前だけのままになること。"""
    week = _week(
        dispensing=["PMName1(時短)", "Name2"],
        audit_am=["Name1(時短)", None],
        audit_pm=[None, None],
    )
    result = _add_jitan_audit_supplements(week)
    assert result.loc["監査_AM", "12月7日（月）"] == "Name1(時短)"


def test_half_off_and_other_auditor_are_excluded():
    """半休の人ともう一方の監査担当者は補充者に選ばれないこと。"""
    week = _week(
        dispensing=["PMName1(時短)\nName2（AM休）\nName3", "Name2"],
        audit_am=["Name1(時短)", None],
        audit_pm=["Name3", None],
    )
    result = _add_jitan_audit_supplements(week)
    # Name2は（AM休）、Name3は監査PM担当なので、候補がおらず名前だけ
    assert result.loc["監査_AM", "12月7日（月）"] == "Name1(時短)"
