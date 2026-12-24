"""Works out which daily messages are due and whose end date has passed."""
import calendar
from datetime import date, datetime, timedelta, timezone

import zones

GRACE = timedelta(minutes=10)  # a message this late is still sent; later than that it is skipped
MAX_TIMES = 5  # times per day for one person
CLOCKS = ["00:00", "03:00", "06:00", "07:00", "09:00", "12:00", "13:00", "14:00", "15:00", "18:00", "20:00",
          "21:00", "24:00"]
DEFAULT = "Default"  # shown when a person uses the default template or times
NO_END = "No end date"


def _add_months(day, months):
    index = day.year * 12 + day.month - 1 + months
    year, month = index // 12, index % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


# The name to choose -> the last day, counted from today
END_DATES = {
    NO_END: None,
    "This week": lambda day: day + timedelta(days=6 - day.weekday()),  # Sunday
    "This month": lambda day: _add_months(day.replace(day=1), 1) - timedelta(days=1),
    "This year": lambda day: date(day.year, 12, 31),
    "5 days": lambda day: day + timedelta(days=5),
    "A week": lambda day: day + timedelta(days=7),
    "10 days": lambda day: day + timedelta(days=10),
    "15 days": lambda day: day + timedelta(days=15),
    "A month": lambda day: _add_months(day, 1),
    "2 months": lambda day: _add_months(day, 2),
    "3 months": lambda day: _add_months(day, 3),
    "A year": lambda day: _add_months(day, 12),
}


def end_date_for(choice, country):
    """'A week' -> '2026-12-31'. NO_END stays as it is."""
    rule = END_DATES[choice]
    return rule(date.fromisoformat(today_in(country))).isoformat() if rule else choice


def with_defaults(person, defaults):
    """The person with the default template, times and country filled in where they have none."""
    return {**person, "template": person["template"] or DEFAULT, "times": person["times"] or defaults["times"],
            "country": person["country"] or defaults["country"]}


def parse_times(text):
    """'18:00, 9:30' -> ['09:30', '18:00']. Raises ValueError with a message to show."""
    times = set()
    for part in text.replace(",", " ").replace(";", " ").split():
        if part == "24:00":  # midnight at the end of the day
            times.add(part)
            continue
        try:
            times.add(datetime.strptime(part, "%H:%M").strftime("%H:%M"))
        except ValueError:
            raise ValueError("Write times like this: 09:00, 13:30, 18:00") from None
    if "00:00" in times:
        times.discard("24:00")  # every day, these two are the same moment
    if len(times) > MAX_TIMES:
        raise ValueError(f"Use at most {MAX_TIMES} times a day.")
    return sorted(times)


def parse_end_date(text):
    try:
        return datetime.strptime(text, "%Y-%m-%d").date().isoformat()
    except ValueError:
        raise ValueError("Write the date like this: 2026-12-31") from None


def today_in(country):
    return zones.from_utc(country, datetime.now(timezone.utc)).date().isoformat()


def has_ended(person):
    """True after the end date, in the person's country. Use with_defaults first."""
    return bool(person["end_date"]) and today_in(person["country"]) > person["end_date"]


def is_active(person):
    return bool(person["subscribed"]) and not has_ended(person)


def _moment(person, day, clock):
    """The exact moment of a time on that day, or None if the clocks jump over it."""
    try:
        if clock == "24:00":
            return zones.to_utc(person["country"], f"{day + timedelta(days=1)} 00:00")
        return zones.to_utc(person["country"], f"{day} {clock}")
    except ValueError:
        return None


def upcoming(person, now, days):
    """[(moment, day, time)] this person will get in the next days, soonest first."""
    if not person["subscribed"]:
        return []
    first = zones.from_utc(person["country"], now).date() - timedelta(days=1)
    found = []
    for day in (first + timedelta(days=n) for n in range(days + 2)):
        if person["end_date"] and day.isoformat() > person["end_date"]:
            break
        for clock in person["times"].split(", "):
            moment = _moment(person, day, clock)
            if moment and now < moment <= now + timedelta(days=days):
                found.append((moment, day.isoformat(), clock))
    return sorted(found)


def due(person, now, not_before):
    """The (day, time) pairs to send now. Nothing from before not_before is included."""
    if not person["subscribed"]:
        return []
    today = zones.from_utc(person["country"], now).date()
    found = []
    for day in (today - timedelta(days=1), today):  # yesterday matters just after midnight
        if person["end_date"] and day.isoformat() > person["end_date"]:
            continue
        for clock in person["times"].split(", "):
            moment = _moment(person, day, clock)
            if moment and moment >= not_before and timedelta(0) <= now - moment < GRACE:
                found.append((day.isoformat(), clock))
    return found
