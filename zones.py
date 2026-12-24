"""Countries and their time zones, using the time zone rules built into Windows."""
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone

DEFAULT = "United States - Eastern (New York)"

# What the user sees -> the Windows time zone name
COUNTRIES = {
    DEFAULT: "Eastern Standard Time",
    "United States - Central (Chicago)": "Central Standard Time",
    "United States - Mountain (Denver)": "Mountain Standard Time",
    "United States - Arizona (Phoenix)": "US Mountain Standard Time",
    "United States - Pacific (Los Angeles)": "Pacific Standard Time",
    "United States - Alaska": "Alaskan Standard Time",
    "United States - Hawaii": "Hawaiian Standard Time",
    "Argentina": "Argentina Standard Time",
    "Australia - Brisbane": "E. Australia Standard Time",
    "Australia - Perth": "W. Australia Standard Time",
    "Australia - Sydney, Melbourne": "AUS Eastern Standard Time",
    "Austria": "W. Europe Standard Time",
    "Bangladesh": "Bangladesh Standard Time",
    "Belgium": "Romance Standard Time",
    "Bolivia": "SA Western Standard Time",
    "Brazil - Sao Paulo, Brasilia": "E. South America Standard Time",
    "Canada - Toronto": "Eastern Standard Time",
    "Canada - Vancouver": "Pacific Standard Time",
    "Chile - Santiago": "Pacific SA Standard Time",
    "China": "China Standard Time",
    "Colombia": "SA Pacific Standard Time",
    "Costa Rica": "Central America Standard Time",
    "Dominican Republic": "SA Western Standard Time",
    "Ecuador": "SA Pacific Standard Time",
    "Egypt": "Egypt Standard Time",
    "El Salvador": "Central America Standard Time",
    "France": "Romance Standard Time",
    "Germany": "W. Europe Standard Time",
    "Greece": "GTB Standard Time",
    "Guatemala": "Central America Standard Time",
    "Honduras": "Central America Standard Time",
    "Hong Kong": "China Standard Time",
    "India": "India Standard Time",
    "Indonesia - Jakarta": "SE Asia Standard Time",
    "Ireland": "GMT Standard Time",
    "Israel": "Israel Standard Time",
    "Italy": "W. Europe Standard Time",
    "Japan": "Tokyo Standard Time",
    "Kenya": "E. Africa Standard Time",
    "Malaysia": "Singapore Standard Time",
    "Mexico - Mexico City": "Central Standard Time (Mexico)",
    "Netherlands": "W. Europe Standard Time",
    "New Zealand": "New Zealand Standard Time",
    "Nicaragua": "Central America Standard Time",
    "Nigeria": "W. Central Africa Standard Time",
    "Pakistan": "Pakistan Standard Time",
    "Panama": "SA Pacific Standard Time",
    "Paraguay": "Paraguay Standard Time",
    "Peru": "SA Pacific Standard Time",
    "Philippines": "Singapore Standard Time",
    "Poland": "Central European Standard Time",
    "Portugal - Lisbon": "GMT Standard Time",
    "Russia - Moscow": "Russian Standard Time",
    "Saudi Arabia": "Arab Standard Time",
    "Singapore": "Singapore Standard Time",
    "South Africa": "South Africa Standard Time",
    "South Korea": "Korea Standard Time",
    "Spain - Madrid": "Romance Standard Time",
    "Sweden": "W. Europe Standard Time",
    "Switzerland": "W. Europe Standard Time",
    "Taiwan": "Taipei Standard Time",
    "Thailand": "SE Asia Standard Time",
    "Turkey": "Turkey Standard Time",
    "Ukraine": "FLE Standard Time",
    "United Arab Emirates": "Arabian Standard Time",
    "United Kingdom": "GMT Standard Time",
    "Uruguay": "Montevideo Standard Time",
    "Venezuela": "Venezuela Standard Time",
    "Vietnam": "SE Asia Standard Time",
}


class SystemTime(ctypes.Structure):
    _fields_ = [(name, wintypes.WORD) for name in
                ("year", "month", "weekday", "day", "hour", "minute", "second", "ms")]


class ZoneInfo(ctypes.Structure):  # DYNAMIC_TIME_ZONE_INFORMATION
    _fields_ = [
        ("bias", wintypes.LONG),
        ("standard_name", wintypes.WCHAR * 32), ("standard_date", SystemTime), ("standard_bias", wintypes.LONG),
        ("daylight_name", wintypes.WCHAR * 32), ("daylight_date", SystemTime), ("daylight_bias", wintypes.LONG),
        ("key", wintypes.WCHAR * 128), ("no_dynamic_dst", wintypes.BOOLEAN),
    ]


def _load_zones():
    enum = ctypes.WinDLL("advapi32").EnumDynamicTimeZoneInformation
    found, index = {}, 0
    while True:
        info = ZoneInfo()
        if enum(index, ctypes.byref(info)) != 0:
            return found
        found[info.key] = info
        index += 1


_ZONES = _load_zones()


def _convert(function_name, country, moment):
    source = SystemTime(moment.year, moment.month, 0, moment.day, moment.hour, moment.minute)
    result = SystemTime()
    function = getattr(ctypes.WinDLL("kernel32"), function_name)
    if not function(ctypes.byref(_ZONES[COUNTRIES[country]]), ctypes.byref(source), ctypes.byref(result)):
        raise ValueError("Windows could not convert this time.")
    return datetime(result.year, result.month, result.day, result.hour, result.minute)


def to_utc(country, text):
    """'2026-12-25 09:00' on the clock in that country -> the exact moment (UTC)."""
    try:
        local = datetime.strptime(text, "%Y-%m-%d %H:%M")
    except ValueError:
        raise ValueError("Write the date like 2026-12-25 and the time like 09:00.") from None
    utc = _convert("TzSpecificLocalTimeToSystemTimeEx", country, local)
    if _convert("SystemTimeToTzSpecificLocalTimeEx", country, utc) != local:
        raise ValueError("This time doesn't exist there: the clocks jump forward that night.")
    return utc.replace(tzinfo=timezone.utc)


def from_utc(country, moment):
    """An exact moment -> the clock time in that country."""
    return _convert("SystemTimeToTzSpecificLocalTimeEx", country, moment.astimezone(timezone.utc))
