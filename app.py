"""News Sender: a small desktop app that sends news through SendGrid.

Run:  python app.py
"""
import base64
import ctypes
import queue
import sqlite3
import threading
import tkinter as tk
from ctypes import wintypes
from datetime import date, datetime, timedelta
from tkinter import messagebox, ttk

import db
import sender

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


def parse_people(text):
    """Read 'email' or 'email, name' lines. Returns (people, bad_lines)."""
    good, bad = {}, []
    for line in text.splitlines():
        if not line.strip():
            continue
        email, _, name = line.partition(",")
        email = email.strip().lower()
        if valid_email(email):
            good[email] = name.strip()
        else:
            bad.append(line.strip())
    return good, bad


# ---------- Window ----------

class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("News Sender")
        scale = self.winfo_fpixels("1i") / 96  # match the Windows display scale
        self.geometry(f"{int(900 * scale)}x{int(680 * scale)}")
        self.minsize(int(820 * scale), int(660 * scale))
        ttk.Style(self).configure("Treeview", rowheight=int(22 * scale))
        db.setup()
        self.messages = queue.Queue()
        self.busy = False

        tabs = ttk.Notebook(self)
        tabs.pack(fill="both", expand=True, padx=10, pady=10)
        for title, build in (("Send news", self.build_send), ("Recipients", self.build_people),
                             ("SendGrid accounts", self.build_accounts)):
            frame = ttk.Frame(tabs, padding=12)
            tabs.add(frame, text=title)
            build(frame)
        self.refresh_accounts()
        self.refresh_people()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.after(100, self.read_messages)
        self.warned = set()
        self.after(300, self.check_expired)

    # ----- Send tab -----

    def build_send(self, frame):
        frame.columnconfigure(1, weight=1)
        frame.rowconfigure(2, weight=3)
        frame.rowconfigure(6, weight=1)

        ttk.Label(frame, text="Send from").grid(row=0, column=0, sticky="w", pady=4)
        self.account_box = ttk.Combobox(frame, state="readonly")
        self.account_box.grid(row=0, column=1, sticky="ew", pady=4)

        ttk.Label(frame, text="Subject").grid(row=1, column=0, sticky="w", pady=4)
        self.subject = ttk.Entry(frame)
        self.subject.grid(row=1, column=1, sticky="ew", pady=4)

        ttk.Label(frame, text="Message").grid(row=2, column=0, sticky="nw", pady=4)
        self.body = tk.Text(frame, height=8, wrap="word", font=("Segoe UI", 10), undo=True)
        self.body.grid(row=2, column=1, sticky="nsew", pady=4)

        ttk.Label(frame, text="When").grid(row=3, column=0, sticky="w", pady=4)
        row = ttk.Frame(frame)
        row.grid(row=3, column=1, sticky="w", pady=4)
        self.mode = tk.StringVar(value="now")
        ttk.Radiobutton(row, text="Now", variable=self.mode, value="now").pack(side="left")
        ttk.Radiobutton(row, text="At this time:", variable=self.mode, value="later").pack(side="left", padx=(16, 4))
        self.time = ttk.Entry(row, width=18)
        self.time.insert(0, (datetime.now() + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M"))
        self.time.pack(side="left")
        ttk.Label(row, text="this PC's time, up to 72 hours ahead").pack(side="left", padx=8)

        self.summary = ttk.Label(frame)
        self.summary.grid(row=4, column=1, sticky="w", pady=4)
        self.send_button = ttk.Button(frame, text="Send news...", command=self.send)
        self.send_button.grid(row=5, column=1, sticky="w", pady=4)

        ttk.Label(frame, text="Results").grid(row=6, column=0, sticky="nw", pady=4)
        self.results = tk.Text(frame, height=6, wrap="word", state="disabled", font=("Segoe UI", 9))
        self.results.grid(row=6, column=1, sticky="nsew", pady=4)

    def send(self):
        account = self.accounts.get(self.account_box.get())
        subject = self.subject.get().strip()
        body = self.body.get("1.0", "end").strip()
        if not account:
            return messagebox.showerror("Send news", "Choose an account that is switched on.")
        if not subject or not body:
            return messagebox.showerror("Send news", "Write a subject and a message.")
        when = None
        if self.mode.get() == "later":
            try:
                when = sender.parse_time(self.time.get().strip())
            except ValueError as error:
                return messagebox.showerror("Send news", str(error))
        problem = sender.why_not_usable(account, when.date() if when else None)
        if problem:
            self.refresh_accounts()
            return messagebox.showerror("Send news", problem)
        try:
            already = db.who_got(db.make_news_id(subject, body))
            api_key = unprotect(account["encrypted_key"])
        except (OSError, ValueError, sqlite3.Error) as error:
            return messagebox.showerror("Send news", str(error))

        subscribed = {e: p["name"] for e, p in self.people.items() if p["subscribed"]}
        recipients = {e: n for e, n in subscribed.items() if e not in already}
        if not recipients:
            return messagebox.showinfo("Send news", "Nobody to send to. Everyone subscribed already got "
                                       "this news, or nobody is subscribed yet.")
        if len(recipients) > sender.MAX_RECIPIENTS:
            return messagebox.showerror("Send news", f"This would go to {len(recipients)} people. "
                                        f"The test limit is {sender.MAX_RECIPIENTS}.")
        if not messagebox.askyesno(
            "Send this news?",
            f"From: {account['from_email']}\nSubject: {subject}\nWhen: {when or 'now'}\n"
            f"Skipped (already got it): {len(subscribed) - len(recipients)}\n\n"
            f"To ({len(recipients)}):\n" + "\n".join(recipients), default="no",
        ):
            return
        self.busy = True
        self.send_button.config(state="disabled")
        self.show(f"Sending to {len(recipients)}...")
        threading.Thread(target=self.work, args=(account, api_key, recipients, subject, body, when)).start()

    def work(self, account, api_key, recipients, subject, body, when):
        count = 0
        try:
            count = sender.deliver(account, api_key, recipients, subject, body, when,
                                   self.messages.put)
        finally:
            self.messages.put(f"Finished: {count} of {len(recipients)} accepted.")
            self.messages.put(None)

    def read_messages(self):
        while not self.messages.empty():
            message = self.messages.get()
            if message is None:
                self.busy = False
                self.send_button.config(state="normal")
            else:
                self.show(message)
        self.after(100, self.read_messages)

    def show(self, text):
        self.results.config(state="normal")
        self.results.insert("end", text + "\n")
        self.results.see("end")
        self.results.config(state="disabled")

    def close(self):
        if self.busy:
            messagebox.showinfo("News Sender", "Please wait until sending is finished.")
        else:
            self.destroy()

    # ----- Recipients tab -----

    def build_people(self, frame):
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        self.people_list = ttk.Treeview(frame, columns=("email", "name", "subscribed"), show="headings")
        for column, title, width in (("email", "Email", 340), ("name", "Name", 200), ("subscribed", "Subscribed", 90)):
            self.people_list.heading(column, text=title)
            self.people_list.column(column, width=width)
        self.people_list.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(frame, command=self.people_list.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.people_list.config(yscrollcommand=scroll.set)

        buttons = ttk.Frame(frame)
        buttons.grid(row=1, column=0, sticky="w", pady=8)
        ttk.Button(buttons, text="Unsubscribe selected", command=self.unsubscribe).pack(side="left")
        ttk.Button(buttons, text="Delete selected", command=self.delete_people).pack(side="left", padx=8)

        box = ttk.LabelFrame(frame, text="Add or update people: one per line, as  email, name", padding=8)
        box.grid(row=2, column=0, sticky="ew")
        box.columnconfigure(0, weight=1)
        self.new_people = tk.Text(box, height=5, font=("Segoe UI", 10))
        self.new_people.grid(row=0, column=0, sticky="ew")
        self.agreed = tk.BooleanVar()
        ttk.Checkbutton(box, text="These people registered and agreed to get our news",
                        variable=self.agreed).grid(row=1, column=0, sticky="w", pady=6)
        ttk.Button(box, text="Save people", command=self.add_people).grid(row=2, column=0, sticky="w")

    def refresh_people(self):
        self.people = db.get_people()
        self.people_list.delete(*self.people_list.get_children())
        for email, person in self.people.items():
            self.people_list.insert("", "end", iid=email, values=(
                email, person["name"], "yes" if person["subscribed"] else "no"))
        count = sum(p["subscribed"] for p in self.people.values())
        self.summary.config(text=f"Subscribed people: {count}   (test limit: {sender.MAX_RECIPIENTS} per send)")

    def change_people(self, change, data, result):
        try:
            change(data)
        except sqlite3.Error as error:
            messagebox.showerror("Recipients", f"Could not save: {error}")
            return False
        self.refresh_people()
        messagebox.showinfo("Recipients", result)
        return True

    def add_people(self):
        good, bad = parse_people(self.new_people.get("1.0", "end"))
        if bad:
            return messagebox.showerror("Recipients", "Please fix these lines:\n\n" + "\n".join(bad[:10]))
        if not good:
            return messagebox.showerror("Recipients", "Type at least one email address.")
        if not self.agreed.get():
            return messagebox.showerror("Recipients", "Only add people who agreed to get your news, "
                                        "then tick the box to confirm.")
        stopped = [e for e in good if e in self.people and not self.people[e]["subscribed"]]
        if stopped and not messagebox.askyesno(
            "Recipients", "These people are unsubscribed. Did they ask to get news again?\n\n"
            + "\n".join(stopped[:10]), default="no"):
            return
        added = sum(email not in self.people for email in good)
        if self.change_people(db.subscribe, good,
                              f"Saved successfully.\n\nAdded: {added}\nUpdated: {len(good) - added}"):
            self.new_people.delete("1.0", "end")
            self.agreed.set(False)

    def unsubscribe(self):
        chosen = self.people_list.selection()
        if chosen:
            self.change_people(db.unsubscribe, chosen, f"Unsubscribed: {len(chosen)}")

    def delete_people(self):
        chosen = self.people_list.selection()
        if chosen and messagebox.askyesno(
            "Recipients", f"Delete {len(chosen)} from the list? This can't be undone.\n\n"
            "If they asked to stop getting news, use Unsubscribe instead, so they aren't added again by mistake.",
            default="no"):
            self.change_people(db.delete_people, chosen, f"Deleted: {len(chosen)}")

    # ----- Accounts tab -----

    def build_accounts(self, frame):
        frame.columnconfigure(1, weight=1)
        frame.rowconfigure(0, weight=1)
        left = ttk.Frame(frame)
        left.grid(row=0, column=0, sticky="ns", padx=(0, 16))
        self.ticked = set()
        self.account_list = ttk.Treeview(left, columns=("tick", "name", "use", "ends"),
                                         show="headings", selectmode="browse")
        scale = self.winfo_fpixels("1i") / 96
        self.account_list.heading("tick", text="\u2610", command=self.tick_all)
        self.account_list.heading("name", text="Account", anchor="w")
        self.account_list.heading("use", text="Use")
        self.account_list.heading("ends", text="Trial ends")
        self.account_list.tag_configure("off", foreground="#888888")
        self.account_list.tag_configure("expired", foreground="#c62828")
        self.account_list.column("tick", width=int(32 * scale), stretch=False, anchor="center")
        self.account_list.column("name", width=int(120 * scale))
        self.account_list.column("use", width=int(66 * scale), stretch=False, anchor="center")
        self.account_list.column("ends", width=int(84 * scale), stretch=False, anchor="center")
        self.account_list.pack(fill="y", expand=True)
        self.account_list.bind("<<TreeviewSelect>>", self.pick_account)
        self.account_list.bind("<Button-1>", self.click_account)
        self.account_list.bind("<space>", lambda _event: self.tick(self.account_list.focus()))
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
            self.errors[field] = tk.Label(form, fg="#c62828", font=("Segoe UI", 8), anchor="w", pady=0)
            self.errors[field].grid(row=i * 3 + 2, column=0, columnspan=2, sticky="w", pady=(0, 4))
        self.eye = tk.Button(form, text="\ue7b3", font=("Segoe MDL2 Assets", 10), relief="flat", cursor="hand2",
                             command=lambda: self.show_key(not self.key_visible))
        self.eye.grid(row=4, column=1, padx=(4, 0))
        ttk.Label(form, text="The key is stored encrypted for your Windows user.").grid(
            row=31, column=0, sticky="w", pady=8)
        self.paid = tk.BooleanVar()
        ttk.Checkbutton(form, text="Paid plan (doesn't expire)", variable=self.paid).grid(row=30, column=0, sticky="w")
        ttk.Button(form, text="Save account", command=self.save_account).grid(row=32, column=0, sticky="w")
        self.editing = None
        self.clear_account()

    def refresh_accounts(self):
        self.accounts = db.get_accounts()
        names = list(self.accounts)
        self.ticked &= set(names)
        self.account_list.delete(*self.account_list.get_children())
        for name, account in self.accounts.items():
            end = sender.trial_end(account)
            expired = sender.is_expired(account)
            use = "Expired" if expired else "\u2500\u25cf On" if account["enabled"] else "\u25cb\u2500 Off"
            self.account_list.insert(
                "", "end", iid=name, tags="expired" if expired else "" if account["enabled"] else "off",
                values=(self.tick_mark(name), name, use, end or ("Paid" if account["paid"] else "No date")))
        self.show_all_ticked()
        # Only accounts that are on and not expired can be chosen for sending
        usable = [name for name in names if not sender.why_not_usable(self.accounts[name])]
        self.account_box.config(values=usable)
        if self.account_box.get() not in usable:
            self.account_box.set(usable[0] if len(usable) == 1 else "")

    def check_expired(self):
        """Tell the user once about each expired account: at start, then every hour."""
        expired = {name for name, account in self.accounts.items() if sender.is_expired(account)}
        new = sorted(expired - self.warned)
        self.warned = expired
        if new:
            chosen = self.account_list.selection()
            self.refresh_accounts()
            self.account_list.selection_set(chosen)
            messagebox.showwarning(
                "Account expired", "The free trial has ended, so these accounts are disabled:\n\n"
                + "\n".join(f"{name}  (ended {sender.trial_end(self.accounts[name])})" for name in new)
                + "\n\nIf you bought a plan, open the account and tick \"Paid plan\".")
        self.after(3600 * 1000, self.check_expired)

    def show_all_ticked(self):
        every = bool(self.accounts) and self.ticked == set(self.accounts)
        self.account_list.heading("tick", text="\u2611" if every else "\u2610")

    def tick_all(self):
        self.set_ticked(set() if self.ticked == set(self.accounts) else set(self.accounts))

    def tick_mark(self, name):
        return "\u2611" if name in self.ticked else "\u2610"

    def click_account(self, event):
        """Checkbox: tick. Switch: turn on or off. Anywhere else: open the account."""
        name = self.account_list.identify_row(event.y)
        column = self.account_list.identify_column(event.x)
        if name and column == "#1":
            self.tick(name)
            return "break"
        if name and column == "#3":
            self.switch(name)
            return "break"

    def switch(self, name):
        account = self.accounts[name]
        if sender.is_expired(account):
            return messagebox.showwarning("Account expired", sender.why_not_usable(account))
        try:
            db.set_enabled(name, not account["enabled"])
        except sqlite3.Error as error:
            return messagebox.showerror("Accounts", str(error))
        chosen = self.account_list.selection()
        self.refresh_accounts()
        self.account_list.selection_set(chosen)  # the open form stays as it is

    def tick(self, name):
        if name in self.accounts:
            self.set_ticked(self.ticked ^ {name})

    def set_ticked(self, ticked):
        self.ticked = ticked
        for name in self.accounts:
            self.account_list.set(name, "tick", self.tick_mark(name))
        self.show_all_ticked()
        if len(ticked) == 1:  # one ticked account becomes the one to send from, if it can send
            name = next(iter(ticked))
            if not sender.why_not_usable(self.accounts[name]):
                self.account_box.set(name)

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
        if wrong:
            self.form[wrong[0]].focus_set()
            return
        values = {field: entry.get().strip() for field, entry in self.form.items()}
        values["created_on"] = datetime.strptime(values["created_on"], "%Y-%m-%d").date().isoformat()
        values["paid"] = int(self.paid.get())
        values["enabled"] = self.accounts[self.editing]["enabled"] if self.editing else 1
        try:
            values["encrypted_key"] = protect(values.pop("key"))
            db.save_account(self.editing, values)
        except (OSError, sqlite3.Error) as error:
            return messagebox.showerror("Accounts", f"Could not save: {error}")
        result = f"\"{values['name']}\" was {'updated' if self.editing else 'added'} successfully."
        self.refresh_accounts()
        self.clear_account()
        expired = sender.is_expired(values)
        if expired:
            self.warned.add(values["name"])  # this popup already says so
        show = messagebox.showwarning if expired else messagebox.showinfo
        show("Accounts", f"{result}\n\n{sender.trial_status(values)}")

    def delete_accounts(self):
        names = sorted(self.ticked)
        if not names:
            return messagebox.showinfo("Accounts", "Tick the accounts you want to delete first.")
        if not messagebox.askyesno("Accounts", "Delete these accounts from this app? This can't be undone.\n\n"
                                   + "\n".join(names), default="no"):
            return
        try:
            db.delete_accounts(names)
        except sqlite3.Error as error:
            return messagebox.showerror("Accounts", f"Could not delete: {error}")
        self.refresh_accounts()
        self.clear_account()
        messagebox.showinfo("Accounts", f"Deleted: {len(names)}")


if __name__ == "__main__":
    ctypes.windll.shcore.SetProcessDpiAwareness(1)  # sharp text on high-DPI screens
    App().mainloop()
