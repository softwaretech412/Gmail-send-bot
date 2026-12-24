"""Builds the emails and hands them to SendGrid."""
import html
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta

import db

API_URL = "https://api.sendgrid.com/v3/mail/send"
STATS_URL = "https://api.sendgrid.com/v3/categories/stats"
OPEN_DAYS = 60  # look for new opens of messages this many days old
PEOPLE_PER_ACCOUNT = 100  # most recipients that can be linked to one account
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


def build_email(account, email, name, subject, body, code):
    """code stands for the person in SendGrid's open numbers. Opens can only be counted in the HTML part."""
    unsubscribe = account["unsubscribe_email"]
    text = (
        f"Hello {name or 'there'},\n\n{body}\n\n--\n"
        f"{account['company_name']}, {account['company_address']}\n"
        f"You get this because you registered for our news. "
        f"To stop, email {unsubscribe} with the subject \"unsubscribe\"."
    )
    return {
        "personalizations": [{"to": [{"email": email}]}],
        "from": {"email": account["from_email"], "name": account["company_name"]},
        "subject": subject,
        "content": [{"type": "text/plain", "value": text},
                    {"type": "text/html", "value": '<div style="font-family: sans-serif">'
                     + html.escape(text).replace("\n", "<br>\n") + "</div>"}],
        "categories": [code],
        "tracking_settings": {"open_tracking": {"enable": True},
                              "click_tracking": {"enable": False, "enable_text": False}},
        "headers": {"List-Unsubscribe": f"<mailto:{unsubscribe}?subject=unsubscribe>"},
    }


def send_email(api_key, data):
    request = urllib.request.Request(
        API_URL,
        data=json.dumps(data).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=30):
        pass  # any 2xx means SendGrid accepted it


def read_stats(api_key, codes, first_day):
    """SendGrid's numbers for each day and code. It allows 10 codes at a time."""
    query = urllib.parse.urlencode([("start_date", first_day), ("aggregated_by", "day"),
                                    *(("categories", code) for code in codes)])
    request = urllib.request.Request(f"{STATS_URL}?{query}", headers={"Authorization": f"Bearer {api_key}"})
    with urllib.request.urlopen(request, timeout=30) as answer:
        return json.load(answer)


def check_opens(accounts):
    """Read and save the opens. accounts is [(name, API key, {code: email})]. Returns the problems, one text each."""
    problems = []
    first_day = (date.today() - timedelta(days=OPEN_DAYS)).isoformat()
    for name, api_key, people in accounts:
        codes, opens = list(people), {}
        try:
            for i in range(0, len(codes), 10):
                for day in read_stats(api_key, codes[i:i + 10], first_day):
                    for row in day["stats"]:
                        if row["name"] in people and row["metrics"]["unique_opens"]:
                            opens[people[row["name"]], day["date"]] = row["metrics"]["unique_opens"]
        except urllib.error.HTTPError as error:
            problems.append(f"{name}: " + (
                "this API key can't read the opens. In SendGrid, open Settings > API Keys and give it read access to Stats."
                if error.code in (401, 403) else f"SendGrid could not give the opens (error {error.code})."))
        except (OSError, ValueError, KeyError, TypeError) as error:
            problems.append(f"{name}: the opens could not be read. {error}")
        db.save_opens(name, opens)
    return problems


def is_limit(problem):
    """True if SendGrid refused an email because the account used all its emails."""
    return "maximum credits exceeded" in problem.lower()


def explain(code, detail):
    hints = {
        401: "The API key is wrong or was deleted.",
        403: "The sender email isn't verified, or the key has no Mail Send permission.",
        429: "SendGrid says there were too many requests. Wait before trying again.",
    }
    return f"{hints.get(code, 'SendGrid refused the email.')} (error {code})\n{detail}"


def deliver(account, api_key, jobs, report):
    """Send one by one and stop at the first problem. Returns the number accepted.

    Each job is a dict with email, name, subject and body.
    """
    count = 0
    for job in jobs:
        email = job["email"]
        try:
            news_id = db.save_news(job["subject"], job["body"])
            code = db.open_code(email)
        except Exception as error:
            report(f"STOPPED at {email}: could not save to the database, so it was not sent. {error}")
            return count
        try:
            send_email(api_key, build_email(account, email, job["name"], job["subject"], job["body"], code))
        except urllib.error.HTTPError as error:
            report(f"STOPPED at {email}: {explain(error.code, error.read().decode(errors='replace'))}")
            return count
        except Exception as error:
            report(f"STOPPED at {email}: {error}\nCheck SendGrid's Activity page before you retry.")
            return count
        count += 1
        report(f"Accepted by SendGrid: {email}")
        try:
            db.record_sent(news_id, email, account)
        except Exception as error:
            report(f"STOPPED: {email} was sent, but that could not be saved ({error}). "
                   "A retry would email this person again.")
            return count
    return count


def deliver_daily(account, api_key, jobs, report, keep_going):
    """Send the daily messages that are due now. Returns a reason to stop automatic sending, or ''.

    Each job is a dict with email, name, subject, body, day and time.
    keep_going() is asked before each one, so Stop bot also stops a list that is half sent.
    """
    for job in jobs:
        if not keep_going():
            return ""
        key = job["email"], job["day"], job["time"]
        label = f"{job['email']}, {job['time']}"
        try:
            code = db.open_code(job["email"])
            db.claim_daily(*key, db.save_news(job["subject"], job["body"]), account)
        except Exception as error:
            return f"The database could not be written, so {label} was not sent. {error}"
        try:
            send_email(api_key, build_email(account, job["email"], job["name"], job["subject"], job["body"], code))
        except urllib.error.HTTPError as error:
            if error.code < 500:  # refused: the next ones would be refused too
                db.release_daily(*key)
                return f"{label}: {explain(error.code, error.read().decode(errors='replace'))}"
            db.finish_daily(*key, f"error {error.code}")
            report(f"Problem at SendGrid for {label} (error {error.code}). It will not be sent again.")
        except Exception as error:
            db.finish_daily(*key, "unknown")
            report(f"Connection problem for {label}: {error}. Check SendGrid's Activity page.")
        else:
            db.finish_daily(*key, "accepted")
            report(f"Accepted by SendGrid: {label}")
    return ""
