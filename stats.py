"""Counts the emails each SendGrid account sent, and how many it can still send."""
import calendar
from collections import Counter
from datetime import timedelta

import sender

TRIAL_PER_DAY = 100  # SendGrid's free trial limit


def per_day(pairs):
    """{name: {date: emails}} from (name, moment) pairs."""
    result = {}
    for name, moment in pairs:
        result.setdefault(name, Counter())[moment.date()] += 1
    return result


def periods(today):
    """The first and last day of today, this week (Monday to Sunday) and this month."""
    monday = today - timedelta(days=today.weekday())
    last = calendar.monthrange(today.year, today.month)[1]
    return {"day": (today, today), "week": (monday, monday + timedelta(days=6)),
            "month": (today.replace(day=1), today.replace(day=last))}


def sent_between(days, first, last):
    return sum(count for day, count in days.items() if first <= day <= last)


def left(account, days, today):
    """{day, week, month: emails this account can still send}. None means the limit is unknown.

    days is {date: emails}, and includes emails already scheduled for later.
    """
    spans = periods(today)
    if account["paid"]:
        if not account["monthly_limit"]:
            return dict.fromkeys(spans)
        rest = max(0, account["monthly_limit"] - sent_between(days, *spans["month"]))
        return dict.fromkeys(spans, rest)  # paid plans have a monthly limit, not a daily one
    end = sender.trial_end(account)  # the first day it can't send
    result = {}
    for name, (_, last) in spans.items():
        total, day = 0, today
        while day <= last and (not end or day < end):
            total += max(0, TRIAL_PER_DAY - days.get(day, 0))
            day += timedelta(days=1)
        result[name] = total
    return result
