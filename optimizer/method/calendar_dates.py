import datetime

import jpholiday
import calendar

import pandas as pd


def date_from_day_number(year, month, day):
    """対象月初からの通し日番号を日付に変換する。"""
    if day < 1:
        raise ValueError(f"日付番号は1以上である必要があります: {day}")
    return datetime.date(year, month, 1) + datetime.timedelta(days=day - 1)


def schedule_days(year, month):
    """対象月と、12月作成時の翌1月1〜3日を含む期間日数を返す。"""
    days = calendar.monthrange(year, month)[1]
    return days + 3 if month == 12 else days


def limit_schedule_input_columns(
    frame, month, regular_limit=32, december_limit=35
):
    """月次入力の列数を保ちつつ、12月は翌1月1〜3日分も残す。

    december_limit を 37 にすると、出力用に翌1月5日分まで残せる
    （#277。配置計算には使わない）。
    """
    limit = december_limit if month == 12 else regular_limit
    return frame.iloc[:, :min(limit, frame.shape[1])]


def extend_period_holidays(year, month, days, holidays):
    """指定済みの祝日を維持し、翌月以降の対象期間の祝日を追加する。"""
    end_date = date_from_day_number(year, month, days)
    next_month = (
        datetime.date(year + 1, 1, 1)
        if month == 12 else datetime.date(year, month + 1, 1)
    )
    result = list(holidays)
    known_dates = set()
    for holiday in result:
        value = holiday[0] if isinstance(holiday, tuple) and holiday else holiday
        if isinstance(value, datetime.datetime):
            value = value.date()
        if isinstance(value, datetime.date):
            known_dates.add(value)

    while next_month <= end_date:
        for date, name in jpholiday.month_holidays(next_month.year, next_month.month):
            if date <= end_date and date not in known_dates:
                result.append((date, name))
                known_dates.add(date)
        next_month = (
            datetime.date(next_month.year + 1, 1, 1)
            if next_month.month == 12
            else datetime.date(next_month.year, next_month.month + 1, 1)
        )
    return result
