"""To Real Guys: a small desktop app that sends news through SendGrid.

Run:  python app.py
"""
import base64
import ctypes
import queue
import sqlite3
import threading
import tkinter as tk
from ctypes import wintypes
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tkinter import messagebox, ttk

import daily
import db
import sender
import stats
import zones
from filterbox import FilterBox

APP_NAME = "To Real Guys"  # shown in the title bar and the popups
ICON_FILE = Path(__file__).with_name("icon.ico")

ACCOUNT_FIELDS = [
    ("from_email", "Verified sender email"),
    ("company_name", "Company name"),
    ("company_address", "Company postal address"),
    ("unsubscribe_email", "Email for unsubscribe requests"),
    ("created_on", "Date you created the SendGrid account (YYYY-MM-DD)"),
]


# ---------- API key protection (Windows DPAPI) ----------

class Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]


def _dpapi(function_name, raw):
    buffer = ctypes.create_string_buffer(raw, len(raw))
    source = Blob(len(raw), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    result = Blob()
    function = getattr(ctypes.WinDLL("crypt32", use_last_error=True), function_name)
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise OSError("Windows could not protect or read the API key.")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        free = ctypes.WinDLL("kernel32").LocalFree
        free.argtypes = [ctypes.c_void_p]
        free(ctypes.cast(result.data, ctypes.c_void_p))


def protect(text):
    """Encrypt so only this Windows user on this PC can read it."""
    return base64.b64encode(_dpapi("CryptProtectData", text.encode())).decode()


def unprotect(text):
    return _dpapi("CryptUnprotectData", base64.b64decode(text)).decode()


# ---------- Checking what the user types ----------

def valid_email(text):
    name, _, domain = text.partition("@")
    return bool(name and "." in domain and "@" not in domain
                and not any(c.isspace() or c in ',;<>"' for c in text))


# ---------- Window ----------

def show_icon(window):
    """Use the app's icon for this window and every window it opens."""
    try:
        window.iconbitmap(default=str(ICON_FILE))
    except tk.TclError:
        pass  # a missing icon file must not stop the app



NO_ACCOUNT = "No account is on. Switch one on in the SendGrid accounts page."
EVERYONE = "All subscribed people"
ALL_ACCOUNTS = "All accounts (each person gets it from their own account)"
BOT_OFF = "The bot is stopped. Click \"Start bot\" on the Send news page."
ON, OFF = "\u2500\u25cf On", "\u25cb\u2500 Off"


class TickList(ttk.Treeview):
    """A list with a checkbox on each row, a check-all box and cells that react to a click."""

    def __init__(self, parent, columns, cells, on_open=None, on_tick=None):
        """cells is {column: function(row)}, called when that cell is clicked.
        on_tick is called when other rows become ticked."""
        super().__init__(parent, columns=["tick"] + [c[0] for c in columns], show="headings", selectmode="browse")
        self.ticked = set()
        self.cells, self.on_tick = cells, on_tick
        scale = self.winfo_fpixels("1i") / 96
        self.heading("tick", command=self.tick_all)
        self.column("tick", width=int(32 * scale), stretch=False, anchor="center")
        for column, title, width, is_text in columns:
            anchor = "w" if is_text else "center"
            self.heading(column, text=title, anchor=anchor)
            self.column(column, width=int(width * scale), stretch=is_text, anchor=anchor)
        self.tag_configure("off", foreground="#888888")
        self.tag_configure("expired", foreground="#c62828")
        self.tag_configure("paused", foreground="#b26a00")
        if on_open:
            self.bind("<<TreeviewSelect>>", on_open)
        self.bind("<Button-1>", self.click)
        self.bind("<space>", lambda _event: self.tick(self.focus()))

    def fill(self, rows):
        """rows is {id: (values, tag)}. Ticks and the open row are kept."""
        opened = [row for row in self.selection() if row in rows]
        self.delete(*self.get_children())
        for row, (values, tag) in rows.items():
            self.insert("", "end", iid=row, values=("", *values), tags=tag)
        self.selection_set(opened)
        self.show_ticks(self.ticked & set(rows))

    def show_ticks(self, ticked):
        changed, self.ticked = ticked != self.ticked, ticked
        rows = self.get_children()
        for row in rows:
            self.set(row, "tick", "\u2611" if row in ticked else "\u2610")
        self.heading("tick", text="\u2611" if rows and len(ticked) == len(rows) else "\u2610")
        if changed and self.on_tick:
            self.on_tick()

    def tick(self, row):
        if row:
            self.show_ticks(self.ticked ^ {row})

    def tick_all(self):
        rows = set(self.get_children())
        self.show_ticks(set() if self.ticked == rows else rows)

    def click(self, event):
        """Checkbox: tick. Special cell: call its function. Anywhere else: open the row."""
        row, column = self.identify_row(event.y), self.identify_column(event.x)
        if not row or not column:
            return
        name = self.column(column, "id")
        if name == "tick":
            self.tick(row)
            return "break"
        if name in self.cells:
            self.cells[name](row)
            return "break"


def error_label(parent):
    return tk.Label(parent, fg="#c62828", font=("Segoe UI", 8), anchor="w", pady=0)


class DefaultsForm(ttk.Frame):
    """The default message and time: the first-time setup page, and later the Settings page."""

    def __init__(self, parent, app, title, button):
        super().__init__(parent, padding=12)
        self.app = app
        self.columnconfigure(0, weight=1)
        self.rowconfigure(5, weight=1)
        ttk.Label(self, text=title, font=("Segoe UI", 14)).grid(row=0, column=0, sticky="w")
        ttk.Label(self, text="People without their own template, time or country get these.").grid(
            row=1, column=0, sticky="w", pady=(4, 12))
        ttk.Label(self, text="Default subject").grid(row=2, column=0, sticky="w")
        self.subject = ttk.Entry(self)
        self.subject.grid(row=3, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(self, text="Default message").grid(row=4, column=0, sticky="w")
        self.body = tk.Text(self, height=9, wrap="word", font=("Segoe UI", 10), undo=True)
        self.body.grid(row=5, column=0, sticky="nsew", pady=(0, 8))
        ttk.Label(self, text="Default country (time zone)").grid(row=6, column=0, sticky="w")
        self.country = FilterBox(self, list(zones.COUNTRIES))
        self.country.grid(row=7, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(self, text="Default time, every day").grid(row=8, column=0, sticky="w")
        self.times = time_box(self, daily.CLOCKS)
        self.times.grid(row=9, column=0, sticky="ew")
        self.problem = error_label(self)
        self.problem.grid(row=10, column=0, sticky="w")
        ttk.Button(self, text=button, command=self.save).grid(row=11, column=0, sticky="w", pady=(4, 0))
        self.load()

    def load(self):
        saved = self.app.defaults or {"subject": "", "body": "", "times": "", "country": ""}
        self.subject.delete(0, "end")
        self.subject.insert(0, saved["subject"])
        self.body.delete("1.0", "end")
        self.body.insert("1.0", saved["body"])
        self.country.set(saved["country"])
        self.times.set(saved["times"])
        self.problem.config(text="")

    def save(self):
        subject, body = self.subject.get().strip(), self.body.get("1.0", "end").strip()
        try:
            times = ", ".join(daily.parse_times(self.times.get()))
            country = self.country.get()
            if not subject or not body or not country or not times:
                raise ValueError("Fill in the subject, the message, the country and the time.")
            if self.app.busy:
                raise ValueError("Please wait until sending is finished.")
            db.save_defaults(subject, body, times, country)
        except (ValueError, sqlite3.Error) as error:
            return self.problem.config(text=str(error))
        self.app.defaults_saved()


def typed_date(text):
    """A full date typed in the end date box becomes an option there."""
    try:
        return [daily.parse_end_date(text)]
    except ValueError:
        return []


def typed_time(text):
    """A full time typed in a time box becomes an option there."""
    try:
        times = daily.parse_times(text) if len(text.partition(":")[2]) == 2 else []
    except ValueError:
        return []
    return [clock for clock in times if clock not in daily.CLOCKS]


def time_box(parent, choices):
    return FilterBox(parent, choices, typed_time, "Nothing found. You can type a full time, like 08:30")


def fits(search, email, name):
    """True if every word of the search is in the email or the name."""
    return all(word in f"{email} {name}".casefold() for word in search.casefold().split())


def short_list(emails, most=10):
    """The first few emails, so a popup always fits on the screen."""
    emails = list(emails)
    more = len(emails) - most
    return "\n".join(emails[:most]) + (f"\n...and {more} more" if more > 0 else "")


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_NAME)
        show_icon(self)
        scale = self.winfo_fpixels("1i") / 96  # match the Windows display scale
        self.geometry(f"{int(1170 * scale)}x{int(720 * scale)}")
        self.minsize(int(1170 * scale), int(680 * scale))
        ttk.Style(self).configure("Treeview", rowheight=int(22 * scale))
        db.setup()
        self.defaults = db.get_defaults()
        self.messages = queue.Queue()
        self.busy = False
        self.checking_opens, self.open_problems = False, []
        self.bot_on, self.bot_started = db.get_bot()
        self.accounts, self.people = {}, {}
        self.limit_notes = {}  # {account name: why it waits}, when it used all its emails
        self.stopped = {}  # {account name: reason}, after a problem with that account
        self.refused = {}  # {account name: when to try again, after SendGrid said its limit is used}
        self.daily_paused = False  # after a problem, until an account or person changes, or Start bot

        self.tabs = tabs = ttk.Notebook(self)
        for title, build in (("Send news", self.build_send), ("Message templates", self.build_templates),
                             ("Recipients", self.build_people),
                             ("SendGrid accounts", self.build_accounts),
                             ("Analyze", self.build_analyze), ("Settings", self.build_settings)):
            frame = ttk.Frame(tabs, padding=12)
            tabs.add(frame, text=title)
            build(frame)
        self.refresh_accounts()
        self.refresh_templates()
        self.reset_send()
        self.clear_person()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.after(100, self.read_messages)
        self.warned = set()
        # The same order as the pages above
        self.page_resets = [self.reset_send, self.reset_templates, self.reset_people, self.reset_accounts,
                            self.reset_analyze, self.settings_form.load]
        tabs.bind("<<NotebookTabChanged>>", lambda _event: self.page_resets[tabs.index("current")]())
        self.setup_page = None
        if self.defaults:
            self.show_main()
        else:
            self.setup_page = DefaultsForm(self, self, "Set these before you start", "Save and continue")
            self.setup_page.pack(fill="both", expand=True, padx=10, pady=10)
        self.after(300, self.check_expired)
        self.after(1000, self.daily_tick)

    # ----- A page starts fresh each time it is opened -----

    def reset_send(self):
        """The results stay: they are the only place that shows what was sent."""
        self.send_from = next(iter(self.accounts)) if len(self.accounts) == 1 else None
        self.show_send_from()
        self.to_box.set(EVERYONE)
        self.template_box.set("")
        self.subject.delete(0, "end")
        self.body.delete("1.0", "end")

    def reset_templates(self):
        self.template_list.show_ticks(set())
        self.template_list.yview_moveto(0)
        self.clear_template()

    def reset_people(self):
        self.group = None
        self.person_search.delete(0, "end")
        self.show_people()
        self.people_list.yview_moveto(0)
        self.clear_person()

    def reset_accounts(self):
        self.account_list.show_ticks(set())
        self.account_list.yview_moveto(0)
        self.clear_account()

    # ----- Setup and Settings -----

    def show_main(self):
        if self.setup_page:
            self.setup_page.destroy()
            self.setup_page = None
        self.tabs.pack(fill="both", expand=True, padx=10, pady=10)

    def build_settings(self, frame):
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        self.settings_form = DefaultsForm(frame, self, "Default settings", "Save settings")
        self.settings_form.grid(row=0, column=0, sticky="nsew")

    def defaults_saved(self):
        self.refresh_templates()
        self.settings_form.load()
        self.clear_person()
        self.show_main()
        count = self.count_active()
        messagebox.showinfo("Settings", f"The settings were saved successfully.\n\nPeople who get daily messages now: {count}"
                            + ("" if self.bot_on else f"\n\n{BOT_OFF}"))

    # ----- Send tab -----

    def build_send(self, frame):
        frame.columnconfigure(1, weight=1)
        frame.rowconfigure(4, weight=3)
        frame.rowconfigure(7, weight=1)

        ttk.Label(frame, text="Send from").grid(row=0, column=0, sticky="w", pady=4)
        self.send_from = None  # the account chosen here, or None for all accounts
        self.from_box = FilterBox(frame, notes=self.left_notes)
        self.from_box.grid(row=0, column=1, sticky="ew", pady=4)
        self.from_box.bind("<<ComboboxSelected>>", self.pick_send_from)

        ttk.Label(frame, text="Send to").grid(row=1, column=0, sticky="w", pady=4)
        self.to_box = FilterBox(frame)
        self.to_box.grid(row=1, column=1, sticky="ew", pady=4)

        ttk.Label(frame, text="Template").grid(row=2, column=0, sticky="w", pady=4)
        self.template_box = FilterBox(frame)
        self.template_box.grid(row=2, column=1, sticky="ew", pady=4)
        self.template_box.bind("<<ComboboxSelected>>", self.use_template)

        ttk.Label(frame, text="Subject").grid(row=3, column=0, sticky="w", pady=4)
        self.subject = ttk.Entry(frame)
        self.subject.grid(row=3, column=1, sticky="ew", pady=4)

        ttk.Label(frame, text="Message").grid(row=4, column=0, sticky="nw", pady=4)
        self.body = tk.Text(frame, height=8, wrap="word", font=("Segoe UI", 10), undo=True)
        self.body.grid(row=4, column=1, sticky="nsew", pady=4)

        self.send_button = ttk.Button(frame, text="Send news", command=self.send)
        self.send_button.grid(row=5, column=1, sticky="w", pady=4)

        ttk.Label(frame, text="Daily bot").grid(row=6, column=0, sticky="w", pady=4)
        row = ttk.Frame(frame)
        row.grid(row=6, column=1, sticky="w", pady=4)
        self.start_button = ttk.Button(row, text="Start bot", command=self.start_bot)
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(row, text="Stop bot", command=self.stop_bot)
        self.stop_button.pack(side="left", padx=8)
        self.bot_label = ttk.Label(row)
        self.bot_label.pack(side="left", padx=4)

        ttk.Label(frame, text="Results").grid(row=7, column=0, sticky="nw", pady=4)
        self.results = tk.Text(frame, height=6, wrap="word", state="disabled", font=("Segoe UI", 9))
        self.results.grid(row=7, column=1, sticky="nsew", pady=4)

    def use_template(self, _event=None):
        """Copy the chosen template into the subject and message boxes."""
        template = self.templates[self.template_box.get()]
        typed = self.subject.get().strip(), self.body.get("1.0", "end").strip()
        saved = {(x["subject"], x["body"]) for x in self.templates.values()}
        if any(typed) and typed not in saved and not messagebox.askyesno(
                "Send news", "Replace the subject and message you typed with this template?", default="no"):
            self.template_box.set("")
            return
        self.subject.delete(0, "end")
        self.subject.insert(0, template["subject"])
        self.body.delete("1.0", "end")
        self.body.insert("1.0", template["body"])

    def show_send_from(self):
        """List the accounts and the people of the chosen one, and keep both choices if they still exist."""
        self.from_choices = {ALL_ACCOUNTS: None}
        for name, account in self.accounts.items():
            state = "" if self.state(name) == "on" else f", {self.state(name)}"
            self.from_choices[f"{name}  ({account['from_email']}{state})"] = name
        lost = self.send_from not in self.from_choices.values()  # deleted or renamed
        if lost:
            self.send_from = None
        self.from_box.config(values=list(self.from_choices))
        self.from_box.set(next(text for text, name in self.from_choices.items() if name == self.send_from))
        choices = [EVERYONE, *self.can_get_news()]
        self.to_box.config(values=choices)
        if lost or self.to_box.get() not in choices:  # never turn one person or account into everyone
            self.to_box.set("")

    def left_notes(self):
        """{account in "Send from": how many emails it can still send}"""
        left, notes = self.left_today(), {}
        for text, name in self.from_choices.items():
            if name:
                count = 0 if name in self.limit_notes else left[name]
                period = "this month" if self.accounts[name]["paid"] else "today"
                notes[text] = "Monthly limit not set" if count is None else f"{count:,} left {period}"
        return notes

    def pick_send_from(self, _event=None):
        self.send_from = self.from_choices[self.from_box.get()]
        self.show_send_from()

    def can_get_news(self):
        """The subscribed people of the account chosen in "Send from"."""
        return [e for e, p in self.people.items() if p["subscribed"] and self.send_from in (None, p["account"])]

    def send(self):
        subject = self.subject.get().strip()
        body = self.body.get("1.0", "end").strip()
        chosen = self.to_box.get()
        if not chosen:
            return messagebox.showerror("Send news", "Choose who gets this news in the \"Send to\" box.")
        if not subject or not body:
            return messagebox.showerror("Send news", "Write a subject and a message.")
        try:
            already = db.who_got(db.make_news_id(subject, body))
        except sqlite3.Error as error:
            return messagebox.showerror("Send news", str(error))
        recipients = [e for e in self.can_get_news() if chosen in (EVERYONE, e)]
        if not recipients:
            return messagebox.showinfo("Send news", "Nobody to send to. Nobody is subscribed yet.")
        # Everyone gets it from their own account. If that one can't send, no other account does it instead.
        self.check_limit()
        left = self.left_today()
        groups, lines, problems = [], [], []
        names = sorted({self.people[e]["account"] for e in recipients})
        most = max(2, 10 // len(names))  # with many accounts, fewer people of each fit in the popup
        for name in names:
            emails = [e for e in recipients if self.people[e]["account"] == name]
            problem = self.why_not(name) or self.limit_notes.get(name)
            if not problem and left[name] is not None and len(emails) > left[name]:
                problem = f"This would send {len(emails)} emails, but it can send only {left[name]} more today."
            if not problem:
                try:
                    api_key = unprotect(self.accounts[name]["encrypted_key"])
                except (OSError, ValueError) as error:
                    problem = str(error)
            if problem:
                problems.append(f"{name or 'No account'}: {problem}\n" + short_list(emails, most))
                continue
            groups.append((self.accounts[name], api_key, [
                {"email": e, "name": self.people[e]["name"], "subject": subject, "body": body} for e in emails]))
            lines.append(f"From {name} ({self.accounts[name]['from_email']}) to {len(emails)}:\n" + short_list(emails, most))
        if not groups:
            return messagebox.showerror("Send news", short_list(problems, 6))
        lines = [short_list(lines, 6)]
        if problems:
            lines.append("WILL NOT GET IT:\n" + short_list(problems, 4))
        again = sum(job["email"] in already for _, _, jobs in groups for job in jobs)
        if not messagebox.askyesno(
            "Send this news now?",
            f"Subject: {subject}\n" + (f"Got this news before, and get it again: {again}\n" if again else "") + "\n"
            + "\n\n".join(lines), default="no",
        ):
            return
        self.show(f"Sending to {sum(len(jobs) for _, _, jobs in groups)}...")
        self.run_in_background(self.work, groups)

    def run_in_background(self, work, *data):
        self.busy = True
        self.send_button.config(state="disabled")
        threading.Thread(target=work, args=data).start()

    def work(self, groups):
        """groups is [(account, API key, jobs)]. A problem with one account doesn't stop the others."""
        count = 0
        try:
            for account, api_key, jobs in groups:
                count += sender.deliver(account, api_key, jobs, lambda text, name=account["name"]: self.report(name, text))
        finally:
            self.messages.put(f"Finished: {count} of {sum(len(jobs) for _, _, jobs in groups)} accepted.")
            self.messages.put(None)

    def daily_work(self, groups):
        try:
            for account, api_key, jobs in groups:
                problem = "An unexpected error happened."
                try:
                    problem = sender.deliver_daily(account, api_key, jobs, self.report_daily, lambda: self.bot_on)
                finally:
                    if problem:
                        self.messages.put(("stop", account["name"], problem))
        finally:
            self.messages.put(None)

    def report(self, name, text):
        self.messages.put(text)
        if sender.is_limit(text):  # pauses the account
            self.messages.put(("stop", name, text))

    def report_daily(self, text):
        self.messages.put(("daily", f"{datetime.now():%Y-%m-%d %H:%M}  {text}"))

    def read_messages(self):
        while not self.messages.empty():
            message = self.messages.get()
            if message is None:
                self.busy = False
                self.send_button.config(state="normal")
                self.check_limit()
                self.refresh_analyze()
            elif isinstance(message, str):
                self.show(message)
            elif message[0] == "opens":
                self.checking_opens, self.open_problems = False, message[1]
                self.opens_button.config(state="normal", text="Check opens now")
                self.refresh_analyze()
            elif message[0] == "daily":
                self.show(message[1])
            elif sender.is_limit(message[2]):
                self.refused[message[1]] = datetime.now() + timedelta(hours=1)
                self.check_limit()
            else:
                self.stop_account(message[1], message[2])
        self.after(100, self.read_messages)

    def show(self, text):
        self.results.config(state="normal")
        self.results.insert("end", text + "\n")
        self.results.see("end")
        self.results.config(state="disabled")

    def close(self):
        if self.busy:
            return messagebox.showinfo(APP_NAME, "Please wait until sending is finished.")
        if self.defaults and self.bot_on and self.count_active() and not messagebox.askyesno(
                APP_NAME, "Daily messages are only sent while this app is open. Close anyway?",
                default="no"):
            return
        self.destroy()

    # ----- Message templates tab -----

    def build_templates(self, frame):
        frame.columnconfigure(1, weight=1)
        frame.rowconfigure(0, weight=1)
        left = ttk.Frame(frame)
        left.grid(row=0, column=0, sticky="ns", padx=(0, 16))
        self.template_list = TickList(left, [("name", "Template", 220, True)], {}, self.pick_template)
        self.template_list.pack(fill="y", expand=True)
        ttk.Button(left, text="New template", command=self.clear_template).pack(fill="x", pady=(8, 4))
        ttk.Button(left, text="Delete ticked templates", command=self.delete_templates).pack(fill="x")

        form = ttk.Frame(frame)
        form.grid(row=0, column=1, sticky="nsew")
        form.columnconfigure(0, weight=1)
        form.rowconfigure(7, weight=1)
        self.template_form, self.template_errors = {}, {}
        for i, (field, title) in enumerate((("name", "Template name"), ("subject", "Subject"), ("body", "Message"))):
            ttk.Label(form, text=title).grid(row=i * 3, column=0, sticky="w")
            if field == "body":
                entry = tk.Text(form, height=8, wrap="word", font=("Segoe UI", 10), undo=True)
            else:
                entry = ttk.Entry(form)
            entry.grid(row=i * 3 + 1, column=0, sticky="nsew")
            self.template_form[field] = entry
            self.template_errors[field] = error_label(form)
            self.template_errors[field].grid(row=i * 3 + 2, column=0, sticky="w", pady=(0, 4))
        ttk.Label(form, text="\"Hello (name)\" and your company details are added to every email automatically.").grid(
            row=9, column=0, sticky="w", pady=(0, 8))
        ttk.Button(form, text="Save template", command=self.save_template).grid(row=10, column=0, sticky="w")
        self.clear_template()

    def refresh_templates(self):
        self.templates, self.defaults = db.get_templates(), db.get_defaults()
        self.template_list.fill({name: ((name,), "") for name in self.templates
                                 if name != db.DEFAULT_TEMPLATE})  # that one is changed on the Settings page
        for box in (self.template_box, self.person_form["template"]):
            box.config(values=list(self.templates))
            if box.get() not in self.templates:
                box.set("")
        self.refresh_people()  # renaming or deleting a template changes their choice

    def fill_template(self, values):
        for field, entry in self.template_form.items():
            start = "1.0" if field == "body" else 0
            entry.delete(start, "end")
            entry.insert(start, values.get(field, ""))
            self.template_errors[field].config(text="")

    def clear_template(self):
        self.template_editing = None
        self.template_list.selection_set(())
        self.fill_template({})

    def pick_template(self, _event=None):
        chosen = self.template_list.selection()
        if chosen and chosen[0] != self.template_editing:
            self.template_editing = chosen[0]
            self.fill_template(self.templates[chosen[0]])

    def save_template(self):
        form, old = self.template_form, self.template_editing
        values = {"name": form["name"].get().strip(), "subject": form["subject"].get().strip(),
                  "body": form["body"].get("1.0", "end").strip()}
        errors = {field: "" if value else "This is required." for field, value in values.items()}
        if values["name"] != old and values["name"] in self.templates:
            errors["name"] = "This name is already used."
        if values["name"] == db.DEFAULT_TEMPLATE:
            errors["name"] = "The default template is changed on the Settings page. Use another name."
        for field, error in errors.items():
            self.template_errors[field].config(text=error)
        if any(errors.values()):
            return
        try:
            db.save_template(old, values)
        except sqlite3.Error as error:
            return messagebox.showerror("Message templates", f"Could not save: {error}")
        self.refresh_templates()
        self.clear_template()
        messagebox.showinfo("Message templates",
                            f"\"{values['name']}\" was {'updated' if old else 'added'} successfully.")

    def delete_templates(self):
        names = sorted(self.template_list.ticked)
        if not names:
            return messagebox.showinfo("Message templates", "Tick the templates you want to delete first.")
        if not messagebox.askyesno("Message templates", "Delete these templates? People who use them get the "
                                   "default template instead. This can't be undone.\n\n"
                                   + "\n".join(names), default="no"):
            return
        try:
            db.delete_templates(names)
        except sqlite3.Error as error:
            return messagebox.showerror("Message templates", f"Could not delete: {error}")
        self.refresh_templates()
        self.clear_template()
        messagebox.showinfo("Message templates", f"Deleted: {len(names)}")

    # ----- Recipients tab -----

    def build_people(self, frame):
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)
        row = ttk.Frame(frame)
        row.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        row.columnconfigure(1, weight=1, uniform="recipients")
        row.columnconfigure(3, weight=1, uniform="recipients")
        ttk.Label(row, text="Show recipients of").grid(row=0, column=0, padx=(0, 8))
        self.group = None  # the account whose people are shown: None is everyone, "" is people without one
        self.group_box = FilterBox(row)
        self.group_box.grid(row=0, column=1, sticky="ew")
        self.group_box.bind("<<ComboboxSelected>>", self.pick_group)
        ttk.Label(row, text="Search email or name").grid(row=0, column=2, padx=(16, 8))
        self.person_search = ttk.Entry(row)
        self.person_search.grid(row=0, column=3, sticky="ew")
        self.person_search.bind("<KeyRelease>", lambda _event: self.show_people())
        columns = [("email", "Email", 200, True), ("name", "Name", 65, True), ("account", "Account", 85, True),
                   ("template", "Template", 85, True), ("country", "Country", 165, True),
                   ("times", "Every day at", 105, True), ("end_date", "End date", 82, False), ("subscribed", "Subscribed", 80, False)]
        # A click on a row edits only that person; the checkboxes choose several
        cells = {column[0]: lambda email: self.people_list.show_ticks({email}) for column in columns}
        cells["subscribed"] = self.switch_person
        self.people_list = TickList(frame, columns, cells, on_tick=self.open_people)
        self.people_list.grid(row=1, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(frame, command=self.people_list.yview)
        scroll.grid(row=1, column=1, sticky="ns")
        self.people_list.config(yscrollcommand=scroll.set)

        self.person_box = box = ttk.LabelFrame(frame, padding=8)
        box.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        self.person_form, self.person_errors = {}, {}
        fields = [("email", "Email"), ("name", "Name (optional)"),
                  ("account", "SendGrid account of their company (full ones are hidden)"),
                  ("template", "Message template"), ("country", "Country (time zone)"),
                  ("times", "Send every day at (choose, or type like 08:30)"),
                  ("end_date", "End date, the last day (choose, or type like 2026-12-31)")]
        for i, (field, title) in enumerate(fields):
            row, column = i // 2 * 3, i % 2
            box.columnconfigure(column, weight=1, uniform="person")
            ttk.Label(box, text=title).grid(row=row, column=column, sticky="w")
            if field in ("account", "template", "country"):
                entry = FilterBox(box)
            elif field == "times":
                entry = time_box(box, [daily.DEFAULT, *daily.CLOCKS])
            elif field == "end_date":
                entry = FilterBox(box, list(daily.END_DATES), typed_date, "Nothing found. You can type a full date, like 2026-12-31")
                entry.bind("<<ComboboxSelected>>", self.pick_end_date)
            else:
                entry = ttk.Entry(box)
                entry.bind("<Return>", lambda _event: self.save_person())
            entry.grid(row=row + 1, column=column, sticky="ew", padx=(0, 8))
            self.person_form[field] = entry
            self.person_errors[field] = error_label(box)
            self.person_errors[field].grid(row=row + 2, column=column, sticky="w")
        self.person_form["country"].config(values=[daily.DEFAULT, *zones.COUNTRIES])
        buttons = ttk.Frame(box)
        buttons.grid(row=12, column=0, columnspan=2, sticky="w", pady=(4, 0))
        for title, command in (("Save", self.save_person), ("New person", self.clear_person),
                               ("Unsubscribe ticked", self.unsubscribe), ("Delete ticked", self.delete_people)):
            ttk.Button(buttons, text=title, command=command).pack(side="left", padx=(0, 8))

    def show_groups(self):
        """List the accounts with their numbers, and keep the chosen one."""
        self.groups = {f"All accounts ({len(self.people)})": None}
        for name in self.accounts:
            off = "" if self.state(name) == "on" else f", {self.state(name)}"
            self.groups[f"{name} ({self.count_people(name)} of {sender.PEOPLE_PER_ACCOUNT}{off})"] = name
        if self.count_people(""):
            self.groups[f"No account ({self.count_people('')})"] = ""
        if self.group not in self.groups.values():
            self.group = None
        self.group_box.config(values=list(self.groups))
        self.group_box.set(next(text for text, name in self.groups.items() if name == self.group))

    def pick_group(self, _event=None):
        self.group = self.groups[self.group_box.get()]
        self.clear_person()  # nobody who is hidden stays ticked
        self.show_people()
        self.people_list.yview_moveto(0)

    def pick_end_date(self, _event=None):
        """Turn a choice like "A week" into its date."""
        box = self.person_form["end_date"]
        country = self.person_form["country"].get()
        if box.get() not in daily.END_DATES:
            return  # a typed date
        box.set(daily.end_date_for(box.get(), self.defaults["country"] if country in ("", daily.DEFAULT) else country))

    def full(self, person):
        """The person with the defaults filled in, also before the defaults are set for the first time."""
        return daily.with_defaults(person, self.defaults or {"times": "", "country": zones.DEFAULT})

    def count_active(self):
        return sum(daily.is_active(self.full(p)) and not self.why_not(p["account"]) for p in self.people.values())

    def refresh_people(self):
        self.daily_paused = False
        self.show_bot()
        self.people = db.get_people()
        self.stopped = {}
        self.show_people()
        self.show_send_from()
        self.show_bot()

    def show_people(self):
        """Fill the list with the people who fit the group and the search, ordered by account.

        Hidden people are unticked, so nobody you can't see is changed or deleted."""
        self.show_groups()
        rows = {}
        for email, p in sorted(self.people.items(), key=lambda item: item[1]["account"].casefold()):
            if self.group not in (None, p["account"]) or not fits(self.person_search.get(), email, p["name"]):
                continue
            state = self.state(p["account"]) if p["account"] in self.accounts else "on"
            tag = "expired" if daily.has_ended(self.full(p)) else "" if p["subscribed"] else "off"
            rows[email] = ((email, p["name"], (p["account"] or "-") + ("" if state == "on" else f" ({state})"),
                            p["template"] or daily.DEFAULT, p["country"] or daily.DEFAULT,
                            p["times"] or daily.DEFAULT, p["end_date"] or "Never", ON if p["subscribed"] else OFF), tag)
        self.people_list.fill(rows)

    def is_full(self, name):
        """True if this account already has its 100 recipients."""
        return self.count_people(name) >= sender.PEOPLE_PER_ACCOUNT

    def count_people(self, name):
        return sum(p["account"] == name for p in self.people.values())

    def account_choices(self, people):
        """The accounts that can be chosen: not full or expired, and the ones these people already have."""
        own = {p["account"] for p in people}
        return [name for name, account in self.accounts.items()
                if name in own or not (self.is_full(name) or sender.is_expired(account))]

    def change_people(self, change, *data):
        """Save a change to recipients, then show it."""
        if self.busy:
            messagebox.showinfo(APP_NAME, "Please wait until sending is finished.")
            return False
        try:
            change(*data)
        except sqlite3.Error as error:
            messagebox.showerror("Recipients", f"Could not save: {error}")
            return False
        self.refresh_people()
        return True

    def clear_person(self):
        self.people_list.show_ticks(set())
        self.open_people()

    def open_people(self):
        """Fill the form: a new person, the one ticked person, or what several ticked people share."""
        ticked = sorted(self.people_list.ticked)
        people = [self.people[email] for email in ticked]
        if not people:
            self.person_box.config(text="New person")
        elif len(people) == 1:
            self.person_box.config(text=f"Edit {ticked[0]}")
        else:
            self.person_box.config(text=f"Edit {len(people)} people (boxes you leave empty stay as they are)")
        # What the form shows when nothing was chosen for a person
        choices = self.account_choices(people)
        self.person_form["account"].config(values=choices)
        only = self.group if self.group in choices else choices[0] if len(choices) == 1 else ""
        shown = {"account": "" if people else only, "template": daily.DEFAULT, "country": daily.DEFAULT,
                 "times": daily.DEFAULT, "end_date": daily.NO_END}
        for field, box in self.person_form.items():
            values = {person[field] or shown.get(field, "") for person in people} or {shown.get(field, "")}
            value = values.pop() if len(values) == 1 else ""
            if field in shown:
                box.set(value)
            else:  # email and name belong to one person only
                box.config(state="normal")
                box.delete(0, "end")
                if len(people) < 2:
                    box.insert(0, value)
                else:
                    box.config(state="disabled")
            self.person_errors[field].config(text="")

    def save_person(self):
        ticked = sorted(self.people_list.ticked)
        many = len(ticked) > 1
        typed = {field: entry.get().strip() for field, entry in self.person_form.items()}
        errors = {}
        if not many:
            typed["email"] = typed["email"].lower()
            if not typed["email"]:
                errors["email"] = "This is required."
            elif not valid_email(typed["email"]):
                errors["email"] = "Enter one full email address, like ana@example.com."
            elif typed["email"] in self.people and typed["email"] not in ticked:
                errors["email"] = "This email is already in the list. Click it there to edit it."
        # Empty stays as it is for several people; for one person it means the default
        kept = [field for field, value in typed.items() if many and not value]
        if not many and not typed["account"]:
            errors["account"] = "Choose an account." if self.account_choices([]) else (
                "Add a SendGrid account first. Every account is full, expired or missing.")
        for field in ("template", "country"):
            if typed[field] == daily.DEFAULT:
                typed[field] = ""
        for field, blank, parse in (("times", daily.DEFAULT, lambda text: ", ".join(daily.parse_times(text))),
                                    ("end_date", daily.NO_END, daily.parse_end_date)):
            try:
                typed[field] = "" if typed[field] in ("", blank) else parse(typed[field])
            except ValueError as error:
                errors[field] = str(error)

        people = {}
        for email in ticked or [None]:
            old = self.people.get(email, {})
            person = {**old, **{k: v for k, v in typed.items() if k not in kept}}
            people[email] = person
            if "end_date" not in errors and person["end_date"] != old.get("end_date", "") and daily.has_ended(self.full(person)):
                errors["end_date"] = "This date has already passed."
        name = typed["account"]
        moved = [email for email in people if self.people.get(email, {}).get("account", "") != name] if name else []
        if moved:
            room = sender.PEOPLE_PER_ACCOUNT - self.count_people(name)
            if len(moved) > room:
                errors["account"] = f"This account has room for {max(0, room)} more ({sender.PEOPLE_PER_ACCOUNT} is the most)."
        for field, label in self.person_errors.items():
            label.config(text=errors.get(field, ""))
        if errors:
            return
        company = self.accounts[name]["company_name"] if name else ""
        others = [email for email in moved if email and self.people[email]["account"] in self.accounts
                  and self.accounts[self.people[email]["account"]]["company_name"].strip().lower() != company.strip().lower()]
        if others and not messagebox.askyesno(
                "Recipients", f"These people will get their messages from another company, \"{company}\":\n\n"
                + "\n".join(others) + "\n\nDid they sign up for news from that company?", default="no"):
            return
        if not self.change_people(db.save_people, people):
            return
        self.clear_person()
        person = next(iter(people.values()))
        lines = [f"{len(people)} people were updated successfully." if many else
                 f"{person['email']} was {'updated' if ticked else 'added'} successfully."]
        if not many:
            full = self.full(person)
            lines.append(f"From \"{full['account']}\"\n\"{full['template']}\" every day at {full['times']}\n{full['country']}\n"
                         + (f"until {full['end_date']}" if full["end_date"] else "with no end date"))
        if any(not p.get("subscribed", True) for p in people.values()):
            lines.append("People whose switch is off get nothing until you turn it on.")
        if any(daily.is_active(self.full({"subscribed": True, **p})) for p in people.values()):
            problem = self.daily_problem() or ("" if many else self.why_not(person["account"]))
            lines.append(f"Daily messages can't be sent yet: {problem}" if problem else
                         "Daily messages are sent automatically while this app is open.")
        messagebox.showinfo("Recipients", "\n\n".join(lines))

    def switch_person(self, email):
        person = self.people[email]
        if not person["subscribed"]:
            if daily.has_ended(self.full(person)):
                return messagebox.showinfo("Recipients", f"The end date {person['end_date']} has passed. "
                                           "Set a new end date first.")
            if not messagebox.askyesno("Recipients", f"{email} is unsubscribed. Did they ask to get news again?",
                                       default="no"):
                return
        self.change_people(db.set_subscribed, [email], not person["subscribed"])

    def unsubscribe(self):
        emails = sorted(self.people_list.ticked)
        if not emails:
            return messagebox.showinfo("Recipients", "Tick the people you want to unsubscribe first.")
        if self.change_people(db.set_subscribed, emails, False):
            messagebox.showinfo("Recipients", f"Unsubscribed: {len(emails)}")

    def delete_people(self):
        emails = sorted(self.people_list.ticked)
        if not emails:
            return messagebox.showinfo("Recipients", "Tick the people you want to delete first.")
        if messagebox.askyesno(
                "Recipients", f"Delete {len(emails)} from the list? This can't be undone.\n\n"
                "If they asked to stop getting news, switch them off instead, so they aren't added again by mistake.",
                default="no") and self.change_people(db.delete_people, emails):
            messagebox.showinfo("Recipients", f"Deleted: {len(emails)}")

    # ----- Daily sending -----

    def why_not(self, name):
        """The reason nothing can be sent from this account, or ''. Its daily limit is not checked here."""
        if name not in self.accounts:
            return "Choose a SendGrid account for these people on the Recipients page."
        return sender.why_not_usable(self.accounts[name])

    def blocked(self):
        """{account name: reason} for accounts whose people don't get their daily messages now."""
        used = {p["account"] for p in self.people.values() if daily.is_active(self.full(p))}
        found = {name: self.stopped.get(name) or self.why_not(name) or self.limit_notes.get(name) for name in sorted(used)}
        return {name: reason for name, reason in found.items() if reason}

    def show_bot(self):
        running = self.bot_on and not self.daily_paused
        blocked = self.blocked() if running else {}
        used = {p["account"] for p in self.people.values() if daily.is_active(self.full(p))}
        broken = [name for name in blocked if name in self.stopped]
        names = ", ".join(name or "no account" for name in blocked)
        green, orange, red = "#2e7d32", "#b26a00", "#c62828"
        if not self.bot_on:
            text, color = "Stopped: no daily messages are sent.", red
        elif self.daily_paused or (broken and len(broken) == len(used)):
            text, color = "Stopped after a problem. See the results below.", red
        elif blocked and len(blocked) == len(used):
            text, color = "Waiting: " + (blocked.popitem()[1] if len(blocked) == 1 else
                                         "these accounts can't send now: " + names), orange
        elif blocked:
            text, color = f"Running, but not for: {names}. See Analyze.", orange
        else:
            text, color = "Running: daily messages are sent at their times while this app is open.", green
        self.start_button.config(state="disabled" if running and not self.stopped else "normal")
        self.stop_button.config(state="normal" if self.bot_on else "disabled")
        self.bot_label.config(text=text, foreground=color)

    def start_bot(self):
        problem = self.sending_problem()
        if problem:
            return messagebox.showerror("Start bot", problem)
        try:
            if not self.bot_on:  # times that passed while it was stopped are not sent late
                db.set_bot(True)
            self.bot_on, self.bot_started = db.get_bot()
        except sqlite3.Error as error:
            return messagebox.showerror("Start bot", f"Could not save: {error}")
        self.daily_paused, self.stopped = False, {}
        self.show_bot()
        count = self.count_active()
        self.show(f"{datetime.now():%Y-%m-%d %H:%M}  Bot started. People who get daily messages: {count}")

    def stop_bot(self):
        self.bot_on = False  # first, so a list that is being sent stops too
        self.daily_paused, self.stopped = False, {}
        self.show_bot()
        self.show(f"{datetime.now():%Y-%m-%d %H:%M}  Bot stopped.")
        try:
            db.set_bot(False)
        except sqlite3.Error as error:
            messagebox.showerror("Stop bot", "The bot is stopped, but that could not be saved. "
                                 f"It will run again when you reopen the app.\n{error}")

    def left_today(self):
        """{account name: emails it can still send today, or None if its limit is unknown}"""
        days = stats.per_day((name, moment) for name, _, moment in db.sent_rows())
        return {name: stats.left(account, days.get(name, {}), date.today())["day"]
                for name, account in self.accounts.items()}

    def check_limit(self):
        """Pause each account that has no emails left, and turn it on again when it has some."""
        left, notes = self.left_today(), {}
        for name, account in self.accounts.items():
            retry = self.refused.get(name)
            if self.why_not(name):
                continue
            if left[name] == 0:
                notes[name] = (f"\"{name}\" used all its emails for {'this month' if account['paid'] else 'today'}. "
                               "It turns on again by itself.")
            elif retry and datetime.now() < retry:
                notes[name] = f"SendGrid says \"{name}\" used all its emails. It turns on again at {retry:%H:%M}."
        old, self.limit_notes = self.limit_notes, notes
        for name in sorted(old.keys() | notes.keys()):
            if name in notes and notes[name] != old.get(name):
                self.show(f"{datetime.now():%Y-%m-%d %H:%M}  Paused: {notes[name]}")
            elif name not in notes and not self.why_not(name):  # not when the user switched it off
                self.show(f"{datetime.now():%Y-%m-%d %H:%M}  On again: \"{name}\" can send now.")
        if old.keys() != notes.keys():
            self.show_accounts()
            self.show_people()
            self.show_send_from()
        self.show_bot()

    def daily_problem(self):
        """The reason no daily messages can be sent at all, or ''."""
        return self.sending_problem() if self.bot_on else BOT_OFF

    def sending_problem(self):
        if not any(account["enabled"] for account in self.accounts.values()):
            return NO_ACCOUNT
        return ""

    def stop_account(self, name, reason):
        """Stop the daily messages of one account. The other accounts go on."""
        self.stopped[name] = reason
        self.show_bot()
        self.show(f"Daily messages stopped for {name or 'people without an account'}. {reason}")
        messagebox.showwarning("Daily messages stopped", f"{name or 'No account'}: {reason}\n\nTo start again, fix it and "
                               "click \"Start bot\" on the Send news page.")

    def stop_daily(self, reason):
        self.daily_paused = True
        self.show_bot()
        self.show(f"Daily messages stopped. {reason}")
        messagebox.showwarning("Daily messages stopped", f"{reason}\n\nTo start again, fix it and "
                               "click \"Start bot\" on the Send news page.")

    def daily_tick(self):
        """Every 15 seconds: send what is due, then unsubscribe people whose end date has passed."""
        try:
            if self.defaults and not self.busy:
                self.run_daily()
        except (OSError, ValueError, KeyError, sqlite3.Error) as error:
            if not self.daily_paused:
                self.stop_daily(str(error))
        self.after(15000, self.daily_tick)

    def run_daily(self):
        self.check_limit()
        now = datetime.now(timezone.utc)
        jobs, done = [], db.daily_done()
        paused, stopped = self.daily_paused, self.stopped
        for email, person in self.people.items() if self.bot_on and not paused else []:
            person = self.full(person)
            # Times from before the last change to this person, the defaults or the bot are never sent late
            changed = max(datetime.fromisoformat(t) for t in (person["changed_at"], self.defaults["changed_at"],
                                                              self.bot_started) if t)
            template = self.templates.get(person["template"])
            for day, clock in daily.due(person, now, changed) if template else []:
                if (email, day, clock) not in done:
                    jobs.append({"account": person["account"], "email": email, "name": person["name"],
                                 "subject": template["subject"],
                                 "body": template["body"], "day": day, "time": clock})
        ended = [email for email, p in self.people.items() if p["subscribed"] and daily.has_ended(self.full(p))]
        if ended:
            db.set_subscribed(ended, False)
            self.refresh_people()
            self.daily_paused, self.stopped = paused, stopped
            self.show_bot()
            self.show(f"End date passed, unsubscribed: {', '.join(ended)}")
        off = {name for name, account in self.accounts.items() if not account["enabled"]}  # the user's choice, no problem
        left, groups, problems = self.left_today(), [], {}
        for name in sorted({job["account"] for job in jobs} - off - set(self.stopped) - set(self.limit_notes)):
            problem = self.why_not(name)
            if not problem:
                try:
                    key = unprotect(self.accounts[name]["encrypted_key"])
                    # Only what this account can still send. None keeps them all.
                    groups.append((self.accounts[name], key, [j for j in jobs if j["account"] == name][:left[name]]))
                except (OSError, ValueError) as error:
                    problem = str(error)
            if problem:
                problems[name] = problem
        if groups:
            self.run_in_background(self.daily_work, groups)
        for name, problem in problems.items():
            self.stop_account(name, problem)

    # ----- Accounts tab -----

    def build_accounts(self, frame):
        frame.columnconfigure(1, weight=1)
        frame.rowconfigure(0, weight=1)
        left = ttk.Frame(frame)
        left.grid(row=0, column=0, sticky="ns", padx=(0, 16))
        self.account_list = TickList(
            left, [("name", "Account", 120, True), ("use", "Use", 66, False), ("ends", "Trial ends", 84, False)],
            {"use": self.switch_account}, self.pick_account)
        self.account_list.pack(fill="y", expand=True)
        ttk.Button(left, text="New account", command=self.clear_account).pack(fill="x", pady=(8, 4))
        ttk.Button(left, text="Delete ticked accounts", command=self.delete_accounts).pack(fill="x")

        form = ttk.Frame(frame)
        form.grid(row=0, column=1, sticky="nsew")
        form.columnconfigure(0, weight=1)
        self.form, self.errors = {}, {}
        fields = [("name", "Name for this account"), ("key", "SendGrid API key (starts with SG.)")] + ACCOUNT_FIELDS
        for i, (field, title) in enumerate(fields):
            ttk.Label(form, text=title).grid(row=i * 3, column=0, sticky="w")
            entry = ttk.Entry(form)
            entry.grid(row=i * 3 + 1, column=0, sticky="ew")
            entry.bind("<KeyRelease>", lambda _event, f=field: self.recheck(f))
            self.form[field] = entry
            self.errors[field] = error_label(form)
            self.errors[field].grid(row=i * 3 + 2, column=0, columnspan=2, sticky="w", pady=(0, 4))
        self.eye = tk.Button(form, text="\ue7b3", font=("Segoe MDL2 Assets", 10), relief="flat", cursor="hand2",
                             command=lambda: self.show_key(not self.key_visible))
        self.eye.grid(row=4, column=1, padx=(4, 0))
        ttk.Label(form, text="The key is stored encrypted for your Windows user.").grid(
            row=31, column=0, sticky="w", pady=8)
        self.paid = tk.BooleanVar()
        row = ttk.Frame(form)
        row.grid(row=29, column=0, sticky="w")
        ttk.Checkbutton(row, text="Paid plan (doesn't expire), emails per month:", variable=self.paid).pack(side="left")
        self.monthly_limit = ttk.Entry(row, width=10)
        self.monthly_limit.pack(side="left", padx=4)
        self.limit_error = error_label(form)
        self.limit_error.grid(row=30, column=0, sticky="w")
        ttk.Button(form, text="Save account", command=self.save_account).grid(row=32, column=0, sticky="w")
        self.editing = None
        self.clear_account()

    def refresh_accounts(self):
        self.daily_paused, self.stopped = False, {}
        self.accounts = db.get_accounts()
        self.check_limit()
        self.show_accounts()
        self.show_send_from()
        self.show_bot()

    def state(self, name):
        """expired, paused (its emails are used up, it turns on again by itself), on, or off (by the user)."""
        account = self.accounts[name]
        return ("expired" if sender.is_expired(account) else "off" if not account["enabled"] else
                "paused" if name in self.limit_notes else "on")

    def show_accounts(self):
        rows = {}
        for name, account in self.accounts.items():
            state = self.state(name)
            use = {"on": ON, "off": OFF}.get(state, state.capitalize())
            end = sender.trial_end(account) or ("Paid" if account["paid"] else "No date")
            rows[name] = (name, use, end), state
        self.account_list.fill(rows)

    def company_account(self, company, but):
        """The other account that is on for this company, or None."""
        return next((name for name, a in self.accounts.items() if a["enabled"] and name != but
                     and a["company_name"].strip().lower() == company.strip().lower()), None)

    def check_expired(self):
        """Tell the user once about each expired account: at start, then every hour."""
        expired = {name for name, account in self.accounts.items() if sender.is_expired(account)}
        new = sorted(expired - self.warned)
        self.warned = expired
        if new:
            self.refresh_accounts()
            messagebox.showwarning(
                "Account expired", "The free trial has ended, so these accounts are disabled:\n\n"
                + "\n".join(f"{name}  (ended {sender.trial_end(self.accounts[name])})" for name in new)
                + "\n\nIf you bought a plan, open the account and tick \"Paid plan\".")
        self.after(3600 * 1000, self.check_expired)

    def switch_account(self, name):
        account = self.accounts[name]
        if sender.is_expired(account):
            return messagebox.showwarning("Account expired", sender.why_not_usable(account))
        try:
            db.set_enabled(name, not account["enabled"])
        except sqlite3.Error as error:
            return messagebox.showerror("Accounts", str(error))
        self.refresh_accounts()
        self.refresh_people()

    def show_key(self, visible):
        self.key_visible = visible
        self.form["key"].config(show="" if visible else "\u2022")
        self.eye.config(fg="#0067c0" if visible else "black")  # blue while the key is visible

    def fill_form(self, values):
        self.show_key(False)
        for field, entry in self.form.items():
            entry.delete(0, "end")
            entry.insert(0, values.get(field, ""))
            self.errors[field].config(text="")
        self.paid.set(bool(values.get("paid")))
        self.monthly_limit.delete(0, "end")
        self.monthly_limit.insert(0, values.get("monthly_limit") or "")
        self.limit_error.config(text="")

    def clear_account(self):
        self.editing = None
        self.account_list.selection_set(())
        self.fill_form({"created_on": date.today().isoformat()})

    def pick_account(self, _event=None):
        chosen = self.account_list.selection()
        if chosen and chosen[0] != self.editing:
            self.editing = chosen[0]
            account = self.accounts[self.editing]
            try:
                key, problem = unprotect(account["encrypted_key"]), ""
            except (OSError, ValueError):
                key, problem = "", "The saved key can't be read on this PC. Enter it again."
            self.fill_form({**account, "key": key})
            self.errors["key"].config(text=problem)

    def find_error(self, field):
        """The message to show under one box, or '' if it is fine."""
        value = self.form[field].get().strip()
        if not value:
            return "This is required."
        if field == "name" and value != self.editing and value in self.accounts:
            return "This name is already used."
        if field == "key" and (not value.startswith("SG.") or any(c.isspace() for c in value)):
            return "Enter a SendGrid key. It starts with SG. and has no spaces."
        if field.endswith("_email") and not valid_email(value):
            return "Enter one full email address, like news@example.com."
        if field == "created_on":
            try:
                created = datetime.strptime(value, "%Y-%m-%d").date()
            except ValueError:
                return "Write the date like this: 2026-12-24"
            if created > date.today():
                return "This date is in the future."
        return ""

    def recheck(self, field):
        """While typing, update a message that is already showing."""
        if self.errors[field].cget("text"):
            self.errors[field].config(text=self.find_error(field))

    def save_account(self):
        wrong = []
        for field in self.form:
            error = self.find_error(field)
            self.errors[field].config(text=error)
            if error:
                wrong.append(field)
        limit = self.monthly_limit.get().strip().replace(",", "")
        limit_ok = not limit or (limit.isascii() and limit.isdigit() and len(limit) < 10)
        self.limit_error.config(text="" if limit_ok else "Write a whole number, like 50000.")
        if wrong:
            self.form[wrong[0]].focus_set()
        if wrong or not limit_ok:
            return
        values = {field: entry.get().strip() for field, entry in self.form.items()}
        values["created_on"] = datetime.strptime(values["created_on"], "%Y-%m-%d").date().isoformat()
        values["paid"] = int(self.paid.get())
        values["monthly_limit"] = int(limit or 0)
        values["enabled"] = self.accounts[self.editing]["enabled"] if self.editing else 0
        active = self.company_account(values["company_name"], self.editing)
        use_it = values["enabled"] if self.editing else not active or sender.is_expired(self.accounts[active])
        try:
            values["encrypted_key"] = protect(values.pop("key"))
            db.save_account(self.editing, values)
            self.refused.pop(values["name"], None)  # it may have a bigger plan now
            if use_it:  # also turns off another account of the same company
                db.set_enabled(values["name"], True)
        except (OSError, sqlite3.Error) as error:
            return messagebox.showerror("Accounts", f"Could not save: {error}")
        result = f"\"{values['name']}\" was {'updated' if self.editing else 'added'} successfully."
        if not self.editing and not use_it:
            result += f"\nIt is off, because \"{active}\" is in use for the same company. Click its switch to use it instead."
        self.refresh_accounts()
        self.refresh_people()  # they follow a new account name
        self.clear_account()
        expired = sender.is_expired(values)
        if expired:
            self.warned.add(values["name"])  # this popup already says so
        show = messagebox.showwarning if expired else messagebox.showinfo
        show("Accounts", f"{result}\n\n{sender.trial_status(values)}")

    def delete_accounts(self):
        names = sorted(self.account_list.ticked)
        if not names:
            return messagebox.showinfo("Accounts", "Tick the accounts you want to delete first.")
        linked = [f"{name} (recipients: {self.count_people(name)})" for name in names if self.count_people(name)]
        if linked:
            return messagebox.showerror(
                "Accounts", "Nothing was deleted, because these accounts still have recipients:\n\n" + short_list(linked)
                + "\n\nOn the Recipients page, choose another account for these people or delete them first. "
                "Unsubscribed people count too.")
        if not messagebox.askyesno("Accounts", "Delete these accounts from this app? This can't be undone.\n\n"
                                   + "\n".join(names), default="no"):
            return
        try:
            db.delete_accounts(names)
        except sqlite3.Error as error:
            return messagebox.showerror("Accounts", f"Could not delete: {error}")
        self.refresh_accounts()
        self.refresh_people()
        self.clear_account()
        messagebox.showinfo("Accounts", f"Deleted: {len(names)}")

    # ----- Analyze tab -----

    def build_analyze(self, frame):
        frame.columnconfigure(1, weight=1)
        frame.rowconfigure(0, weight=1)
        self.sidebar = tk.Listbox(frame, width=17, exportselection=False, activestyle="none", relief="flat",
                                  highlightthickness=1, font=("Segoe UI", 11))
        self.sidebar.grid(row=0, column=0, sticky="ns", padx=(0, 12))
        self.sidebar.bind("<<ListboxSelect>>", lambda _event: self.show_section())
        self.sections = []
        # To add a section later, write one build function and add it here
        for title, build in (("Recipients", self.build_recipient_numbers),
                             ("SendGrid accounts", self.build_account_numbers)):
            section = ttk.Frame(frame)
            section.columnconfigure(0, weight=1)
            section.grid(row=0, column=1, sticky="nsew")
            build(section)
            self.sidebar.insert("end", f"  {title}")
            self.sections.append(section)
        self.open_section(0)

    def open_section(self, index):
        self.sidebar.selection_clear(0, "end")
        self.sidebar.selection_set(index)
        self.show_section()

    def show_section(self):
        chosen = self.sidebar.curselection()
        for index, section in enumerate(self.sections):
            if index in chosen:
                section.grid()
            else:
                section.grid_remove()

    def reset_analyze(self):
        self.open_section(0)
        self.analyze_group, self.recipient_sort = None, ("", False)
        self.search.delete(0, "end")
        self.refresh_analyze()
        self.check_opens()

    def check_opens(self):
        """Ask SendGrid in the background who opened their messages."""
        if self.checking_opens:
            return
        since = (date.today() - timedelta(days=sender.OPEN_DAYS)).isoformat()
        accounts, problems = [], []
        for name, people in db.tracked_since(since).items():
            if name in self.accounts:
                try:
                    accounts.append((name, unprotect(self.accounts[name]["encrypted_key"]), people))
                except (OSError, ValueError) as error:
                    problems.append(f"{name}: {error}")
        self.checking_opens = True
        self.opens_button.config(state="disabled", text="Checking...")
        threading.Thread(target=self.opens_work, args=(accounts, problems), daemon=True).start()

    def opens_work(self, accounts, problems):
        try:
            problems = problems + sender.check_opens(accounts)
        except Exception as error:
            problems = [*problems, f"The opens could not be saved. {error}"]
        self.messages.put(("opens", problems))

    def build_recipient_numbers(self, frame):
        row = ttk.Frame(frame)
        row.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        ttk.Label(row, text="Notices sent to each recipient, and how many they opened").pack(side="left")
        self.opens_button = ttk.Button(row, text="Check opens now", command=self.check_opens)
        self.opens_button.pack(side="right")
        row = ttk.Frame(frame)
        row.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        row.columnconfigure(1, weight=1, uniform="analyze")
        row.columnconfigure(3, weight=1, uniform="analyze")
        ttk.Label(row, text="Show recipients of").grid(row=0, column=0, padx=(0, 8))
        self.recipient_rows, self.analyze_group = [], None  # None is every account, "" is people without one
        self.analyze_box = FilterBox(row)
        self.analyze_box.grid(row=0, column=1, sticky="ew")
        self.analyze_box.bind("<<ComboboxSelected>>", self.pick_analyze_group)
        ttk.Label(row, text="Search email or name").grid(row=0, column=2, padx=(16, 8))
        self.search = ttk.Entry(row)
        self.search.grid(row=0, column=3, sticky="ew")
        self.search.bind("<KeyRelease>", lambda _event: self.show_recipient_rows())
        self.recipient_sort = "", False  # the column, and True for the highest first
        columns = [
            ("account", "Recipient", 205), ("linked", "Account", 90), ("today", "Today", 45), ("week", "This week", 68),
            ("month", "This month", 75), ("total", "In total", 54), ("opened", "Opened", 70), ("problems", "Problems", 64),
            ("last", "Last sent", 112), ("next", "Next notice", 112)]
        self.recipient_list = self.number_list(frame, 2, columns)
        self.recipient_titles = {name: title for name, title, _ in columns}
        for name in self.recipient_titles:
            self.recipient_list.heading(name, command=lambda name=name: self.sort_recipients(name))
        self.recipient_note = ttk.Label(frame)
        self.recipient_note.grid(row=3, column=0, sticky="w", pady=(4, 0))

    def build_account_numbers(self, frame):
        ttk.Label(frame, text="Emails sent, and how many each account can still send").grid(
            row=0, column=0, sticky="w", pady=(0, 4))
        self.usage_list = self.number_list(frame, 1, [
            ("account", "Account", 110), ("status", "Status", 56),
            ("sent_day", "Sent today", 74), ("sent_week", "This week", 70), ("sent_month", "This month", 76),
            ("sent_all", "In total", 56),
            ("left_day", "Left today", 74), ("left_week", "Left this week", 96), ("left_month", "Left this month", 104),
            ("people", "Recipients", 80)])
        ttk.Label(frame, text=f"Free trial: {stats.TRIAL_PER_DAY} emails a day until it ends. Paid plan: the monthly number "
                  "on the SendGrid accounts page.\nWeeks run Monday to Sunday. "
                  "Only emails sent with this app are counted, by the date on this PC.").grid(
            row=2, column=0, sticky="w", pady=(4, 0))

    def number_list(self, frame, row, columns):
        scale = self.winfo_fpixels("1i") / 96
        table = ttk.Treeview(frame, columns=[c[0] for c in columns], show="headings", height=5, selectmode="none")
        for name, title, width in columns:
            anchor = "w" if name in ("account", "linked") else "center"
            table.heading(name, text=title, anchor=anchor)
            table.column(name, width=int(width * scale), anchor=anchor)
        table.tag_configure("off", foreground="#888888")
        table.tag_configure("expired", foreground="#c62828")
        table.tag_configure("paused", foreground="#b26a00")
        table.grid(row=row, column=0, sticky="nsew")
        frame.rowconfigure(row, weight=1)
        scroll = ttk.Scrollbar(frame, command=table.yview)
        scroll.grid(row=row, column=1, sticky="ns")
        table.config(yscrollcommand=scroll.set)
        return table

    def refresh_analyze(self):
        now, today = datetime.now(), date.today()
        rows = db.sent_rows()
        sent = [row for row in rows if row[2] <= now]
        waiting = [row for row in rows if row[2] > now]  # one-time news that SendGrid sends later
        self.show_recipient_numbers(sent, today, self.next_notices(waiting))

        by_account = stats.per_day((account, moment) for account, _, moment in sent)
        with_waiting = stats.per_day((account, moment) for account, _, moment in rows)
        self.usage_list.delete(*self.usage_list.get_children())
        for name, account in self.accounts.items():
            days = by_account.get(name, {})
            used = [stats.sent_between(days, *span) for span in stats.periods(today).values()]
            left = ["Set limit" if n is None else f"{n:,}"
                    for n in stats.left(account, with_waiting.get(name, {}), today).values()]
            state = self.state(name)
            self.usage_list.insert("", "end", tags=state, values=(
                                       name, state.capitalize(), *used, sum(days.values()), *left,
                                           f"{self.count_people(name)} of {sender.PEOPLE_PER_ACCOUNT}"))

    def next_notices(self, waiting):
        """{email: moment of the next notice}, on this PC's clock."""
        problem = self.daily_problem()
        found = [(moment, email) for _, email, moment in waiting]
        for email, person in self.people.items() if self.defaults and not problem else []:
            person, name = self.full(person), person["account"]
            if name in self.stopped or self.why_not(name):
                continue
            # Two days always hold the next one, also when the clocks change
            for moment, _, _ in daily.upcoming(person, datetime.now(timezone.utc), 2):
                pc = moment.astimezone().replace(tzinfo=None)
                if name in self.limit_notes and pc.date() == date.today():
                    continue  # the account has no emails left today
                if not sender.why_not_usable(self.accounts[name], pc.date()):
                    found.append((pc, email))
        coming = {}
        for moment, email in sorted(found):
            coming.setdefault(email, moment)
        return coming

    def show_recipient_numbers(self, sent, today, coming):
        """Work out one row for each recipient. show_recipient_rows puts the chosen ones on the page."""
        by_person = stats.per_day((email, moment) for _, email, moment in sent)
        last, last_account = {}, {}
        for account, email, moment in sent:
            if email not in last or moment >= last[email]:
                last[email], last_account[email] = moment, account
        problems, opened = db.problems_per_person(), db.opened_per_person()
        self.recipient_rows = []
        # People in the list first, then deleted people who still have a history
        for email in [*self.people, *sorted((set(by_person) | set(problems)) - set(self.people))]:
            days, person = by_person.get(email, {}), self.people.get(email)
            used = [stats.sent_between(days, *span) for span in stats.periods(today).values()]
            self.recipient_rows.append({
                "account": email, "name": person["name"] if person else "", "person": person,
                "linked": person["account"] if person else last_account.get(email, ""),
                **dict(zip(("today", "week", "month"), used)), "total": sum(days.values()),
                "opened": opened.get(email), "problems": problems.get(email, 0),
                "last": last.get(email), "next": coming.get(email)})
        self.show_analyze_groups()
        self.show_recipient_rows()

    def show_analyze_groups(self):
        """List the accounts with their number of recipients, and keep the chosen one."""
        linked = [row["linked"] for row in self.recipient_rows]
        self.analyze_groups = {f"All accounts ({len(linked)})": None}
        for name in [*self.accounts, *sorted(set(linked) - set(self.accounts) - {""})]:  # also deleted accounts
            self.analyze_groups[f"{name} ({linked.count(name)})"] = name
        if "" in linked:
            self.analyze_groups[f"No account ({linked.count('')})"] = ""
        if self.analyze_group not in self.analyze_groups.values():
            self.analyze_group = None
        self.analyze_box.config(values=list(self.analyze_groups))
        self.analyze_box.set(next(text for text, name in self.analyze_groups.items() if name == self.analyze_group))

    def pick_analyze_group(self, _event=None):
        self.analyze_group = self.analyze_groups[self.analyze_box.get()]
        self.show_recipient_rows()

    def sort_recipients(self, column):
        """A click on a title sorts by it, and the next click turns the order around."""
        old, backwards = self.recipient_sort
        # Numbers and past dates start with the highest, names and the next notice with the first
        self.recipient_sort = column, not backwards if column == old else column not in ("account", "linked", "next")
        self.show_recipient_rows()

    def show_recipient_rows(self):
        """Show the rows that fit the chosen account and the search, in the chosen order."""
        rows = [row for row in self.recipient_rows if self.analyze_group in (None, row["linked"])
                and fits(self.search.get(), row["account"], row["name"])]
        column, backwards = self.recipient_sort
        if column:
            empty = [row for row in rows if row[column] in (None, "")]  # always at the end
            full = [row for row in rows if row[column] not in (None, "")]
            full.sort(key=lambda row: row[column].casefold() if isinstance(row[column], str) else row[column],
                      reverse=backwards)
            rows = full + empty
        table = self.recipient_list
        for name, title in self.recipient_titles.items():
            table.heading(name, text=title + (("  \u25bc" if backwards else "  \u25b2") if name == column else ""))
        top = table.yview()[0]
        table.delete(*table.get_children())
        for row in rows:
            person = row["person"]
            table.insert("", "end", tags="" if person and person["subscribed"] else "off", values=(
                row["account"] if person else f"{row['account']}  (deleted)", row["linked"] or "-",
                row["today"], row["week"], row["month"], row["total"],
                "{} of {}".format(*row["opened"]) if row["opened"] else "-", row["problems"],
                *(f"{row[when]:%Y-%m-%d %H:%M}" if row[when] else "-" for when in ("last", "next"))))
        table.yview_moveto(top)
        self.show_recipient_note(rows)

    def show_recipient_note(self, rows):
        shown = "" if len(rows) == len(self.recipient_rows) else f"Showing {len(rows)} of {len(self.recipient_rows)} recipients. "
        stopped = "Daily sending is paused after a problem. " if self.daily_paused else ""
        notes = "\n".join(f"{name or 'No account'}: {reason}" for name, reason in self.blocked().items())
        self.recipient_note.config(text=f"{shown}{sum(row['total'] for row in rows)} notices accepted by SendGrid in total. "
                                   "Times are on this PC's clock.\n"
                                   + (f"{stopped}{self.daily_problem() or notes}".strip()
                                      or "Daily notices are sent only while this app is open.")
                                   + "\nOpened: only for messages sent since this was added. It is not exact, because some email "
                                   "apps hide opens and others open by themselves."
                                   + "".join(f"\n{problem}" for problem in self.open_problems))


# ---------- Only one copy at a time ----------

def claim_single_copy():
    """Returns a handle to keep while the app runs, or None if the app is already open.

    Windows releases it by itself when the app closes, even after a crash.
    """
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    handle = kernel32.CreateMutexW(None, False, "Local\\NewsSenderApp")
    already_open = ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS
    return None if already_open else handle


def show_open_copy():
    user32 = ctypes.WinDLL("user32")
    user32.FindWindowW.restype = wintypes.HWND
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    for function in (user32.IsIconic, user32.SetForegroundWindow):
        function.argtypes = [wintypes.HWND]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    root = tk.Tk()
    root.withdraw()
    show_icon(root)
    messagebox.showinfo(APP_NAME, f"{APP_NAME} is already open. You can only open it once.")
    root.destroy()
    window = user32.FindWindowW("TkTopLevel", APP_NAME)
    if window:
        if user32.IsIconic(window):
            user32.ShowWindow(window, 9)  # restore it if it was minimized
        user32.SetForegroundWindow(window)


if __name__ == "__main__":
    ctypes.windll.shcore.SetProcessDpiAwareness(1)  # sharp text on high-DPI screens
    # Without its own id, the taskbar groups this app under Python and shows Python's icon
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(ctypes.c_wchar_p("ToRealGuys.App"))
    single_copy = claim_single_copy()
    if single_copy:
        App().mainloop()
    else:
        show_open_copy()
