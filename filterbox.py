"""A select box that filters its list when you press keys."""
import tkinter as tk
from tkinter import ttk

ROWS = 14  # most rows the list shows at once
NOTHING = "Nothing found"


def matches(typed, values):
    """The values that contain every typed word. Those that start with the text come first."""
    typed = typed.strip().casefold()
    found = [v for v in values if all(word in v.casefold() for word in typed.split())]
    return sorted(found, key=lambda v: not v.casefold().startswith(typed))


class FilterBox(ttk.Combobox):
    """Used like a read-only ttk.Combobox, also with <<ComboboxSelected>>.

    Keys never change the text in the box. They filter the list, and the box changes when an option is chosen.
    Windows' own list can't do that, so this shows its own.
    """

    def __init__(self, parent, values=(), extra=None, nothing=NOTHING, notes=None):
        """extra(typed) can return more options for what was typed. nothing is shown when no option fits.
        notes() can return {option: text to show at its right}, and is asked each time the list opens."""
        super().__init__(parent, values=list(values), state="readonly")
        self.extra, self.nothing, self.notes = extra, nothing, notes
        self.shown_notes = {}
        self.is_open = False
        self.keys = ""  # what was typed since the list opened
        self.popup = tk.Toplevel(self)
        self.popup.title("List")  # else it gets the app's name, and show_open_copy finds it instead of the app
        self.popup.withdraw()
        self.popup.overrideredirect(True)
        self.popup.attributes("-topmost", True)
        self.hint = tk.Label(self.popup, anchor="w", fg="#0067c0", bg="#f0f0f0")
        look = dict(activestyle="none", exportselection=False, takefocus=0, relief="flat", borderwidth=0,
                    highlightthickness=0, font="TkDefaultFont")
        self.popup.config(borderwidth=1, relief="solid")
        self.list = tk.Listbox(self.popup, **look)
        self.side = tk.Listbox(self.popup, justify="right", **look)  # the notes, row by row next to the list
        self.scroll = ttk.Scrollbar(self.popup, command=self.scroll_to, takefocus=0)
        self.list.config(yscrollcommand=self.scroll.set)
        self.list.pack(side="left", fill="both", expand=True)

        self.bind("<Button-1>", self.click)
        self.bind("<Key>", self.key)
        self.bind("<Down>", lambda _event: self.move(1))
        self.bind("<Up>", lambda _event: self.move(-1))
        self.bind("<Return>", self.enter)
        self.bind("<Escape>", lambda _event: self.close())
        self.bind("<MouseWheel>", self.wheel)
        self.bind("<FocusOut>", lambda _event: self.close())
        self.bind("<Unmap>", lambda _event: self.close())
        for part in (self.list, self.side):
            part.bind("<Button-1>", lambda _event: "break")  # the keyboard stays in the box
            part.bind("<B1-Motion>", lambda _event: "break")
            part.bind("<Motion>", lambda event: self.highlight(self.list.nearest(event.y)))
            part.bind("<ButtonRelease-1>", self.click_list)
            part.bind("<MouseWheel>", self.wheel)
        window = self.winfo_toplevel()
        window.bind("<Button-1>", self.click_elsewhere, add="+")
        window.bind("<Configure>", self.window_moved, add="+")

    def set(self, value):
        self.close()
        super().set(value)

    def pick(self, value):
        self.set(value)
        self.event_generate("<<ComboboxSelected>>")

    # ----- The list -----

    def open(self, keys=""):
        self.keys = keys
        self.found = matches(keys, [str(value) for value in self.tk.splitlist(self.cget("values"))])
        if keys and self.extra:
            self.found += self.extra(keys.strip())
        self.list.delete(0, "end")
        self.list.insert("end", *(self.found or [self.nothing]))
        self.list.config(fg="black" if self.found else "#888888", height=min(ROWS, len(self.found) or 1))
        if not self.is_open:
            self.shown_notes = self.notes() if self.notes else {}
        if self.shown_notes:
            texts = [self.shown_notes.get(value, "") for value in self.found]
            self.side.delete(0, "end")
            self.side.insert("end", *texts)
            self.side.config(height=self.list.cget("height"), width=max(map(len, self.shown_notes.values())) + 2)
            self.side.pack(side="right", fill="y", before=self.list)
        else:
            self.side.pack_forget()
        self.highlight(self.found.index(self.get()) if self.get() in self.found else 0)
        if keys:
            self.hint.config(text=f"Filter: {keys}")
            self.hint.pack(side="top", fill="x", before=self.list)
        else:
            self.hint.pack_forget()
        if len(self.found) > ROWS:
            self.scroll.pack(side="right", fill="y", before=self.side if self.shown_notes else self.list)
        else:
            self.scroll.pack_forget()
        self.popup.update_idletasks()
        height = self.popup.winfo_reqheight()
        x, y = self.winfo_rootx(), self.winfo_rooty() + self.winfo_height()
        if y + height > self.winfo_screenheight() - 48:  # no room below (48: the taskbar)
            y = max(0, self.winfo_rooty() - height)
        self.popup.geometry(f"{self.winfo_width()}x{height}+{x}+{y}")
        if not self.is_open:
            self.is_open = True
            self.popup.deiconify()
        self.popup.lift()

    def close(self):
        if self.is_open:
            self.is_open = False
            self.popup.withdraw()

    def highlight(self, index):
        for part in (self.list, self.side):
            part.selection_clear(0, "end")
            if self.found:
                part.selection_set(index)
                part.see(index)

    def scroll_to(self, *where):
        self.list.yview(*where)
        self.side.yview(*where)

    # ----- Keyboard and mouse -----

    def key(self, event):
        keys = self.keys if self.is_open else ""
        if event.keysym == "BackSpace":
            if self.is_open:
                self.open(keys[:-1])
        elif event.char and event.char.isprintable():
            self.open((keys + event.char).lstrip())  # Space alone just opens the list
        else:
            return None  # Tab and the like work as usual
        return "break"

    def move(self, step):
        if not self.is_open:
            self.open()
        elif self.found:
            index = self.list.curselection()[0] + step
            self.highlight(max(0, min(len(self.found) - 1, index)))
        return "break"

    def enter(self, _event):
        if self.is_open and self.found:
            self.pick(self.found[self.list.curselection()[0]])
        return "break"

    def wheel(self, event):
        """Scroll the open list. The wheel never changes the choice."""
        if self.is_open:
            self.scroll_to("scroll", -1 if event.delta > 0 else 1, "units")
        return "break"

    def click(self, _event):
        self.focus_set()
        if self.is_open:
            self.close()
        else:
            self.open()
        return "break"

    def click_list(self, event):
        if self.found:
            self.pick(self.found[self.list.nearest(event.y)])
        return "break"

    def click_elsewhere(self, event):
        if event.widget is not self:
            self.close()

    def window_moved(self, event):
        if self.is_open and event.widget is self.winfo_toplevel():
            self.close()
