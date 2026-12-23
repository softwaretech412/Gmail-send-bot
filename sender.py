"""Builds the emails and hands them to SendGrid."""
import json
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta

import db

API_URL = "https://api.sendgrid.com/v3/mail/send"
MAX_RECIPIENTS = 5  # test-stage safety limit
TRIAL_DAYS = 60  # length of SendGrid's free trial


def trial_end(account):
    """The day the free trial ends, or None for a paid account or an unknown date."""
    if account["paid"] or not account["created_on"]:
        return None
    return date.fromisoformat(account["created_on"]) + timedelta(days=TRIAL_DAYS)


def is_expired(account, day=None):
    end = trial_end(account)
    return bool(end) and (day or date.today()) >= end


def trial_status(account):
    """One sentence about the trial, for messages."""
    end = trial_end(account)
    if not end:
        return "Paid plan: it doesn't expire." if account["paid"] else "No created date is saved yet."
    if is_expired(account):
        return f"EXPIRED: the free trial ended on {end}, so this account can't send."
    days = (end - date.today()).days
    return f"The free trial ends on {end} ({days} day{'' if days == 1 else 's'} left)."


def why_not_usable(account, day=None):
    """The reason this account can't send on that day (default: today), or ''."""
    if is_expired(account, day):
        return f"The free trial ends on {trial_end(account)}. If you bought a plan, open the account and tick \"Paid plan\"."
    if not account["enabled"]:
        return "This account is switched off."
    return ""


def parse_time(text):
    try:
        when = datetime.strptime(text, "%Y-%m-%d %H:%M")
    except ValueError:
        raise ValueError("Write the time like this: 2026-12-25 09:00") from None
    now = datetime.now()
    if not now < when <= now + timedelta(hours=72):
        raise ValueError("The time must be in the future and within 72 hours (SendGrid's limit).")
    return when


def build_email(account, email, name, subject, body, when):
    unsubscribe = account["unsubscribe_email"]
    text = (
        f"Hello {name or 'there'},\n\n{body}\n\n--\n"
        f"{account['company_name']}, {account['company_address']}\n"
        f"You get this because you registered for our news. "
        f"To stop, email {unsubscribe} with the subject \"unsubscribe\"."
    )
    data = {
        "personalizations": [{"to": [{"email": email}]}],
        "from": {"email": account["from_email"], "name": account["company_name"]},
        "subject": subject,
        "content": [{"type": "text/plain", "value": text}],
        "headers": {"List-Unsubscribe": f"<mailto:{unsubscribe}?subject=unsubscribe>"},
    }
    if when:
        data["send_at"] = int(when.timestamp())
    return data


def send_email(api_key, data):
    request = urllib.request.Request(
        API_URL,
        data=json.dumps(data).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=30):
        pass  # any 2xx means SendGrid accepted it


def explain(code, detail):
    hints = {
        401: "The API key is wrong or was deleted.",
        403: "The sender email isn't verified, or the key has no Mail Send permission.",
        429: "SendGrid says there were too many requests. Wait before trying again.",
    }
    return f"{hints.get(code, 'SendGrid refused the email.')} (error {code})\n{detail}"


def deliver(account, api_key, recipients, subject, body, when, report):
    """Send one by one and stop at the first problem. Returns the number accepted."""
    count = 0
    try:
        news_id = db.save_news(subject, body)
    except Exception as error:
        report(f"STOPPED: could not save to the database, so nothing was sent. {error}")
        return count
    for email, name in recipients.items():
        try:
            send_email(api_key, build_email(account, email, name, subject, body, when))
        except urllib.error.HTTPError as error:
            report(f"STOPPED at {email}: {explain(error.code, error.read().decode(errors='replace'))}")
            return count
        except Exception as error:
            report(f"STOPPED at {email}: {error}\nCheck SendGrid's Activity page before you retry.")
            return count
        count += 1
        report(f"Accepted by SendGrid: {email}")
        try:
            db.record_sent(news_id, email, account["from_email"], when)
        except Exception as error:
            report(f"STOPPED: {email} was sent, but that could not be saved ({error}). "
                   "A retry would email this person again.")
            return count
    return count
