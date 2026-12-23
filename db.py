"""All saved data lives in one SQLite file: news.db"""
import hashlib
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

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
    subscribed INTEGER NOT NULL CHECK (subscribed IN (0, 1))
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
    scheduled_for TEXT,
    PRIMARY KEY (news_id, email)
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
        have = {row["name"] for row in c.execute("PRAGMA table_info(accounts)")}
        for column, kind in (("created_on", "TEXT NOT NULL DEFAULT ''"), ("paid", "INTEGER NOT NULL DEFAULT 0"),
                             ("enabled", "INTEGER NOT NULL DEFAULT 1")):
            if column not in have:
                c.execute(f"ALTER TABLE accounts ADD COLUMN {column} {kind}")


def now():
    return datetime.now().isoformat(timespec="seconds")


# ----- Accounts -----

def get_accounts():
    with connect() as c:
        return {row["name"]: dict(row) for row in c.execute("SELECT * FROM accounts ORDER BY name")}


def save_account(old_name, account):
    """Add an account, or replace the one called old_name."""
    with connect() as c:
        if old_name:
            c.execute("DELETE FROM accounts WHERE name = ?", (old_name,))
        c.execute(
            "INSERT INTO accounts (name, encrypted_key, from_email, company_name, company_address, "
            "unsubscribe_email, created_on, paid, enabled) VALUES (:name, :encrypted_key, :from_email, "
            ":company_name, :company_address, :unsubscribe_email, :created_on, :paid, :enabled)", account)


def set_enabled(name, enabled):
    with connect() as c:
        c.execute("UPDATE accounts SET enabled = ? WHERE name = ?", (int(enabled), name))


def delete_accounts(names):
    with connect() as c:
        c.executemany("DELETE FROM accounts WHERE name = ?", [(n,) for n in names])


# ----- Recipients -----

def get_people():
    with connect() as c:
        return {row["email"]: {"name": row["name"], "subscribed": bool(row["subscribed"])}
                for row in c.execute("SELECT * FROM recipients ORDER BY email")}


def subscribe(people):
    """people is {email: name}. An empty name keeps the name already saved."""
    with connect() as c:
        c.executemany(
            "INSERT INTO recipients VALUES (?, ?, 1) ON CONFLICT(email) DO UPDATE SET subscribed = 1, "
            "name = CASE WHEN excluded.name = '' THEN name ELSE excluded.name END", people.items())


def unsubscribe(emails):
    with connect() as c:
        c.executemany("UPDATE recipients SET subscribed = 0 WHERE email = ?", [(e,) for e in emails])


def delete_people(emails):
    with connect() as c:
        c.executemany("DELETE FROM recipients WHERE email = ?", [(e,) for e in emails])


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


def record_sent(news_id, email, from_email, when):
    with connect() as c:
        c.execute("INSERT INTO sent VALUES (?, ?, ?, ?, ?)",
                  (news_id, email, from_email, now(), when.isoformat() if when else None))
