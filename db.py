"""All saved data lives in one SQLite file: news.db"""
import hashlib
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import zones

DB_FILE = Path(__file__).resolve().parent / "news.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    name TEXT PRIMARY KEY,
    encrypted_key TEXT NOT NULL,
    from_email TEXT NOT NULL,
    company_name TEXT NOT NULL,
    company_address TEXT NOT NULL,
    unsubscribe_email TEXT NOT NULL,
    created_on TEXT NOT NULL DEFAULT '',
    paid INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS recipients (
    email TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    subscribed INTEGER NOT NULL CHECK (subscribed IN (0, 1)),
    template TEXT NOT NULL DEFAULT '',
    country TEXT NOT NULL DEFAULT '',
    times TEXT NOT NULL DEFAULT '',
    end_date TEXT NOT NULL DEFAULT '',
    changed_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS daily_sent (
    email TEXT NOT NULL,
    day TEXT NOT NULL,
    time TEXT NOT NULL,
    news_id TEXT NOT NULL,
    from_email TEXT NOT NULL,
    result TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (email, day, time)
);
CREATE TABLE IF NOT EXISTS open_codes (
    email TEXT PRIMARY KEY,
    code TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS opens (
    email TEXT NOT NULL,
    account TEXT NOT NULL,
    day TEXT NOT NULL,
    opened INTEGER NOT NULL,
    PRIMARY KEY (email, account, day)
);
CREATE TABLE IF NOT EXISTS settings (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS templates (
    name TEXT PRIMARY KEY,
    subject TEXT NOT NULL,
    body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS news (
    id TEXT PRIMARY KEY,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sent (
    news_id TEXT NOT NULL REFERENCES news(id),
    email TEXT NOT NULL,
    from_email TEXT NOT NULL,
    accepted_at TEXT NOT NULL,
    scheduled_for TEXT
);
"""


@contextmanager
def connect():
    """Open the database, save everything on success, undo everything on error."""
    connection = sqlite3.connect(DB_FILE, timeout=10)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        with connection:
            yield connection
    finally:
        connection.close()


def setup():
    with connect() as c:
        c.executescript(SCHEMA)
        # Databases made by an earlier version don't have these columns yet
        for table, column, kind in (
                ("accounts", "created_on", "TEXT NOT NULL DEFAULT ''"),
                ("accounts", "paid", "INTEGER NOT NULL DEFAULT 0"),
                ("accounts", "enabled", "INTEGER NOT NULL DEFAULT 1"),
                ("accounts", "monthly_limit", "INTEGER NOT NULL DEFAULT 0"),
                ("sent", "account", "TEXT NOT NULL DEFAULT ''"),
                ("sent", "tracked", "INTEGER NOT NULL DEFAULT 0"),  # 1 if SendGrid can count its opens
                ("daily_sent", "tracked", "INTEGER NOT NULL DEFAULT 0"),
                ("daily_sent", "account", "TEXT NOT NULL DEFAULT ''"),
                ("recipients", "template", "TEXT NOT NULL DEFAULT ''"),
                ("recipients", "country", "TEXT NOT NULL DEFAULT ''"),
                ("recipients", "times", "TEXT NOT NULL DEFAULT ''"),
                ("recipients", "end_date", "TEXT NOT NULL DEFAULT ''"),
                ("recipients", "changed_at", "TEXT NOT NULL DEFAULT ''")):
            if column not in {row["name"] for row in c.execute(f"PRAGMA table_info({table})")}:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
        if "account" not in {row["name"] for row in c.execute("PRAGMA table_info(recipients)")}:
            c.execute("ALTER TABLE recipients ADD COLUMN account TEXT NOT NULL DEFAULT ''")
            # Until now everyone got their messages from the one account that was on
            c.execute("UPDATE recipients SET account = COALESCE((SELECT name FROM accounts WHERE enabled = 1 LIMIT 1), '')")
        # Earlier versions could save the same news only once for each person
        columns = c.execute("PRAGMA table_info(sent)").fetchall()
        if any(row["pk"] for row in columns):
            names = ", ".join(row["name"] for row in columns)
            c.execute("BEGIN")
            c.execute("CREATE TABLE sent_new (news_id TEXT NOT NULL REFERENCES news(id), email TEXT NOT NULL, "
                      "from_email TEXT NOT NULL, accepted_at TEXT NOT NULL, scheduled_for TEXT, "
                      "account TEXT NOT NULL DEFAULT '', tracked INTEGER NOT NULL DEFAULT 0)")
            c.execute(f"INSERT INTO sent_new ({names}) SELECT {names} FROM sent")
            c.execute("DROP TABLE sent")
            c.execute("ALTER TABLE sent_new RENAME TO sent")
        # Earlier versions allowed several times a day ("09:00, 18:00"). Now the first one counts
        c.execute("UPDATE recipients SET times = substr(times, 1, 5) WHERE length(times) > 5")
        c.execute("UPDATE settings SET value = substr(value, 1, 5) WHERE name = 'default_times' AND length(value) > 5")


def now():
    return datetime.now().isoformat(timespec="seconds")


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ----- Accounts -----

def get_accounts():
    with connect() as c:
        return {row["name"]: dict(row) for row in c.execute("SELECT * FROM accounts ORDER BY name")}


def save_account(old_name, account):
    """Add an account, or replace the one called old_name."""
    with connect() as c:
        if old_name:
            c.execute("DELETE FROM accounts WHERE name = ?", (old_name,))
            for table in ("sent", "daily_sent", "opens", "recipients"):  # they follow a new name
                c.execute(f"UPDATE {table} SET account = ? WHERE account = ?", (account["name"], old_name))
        c.execute(
            "INSERT INTO accounts (name, encrypted_key, from_email, company_name, company_address, "
            "unsubscribe_email, created_on, paid, monthly_limit, enabled) VALUES (:name, :encrypted_key, :from_email, "
            ":company_name, :company_address, :unsubscribe_email, :created_on, :paid, "
            ":monthly_limit, :enabled)", account)


def set_enabled(name, enabled):
    """Each company has one account on at a time, so turning one on turns that company's others off."""
    with connect() as c:
        if enabled:
            c.execute("UPDATE accounts SET enabled = (name = :name) WHERE lower(trim(company_name)) = "
                      "(SELECT lower(trim(company_name)) FROM accounts WHERE name = :name)", {"name": name})
        else:
            c.execute("UPDATE accounts SET enabled = 0 WHERE name = ?", (name,))


def delete_accounts(names):
    with connect() as c:
        c.executemany("DELETE FROM accounts WHERE name = ?", [(n,) for n in names])
        c.executemany("UPDATE recipients SET account = '' WHERE account = ?", [(n,) for n in names])


# ----- Recipients -----

def get_people():
    with connect() as c:
        return {row["email"]: {**dict(row), "subscribed": bool(row["subscribed"])}
                for row in c.execute("SELECT * FROM recipients ORDER BY email")}


def save_people(people):
    """people is {current email, or None for a new person: all their values}."""
    with connect() as c:
        for old_email, person in people.items():
            values = {"account": "", **person, "old": old_email, "changed": utc_now()}
            if old_email:
                c.execute("UPDATE recipients SET email = :email, name = :name, account = :account, template = :template, "
                          "country = :country, times = :times, end_date = :end_date, changed_at = :changed "
                          "WHERE email = :old", values)
            else:
                c.execute("INSERT INTO recipients (email, name, subscribed, account, template, country, times, end_date, "
                          "changed_at) VALUES (:email, :name, 1, :account, :template, :country, :times, :end_date, :changed)",
                          values)


def set_subscribed(emails, subscribed):
    with connect() as c:
        c.executemany("UPDATE recipients SET subscribed = ?, changed_at = ? WHERE email = ?",
                      [(int(subscribed), utc_now(), e) for e in emails])


def delete_people(emails):
    with connect() as c:
        c.executemany("DELETE FROM recipients WHERE email = ?", [(e,) for e in emails])


# ----- Default template and times: must exist before the app can be used -----

DEFAULT_TEMPLATE = "Default"


def get_defaults():
    """{subject, body, times, country, changed_at}, or None if they were never set."""
    with connect() as c:
        saved = {row["name"]: row["value"] for row in c.execute("SELECT * FROM settings")}
        template = c.execute("SELECT * FROM templates WHERE name = ?", (DEFAULT_TEMPLATE,)).fetchone()
    if not template or not saved.get("default_times"):
        return None
    return {"subject": template["subject"], "body": template["body"], "times": saved["default_times"],
            "country": saved.get("default_country") or zones.DEFAULT,  # older versions didn't ask for it
            "changed_at": saved["defaults_changed_at"]}


def save_defaults(subject, body, times, country):
    with connect() as c:
        c.execute("INSERT OR REPLACE INTO templates VALUES (?, ?, ?)", (DEFAULT_TEMPLATE, subject, body))
        c.executemany("INSERT OR REPLACE INTO settings VALUES (?, ?)",
                      [("default_times", times), ("default_country", country),
                       ("defaults_changed_at", utc_now())])


def get_bot():
    """(is it on, when it was last started). It is on until the user stops it."""
    with connect() as c:
        saved = {row["name"]: row["value"] for row in c.execute("SELECT * FROM settings")}
    return saved.get("bot") != "off", saved.get("bot_started_at", "")


def set_bot(on):
    with connect() as c:
        c.execute("INSERT OR REPLACE INTO settings VALUES ('bot', ?)", ("on" if on else "off",))
        if on:
            c.execute("INSERT OR REPLACE INTO settings VALUES ('bot_started_at', ?)", (utc_now(),))


# ----- Message templates -----

def get_templates():
    with connect() as c:
        return {row["name"]: dict(row) for row in c.execute("SELECT * FROM templates ORDER BY name")}


def save_template(old_name, template):
    """Add a template, or replace the one called old_name."""
    with connect() as c:
        if old_name:
            c.execute("DELETE FROM templates WHERE name = ?", (old_name,))
            c.execute("UPDATE recipients SET template = ? WHERE template = ?", (template["name"], old_name))
        c.execute("INSERT INTO templates VALUES (:name, :subject, :body)", template)


def delete_templates(names):
    with connect() as c:
        c.executemany("DELETE FROM templates WHERE name = ?", [(n,) for n in names])
        c.executemany("UPDATE recipients SET template = '' WHERE template = ?", [(n,) for n in names])


# ----- News and sending history -----

def make_news_id(subject, body):
    return hashlib.sha256(f"{subject}\n{body}".encode("utf-8")).hexdigest()[:16]


def save_news(subject, body):
    news_id = make_news_id(subject, body)
    with connect() as c:
        c.execute("INSERT OR IGNORE INTO news VALUES (?, ?, ?, ?)", (news_id, subject, body, now()))
    return news_id


def who_got(news_id):
    with connect() as c:
        return {row["email"] for row in c.execute("SELECT email FROM sent WHERE news_id = ?", (news_id,))}


def record_sent(news_id, email, account):
    with connect() as c:
        c.execute("INSERT INTO sent (news_id, email, from_email, accepted_at, account, tracked) VALUES (?, ?, ?, ?, ?, 1)",
                  (news_id, email, account["from_email"], now(), account["name"]))


# ----- Daily messages: one row for each person, day and time -----

def daily_done():
    with connect() as c:
        return {(r["email"], r["day"], r["time"]) for r in c.execute("SELECT email, day, time FROM daily_sent")}


def claim_daily(email, day, time, news_id, account):
    """Written before sending, so a crash can never send the same message twice."""
    with connect() as c:
        c.execute("INSERT INTO daily_sent (email, day, time, news_id, from_email, result, updated_at, account, tracked) "
                  "VALUES (?, ?, ?, ?, ?, 'sending', ?, ?, 1)",
                  (email, day, time, news_id, account["from_email"], now(), account["name"]))


def finish_daily(email, day, time, result):
    with connect() as c:
        c.execute("UPDATE daily_sent SET result = ?, updated_at = ? WHERE email = ? AND day = ? AND time = ?",
                  (result, now(), email, day, time))


def release_daily(email, day, time):
    """SendGrid refused it, so it may be tried again."""
    with connect() as c:
        c.execute("DELETE FROM daily_sent WHERE email = ? AND day = ? AND time = ?", (email, day, time))


# ----- Numbers for the Analyze page -----

def sent_rows():
    """[(account name, email, moment on this PC's clock)] for every email SendGrid accepted.

    The moment is in the future for one-time news that SendGrid still holds.
    """
    with connect() as c:
        return [(r["account"] or "(unknown account)", r["email"], datetime.fromisoformat(r["moment"]))
                for r in c.execute(
                    "SELECT account, email, COALESCE(scheduled_for, accepted_at) AS moment FROM sent UNION ALL "
                    "SELECT account, email, updated_at FROM daily_sent WHERE result = 'accepted'")]


def open_code(email):
    """A random code that stands for this person at SendGrid, so their email isn't used as a label there."""
    with connect() as c:
        c.execute("INSERT OR IGNORE INTO open_codes VALUES (?, ?)", (email, "r-" + secrets.token_hex(6)))
        return c.execute("SELECT code FROM open_codes WHERE email = ?", (email,)).fetchone()["code"]


def tracked_since(day):
    """{account name: {code: email}} for people who got a message with open counting on that day or later."""
    found = {}
    with connect() as c:
        for r in c.execute(
                "SELECT DISTINCT s.account, s.email, o.code FROM (SELECT account, email FROM sent WHERE tracked = 1 AND "
                "accepted_at >= :day UNION SELECT account, email FROM daily_sent WHERE tracked = 1 AND "
                "result = 'accepted' AND updated_at >= :day) s JOIN open_codes o ON o.email = s.email", {"day": day}):
            found.setdefault(r["account"], {})[r["code"]] = r["email"]
    return found


def save_opens(account, opens):
    """opens is {(email, day): number}. SendGrid deletes old numbers, so a saved one never gets smaller."""
    with connect() as c:
        c.executemany("INSERT INTO opens VALUES (?, ?, ?, ?) ON CONFLICT (email, account, day) "
                      "DO UPDATE SET opened = max(opened, excluded.opened)",
                      [(email, account, day, number) for (email, day), number in opens.items()])


def opened_per_person():
    """{email: (messages opened, messages whose opens can be counted)}"""
    with connect() as c:
        opened = {r["email"]: r["n"] for r in c.execute("SELECT email, SUM(opened) AS n FROM opens GROUP BY email")}
        return {r["email"]: (min(opened.get(r["email"], 0), r["n"]), r["n"]) for r in c.execute(
            "SELECT email, COUNT(*) AS n FROM (SELECT email FROM sent WHERE tracked = 1 UNION ALL "
            "SELECT email FROM daily_sent WHERE tracked = 1 AND result = 'accepted') GROUP BY email")}


def problems_per_person():
    """{email: daily messages that failed or whose result is unknown}"""
    with connect() as c:
        return {r["email"]: r["n"] for r in c.execute(
            "SELECT email, COUNT(*) AS n FROM daily_sent WHERE result NOT IN ('accepted', 'sending') GROUP BY email")}
