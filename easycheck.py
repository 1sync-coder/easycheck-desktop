"""EasyCheck - highlight text in any app, press Ctrl+Shift+G, and get a grammar check.

Runs in the Windows system tray or the Mac menu bar. Settings live in %APPDATA%\\EasyCheck
on Windows and ~/Library/Application Support/EasyCheck on a Mac.
"""
import json
import os
import queue
import sys
import threading
import time
import tkinter as tk
import webbrowser

import pyperclip
import pystray
from PIL import ImageTk

import ui
import updater
from checker import STYLES, check_text, word_diff
from service import Account, ServiceError, load_service_config
from version import VERSION

APP_NAME = "EasyCheck"
IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
if IS_MAC:
    import macos
    CONFIG_DIR = os.path.expanduser(f"~/Library/Application Support/{APP_NAME}")
else:
    import keyboard
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), APP_NAME)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
DEFAULTS = {"api_key": "", "hotkey": "ctrl+shift+g", "default_mode": "fix", "skip_update": ""}

STYLE = {mode: (name, about, verb) for mode, name, about, verb in STYLES}
STYLE["reply"] = ("Reply", "", "Writing a reply")

if IS_WIN:
    import ctypes

    user32 = ctypes.windll.user32
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # crisp text on high-DPI screens
    except Exception:
        pass


# ---------------------------------------------------------------- config ---
def load_config() -> dict:
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    except (OSError, json.JSONDecodeError):
        pass
    if cfg["default_mode"] not in STYLE or cfg["default_mode"] == "reply":
        cfg["default_mode"] = "fix"
    return cfg


def save_config(cfg: dict) -> None:
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)


def api_key(cfg: dict) -> str:
    """A key saved before accounts existed. The app no longer asks for one or shows it."""
    return (cfg.get("api_key") or os.environ.get("ANTHROPIC_API_KEY") or "").strip()


def show_keys(hotkey: str) -> str:
    return " + ".join(part.strip().capitalize() for part in hotkey.split("+"))


def launch_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    pyw = sys.executable.replace("python.exe", "pythonw.exe")
    return f'"{pyw}" "{os.path.abspath(__file__)}"'


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def startup_enabled() -> bool:
    if IS_MAC:
        return macos.startup_enabled()
    if not IS_WIN:
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP_NAME)
            return True
    except OSError:
        return False


def set_startup(enabled: bool) -> None:
    if IS_MAC:
        return macos.set_startup(enabled)
    if not IS_WIN:
        return
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if enabled:
            winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, launch_command())
        else:
            try:
                winreg.DeleteValue(k, APP_NAME)
            except FileNotFoundError:
                pass


# ------------------------------------------------------------ clipboard ---
def _wait_modifiers_released(timeout=2.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if IS_MAC:
            if not macos.modifiers_down():
                return
        elif not any(keyboard.is_pressed(k) for k in ("ctrl", "shift", "alt", "windows")):
            return
        time.sleep(0.02)


def grab_selection():
    """Copy the highlighted text from the active app. Returns (text, old_clipboard)."""
    _wait_modifiers_released()
    try:
        old = pyperclip.paste()
    except Exception:
        old = ""
    sentinel = f"__easycheck_{time.time_ns()}__"
    pyperclip.copy(sentinel)
    macos.send_copy() if IS_MAC else keyboard.send("ctrl+c")
    text = None
    for _ in range(40):  # up to ~1.2 s for slow apps
        time.sleep(0.03)
        try:
            cur = pyperclip.paste()
        except Exception:
            continue
        if cur != sentinel:
            text = cur
            break
    pyperclip.copy(old)
    return text, old


def plain_lines(text: str) -> str:
    """Word and Outlook end lines with \\r\\n and the AI answers with \\n, which looked like a change."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def windows_lines(text: str) -> str:
    """What other Windows apps expect on the clipboard."""
    return plain_lines(text).replace("\n", "\r\n") if IS_WIN else text


def foreground_window():
    if IS_MAC:
        return macos.foreground_app()
    return user32.GetForegroundWindow() if IS_WIN else None


def focus_window(hwnd):
    if IS_MAC:
        return macos.focus_app(hwnd)
    if IS_WIN and hwnd:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(hwnd)


def is_foreground(hwnd) -> bool:
    if IS_MAC:
        return macos.is_foreground(hwnd)
    if not IS_WIN:
        return True
    front = user32.GetForegroundWindow()
    return bool(hwnd and front) and (front == hwnd or user32.GetAncestor(front, 3) == user32.GetAncestor(hwnd, 3))


def paste_text(text: str, old_clipboard: str, hwnd) -> bool:
    """Pastes into the window the text came from. If that window isn't in front, pastes
    nowhere, leaves the text on the clipboard and returns False."""
    time.sleep(0.2)
    for _ in range(5):
        if is_foreground(hwnd):
            break
        focus_window(hwnd)
        time.sleep(0.1)
    pyperclip.copy(text)
    if not is_foreground(hwnd):
        return False
    macos.send_paste() if IS_MAC else keyboard.send("ctrl+v")
    time.sleep(0.4)
    pyperclip.copy(old_clipboard)
    return True


# -------------------------------------------------------------- windows ---
px = ui.px


def place(win, x, y):
    """Below the pointer, or above it when there's no room, always fully on that screen."""
    ui.settle(win)
    w, h = win.winfo_reqwidth(), win.winfo_reqheight()
    left, top, right, bottom = ui.work_area(x, y, win)
    edge, gap = px(10), px(22)
    if y + gap + h > bottom - px(44):
        y = y - h - gap - px(34)  # room for the title bar
    else:
        y += gap
    win.geometry(f"+{min(max(left + edge, x - w // 2), right - w - edge)}+{max(top + edge, min(y, bottom - h - px(44)))}")


class ResultWindow(tk.Toplevel):
    WIDTH = 560

    def __init__(self, app, original, hwnd, old_clip, mode):
        super().__init__(app.root)
        self.withdraw()
        self.app, self.original, self.hwnd, self.old_clip = app, original, hwnd, old_clip
        self.mode, self.result, self.plain = mode, None, False
        self.title(APP_NAME)
        self.attributes("-topmost", True)
        self.configure(bg="white", padx=px(20), pady=px(16))
        self.resizable(False, False)
        self.iconphoto(False, app.tk_icon)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda e: self.close())
        self.bind("<Return>", lambda e: self.b_main.enabled and self.b_main.command())

        top = tk.Frame(self, bg="white", width=px(self.WIDTH), height=px(30))
        top.pack(fill="x")
        top.pack_propagate(False)
        self.status = ui.label(top, "", "head")
        self.status.pack(side="left")
        self.b_diff = ui.Button(top, "", self.toggle_diff, "link")

        card = ui.Card(self, ui.MIST, pad=14)
        card.pack(fill="x", pady=(px(8), 0))
        self.text = tk.Text(card.body, wrap="word", width=10, height=3, font=ui.fonts["body"], relief="flat", bd=0,
                            bg=ui.MIST, fg=ui.INK, highlightthickness=0, spacing1=px(1), spacing2=px(3), spacing3=px(1),
                            selectbackground="#bfe8cd", selectforeground=ui.INK, cursor="arrow")
        self.scroll = tk.Scrollbar(card.body, command=self.text.yview)
        self.text.config(yscrollcommand=self.scroll.set)
        self.text.pack(side="left", fill="x", expand=True)
        self.text.tag_configure("ins", background="#c9f2d6", foreground=ui.PINE)
        self.text.tag_configure("del", foreground=ui.RED, font=ui.fonts["del"])
        self.text.tag_configure("wait", foreground="#75837b")

        self.notes = ui.label(self, "", "ui", ui.MUTED, wraplength=px(self.WIDTH))
        self.usage = ui.label(self, "", "small", ui.MUTED)

        self.btns = tk.Frame(self, bg="white")
        self.btns.pack(fill="x", side="bottom", pady=(px(16), 0))
        self.b_main = ui.Button(self.btns, "Replace", self.replace, "primary")
        self.b_copy = ui.Button(self.btns, "Copy", self.copy)
        self.b_style = ui.Button(self.btns, "", self.open_styles)
        self.b_reply = ui.Button(self.btns, "Suggest a reply", lambda: self.set_mode("reply"), "link")
        self.b_main.pack(side="left", padx=(0, px(8)))
        self.b_copy.pack(side="left", padx=(0, px(8)))
        self.b_style.pack(side="left")
        self.b_reply.pack(side="right")

        self.attributes("-alpha", 0.0)  # Tk can only count wrapped lines once the window is mapped
        self.deiconify()
        self.update_idletasks()
        self.set_loading()
        place(self, *self.winfo_pointerxy())
        ui.appear(self)
        self.lift()
        self.focus_force()

    def open_styles(self):
        menu = tk.Menu(self, tearoff=False, font=ui.fonts["ui"], bg="white", fg=ui.INK, activebackground=ui.MINT,
                       activeforeground=ui.PINE, bd=0, relief="flat")
        picked = tk.StringVar(self, self.mode)
        for mode, name, _, _ in STYLES:
            menu.add_radiobutton(label=name, value=mode, variable=picked, command=lambda m=mode: self.set_mode(m))
        menu.picked = picked  # Tk keeps only the variable's name
        menu.tk_popup(self.b_style.winfo_rootx(), self.b_style.winfo_rooty() + self.b_style.winfo_height() + px(4))

    def set_loading(self):
        self.result = None
        name, _, verb = STYLE[self.mode]
        self.status.config(text=verb + "…", fg=ui.MUTED)
        self.b_main.set("Replace", enabled=False, command=self.replace)
        self.b_copy.set(enabled=False)
        self.b_style.set(f"Style: {name}  ▾" if self.mode != "reply" else "Back to corrections  ▾", enabled=False)
        self.b_reply.set(enabled=False)
        self.b_diff.pack_forget()
        self.notes.pack_forget()
        self.usage.pack_forget()
        self._fill([("wait", self.original)])

    def set_result(self, result):
        self.result = result
        changed = result["corrected"] != self.original
        reply = self.mode == "reply"
        n = len(result["changes"])
        if reply:
            self.status.config(text="Suggested reply", fg=ui.INK)
        elif not changed:
            self.status.config(text="Looks good. Nothing to fix.", fg=ui.PRESS)
        else:
            self.status.config(text=f"{n} change{'s' if n != 1 else ''}" if n else "Improved", fg=ui.INK)
        notes = ["Read it before you send it."] if reply else [] if not changed else [f"•  {c}" for c in result["changes"][:6]]
        if n > 6 and notes and not reply:
            notes.append(f"•  and {n - 6} more")
        if notes:
            self.notes.config(text="\n".join(notes), fg=ui.MUTED)
            self.notes.pack(anchor="w", pady=(px(12), 0))
        usage = result.get("usage")
        if usage:
            self.usage.config(text=f"{max(usage['limit'] - usage['used'], 0):,} corrections left this month")
            self.usage.pack(anchor="w", pady=(px(8), 0))
        self.b_copy.set(enabled=True)
        self.b_style.set(enabled=True)
        self.b_reply.set(enabled=not reply)
        if reply:  # a reply must not overwrite the message it answers
            self.b_main.set("Copy reply", enabled=True, command=self.copy)
            self.b_copy.pack_forget()
        else:
            self.b_main.set("Replace", enabled=changed, command=self.replace)
            self.b_copy.pack(side="left", padx=(0, px(8)), before=self.b_style)
            if changed:
                self.b_diff.pack(side="right")
        self.render()

    def set_error(self, msg, action=None):
        self.status.config(text="Couldn't check this text", fg=ui.RED)
        self.notes.config(text=msg, fg=ui.INK)
        self.notes.pack(anchor="w", pady=(px(12), 0))
        label, command = action or ("Try again", lambda: self.set_mode(self.mode))
        self.b_main.set(label, enabled=True, command=command)
        self.b_copy.pack_forget()
        self.b_style.set(enabled=True)
        self.fit()

    def toggle_diff(self):
        self.plain = not self.plain
        self.render()

    def render(self):
        diff = self.mode != "reply" and not self.plain
        self.b_diff.set("Hide changes" if diff else "Show changes")
        self._fill(word_diff(self.original, self.result["corrected"]) if diff else [("same", self.result["corrected"])])

    def _fill(self, parts):
        self.text.config(state="normal")
        self.text.delete("1.0", "end")
        before = None
        for kind, chunk in parts:
            if before == "del" and kind == "ins":
                self.text.insert("end", " ")  # keeps the old word and the new one apart
            self.text.insert("end", chunk, () if kind == "same" else (kind,))
            before = kind
        self.text.config(state="disabled")
        self.fit()

    def fit(self):
        """Grows or shrinks to the text, and stays on the screen."""
        self.scroll.pack_forget()
        ui.settle(self)
        lines = self.text.count("1.0", "end", "displaylines")
        lines = (lines[0] if isinstance(lines, tuple) else lines) or 1
        self.text.config(height=min(13, max(2, lines)))
        if lines > 13:
            self.scroll.pack(side="right", fill="y", before=self.text)
        ui.settle(self)
        if self.winfo_viewable():
            x, y, h = self.winfo_x(), self.winfo_y(), self.winfo_reqheight()
            _, top, _, bottom = ui.work_area(x + self.winfo_width() // 2, y + px(20), self)
            if y + h + px(44) > bottom:
                self.geometry(f"+{x}+{max(top, bottom - h - px(44))}")

    def replace(self):
        if not self.result:
            return
        text, hwnd, old = windows_lines(self.result["corrected"]), self.hwnd, self.old_clip
        focus_window(hwnd)  # hand focus back while we are still the foreground app
        self.close()
        q = self.app.q

        def work():
            if not paste_text(text, old, hwnd):
                q.put(("toast", "Your corrected text is copied. Click where it belongs and press Ctrl+V."))

        threading.Thread(target=work, daemon=True).start()

    def copy(self):
        if self.result:
            pyperclip.copy(windows_lines(self.result["corrected"]))
            self.status.config(text="Copied", fg=ui.PRESS)

    def set_mode(self, mode):
        self.mode = mode
        self.set_loading()
        self.app.run_check(self, self.original, self.mode)

    def close(self):
        if self.app.popup is self:
            self.app.popup = None
        self.destroy()


TAKEN = {"ctrl+" + k for k in "acvxyzspfnwto"} | {"alt+f4", "alt+space", "ctrl+shift+esc"}


def read_shortcut(state: int, keycode: int):
    """(shortcut, problem) for a key press, or (None, None) while only Ctrl, Alt or Shift is down."""
    if keycode in (16, 17, 18, 20, 91, 92):
        return None, None
    mods = [name for bit, name in ((0x4, "ctrl"), (0x20000, "alt"), (0x1, "shift")) if state & bit]
    function = 0x70 <= keycode <= 0x7B
    if function:
        key = f"f{keycode - 0x6F}"
    elif 0x30 <= keycode <= 0x39 or 0x41 <= keycode <= 0x5A:
        key = chr(keycode).lower()
    elif keycode == 0x20:
        key = "space"
    else:
        return None, "Use a letter, a number, Space or F1 to F12."
    if not function and not {"ctrl", "alt"} & set(mods):
        return None, "Hold Ctrl or Alt as well, so normal typing doesn't start EasyCheck."
    hotkey = "+".join([*mods, key])
    if hotkey in TAKEN:
        return None, f"Other apps already use {show_keys(hotkey)}. Try adding Shift."
    return hotkey, None


class SettingsWindow(tk.Toplevel):
    """Everything here takes effect at once, so there is no Save button."""
    WIDTH = 460

    def __init__(self, app):
        super().__init__(app.root)
        self.withdraw()
        self.app, self.recording, self.signing_in = app, False, False
        self.title(f"{APP_NAME} settings")
        self.configure(bg=ui.MIST, padx=px(20), pady=px(18))
        self.iconphoto(False, app.tk_icon)
        self.resizable(False, False)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda e: self.stop_recording() if self.recording else self.close())
        self.bind("<KeyPress>", self.on_key)
        self.bind("<FocusOut>", lambda e: e.widget is self and self.recording and self.stop_recording())
        # Coming back from the website: the plan may have changed there.
        self.bind("<FocusIn>", lambda e: e.widget is self and app.account.signed_in and app.load_me())
        tk.Frame(self, bg=ui.MIST, width=px(self.WIDTH), height=0).pack()

        self.account = self.card()
        self.render_account()

        style = self.card()
        ui.label(style, "Preferred writing style", "head").pack(anchor="w")
        self.about = ui.label(style, "", "ui", ui.MUTED)
        self.about.pack(anchor="w", pady=(px(2), px(10)))
        self.chips, row, used, limit = {}, None, 0, px(self.WIDTH - 36)
        for mode, name, _, _ in STYLES:
            if row is None or used + self.chips[last].w + ui.fonts["ui"].measure(name) + px(24 + 8) > limit:
                row, used = tk.Frame(style, bg="white"), 0
                row.pack(anchor="w", pady=(0, px(8)))
            else:
                used += self.chips[last].w + px(8)
            chip = self.chips[mode] = ui.Button(row, name, lambda m=mode: self.pick_style(m), "chip")
            chip.pack(side="left", padx=(0, px(8)))
            last = mode
        self.show_style()

        general = self.card()
        line = tk.Frame(general, bg="white")
        line.pack(fill="x")
        ui.label(line, "Shortcut", "ui_strong").pack(side="left")
        self.b_record = ui.Button(line, "", self.toggle_recording)
        self.b_record.pack(side="right")
        self.hint = ui.label(general, "", "small", ui.MUTED, wraplength=px(self.WIDTH - 36))
        self.hint.pack(anchor="w", pady=(px(4), px(12)))
        self.show_shortcut()
        line = tk.Frame(general, bg="white")
        line.pack(fill="x")
        ui.label(line, "Start when you sign in to your computer" if IS_MAC else "Start when Windows starts", "ui_strong").pack(side="left")
        ui.Toggle(line, startup_enabled(), self.set_startup).pack(side="right")

        foot = tk.Frame(self, bg=ui.MIST)
        foot.pack(fill="x")
        ui.label(foot, f"EasyCheck {VERSION}", "small", ui.MUTED).pack(side="left")
        if app.service["api_url"]:
            ui.Button(foot, "Check for updates", lambda: app.check_updates(manual=True), "link").pack(side="right")

        ui.settle(self)
        left, top, right, bottom = ui.work_area(*self.winfo_pointerxy(), self)
        w, h = self.winfo_reqwidth(), self.winfo_reqheight()
        self.geometry(f"+{(left + right - w) // 2}+{max(top, (top + bottom - h - px(32)) // 2)}")
        ui.appear(self)
        self.lift()
        self.focus_force()

    def card(self):
        c = ui.Card(self, "white", pad=18)
        c.pack(fill="x", pady=(0, px(12)))
        return c.body

    # --- account ------------------------------------------------------
    def render_account(self, error="", reload=True):
        box, acc, app = self.account, self.app.account, self.app
        self.signing_in = False
        if acc.signed_in:
            for w in box.winfo_children():
                w.destroy()
            self.render_signed_in(error)
            ui.settle(self)
            if reload:
                app.load_me()
            return
        if hasattr(self, "email") and self.email.winfo_exists():  # keep what was typed
            self.b_signin.set("Sign in", enabled=True)
            self.error.config(text=error)
            if error:
                self.password.entry.focus_set()
            return
        for w in box.winfo_children():
            w.destroy()
        ui.label(box, "Sign in to EasyCheck", "title").pack(anchor="w")
        if not acc.configured:
            ui.label(box, "Accounts aren't available in this copy of EasyCheck.", fg=ui.MUTED).pack(anchor="w", pady=(px(4), 0))
            return
        ui.label(box, "Use the same account as on the website.", fg=ui.MUTED).pack(anchor="w", pady=(px(2), px(12)))
        self.email, self.password = ui.Field(box), ui.Field(box, secret=True)
        for name, field in (("Email", self.email), ("Password", self.password)):
            ui.label(box, name, "ui_strong").pack(anchor="w", pady=(0, px(4)))
            field.pack(fill="x", pady=(0, px(10)))
            field.entry.bind("<Return>", self.sign_in)
        self.after_idle(lambda: self.winfo_exists() and ui.settle(self))
        self.error = ui.label(box, error, "ui", ui.RED, wraplength=px(self.WIDTH - 36))
        self.error.pack(anchor="w")
        row = tk.Frame(box, bg="white")
        row.pack(fill="x", pady=(px(6), 0))
        self.b_signin = ui.Button(row, "Sign in", self.sign_in, "primary")
        self.b_signin.pack(side="left")
        site = app.service["site_url"]
        if site:
            ui.Button(row, "Forgot password?", lambda: webbrowser.open(site + "/forgot-password"), "link").pack(side="right")
            ui.Button(row, "Create account", lambda: webbrowser.open(site + "/signup"), "link").pack(side="right", padx=px(8))
        self.after(50, lambda: self.email.winfo_exists() and self.email.entry.focus_set())

    def render_signed_in(self, error):
        box, me, site = self.account, self.app.me, self.app.service["site_url"]
        email = self.app.account.email
        row = tk.Frame(box, bg="white")
        row.pack(fill="x")
        size = px(44)
        badge = tk.Canvas(row, width=size, height=size, bg="white", highlightthickness=0, bd=0)
        badge.image = ui.rounded(size, size, size // 2, ui.MINT, "white")
        badge.create_image(0, 0, image=badge.image, anchor="nw")
        badge.create_text(size // 2, size // 2, text=email[:1].upper(), font=ui.fonts["title"], fill=ui.PINE)
        badge.pack(side="left", padx=(0, px(12)))
        who = tk.Frame(row, bg="white")
        who.pack(side="left", fill="x", expand=True)
        shown = email if len(email) <= 38 else email[:36] + "…"
        ui.label(who, shown, "head").pack(anchor="w")
        plan = f"{me['plan'].capitalize()} plan" if me else "Plan unavailable" if error else "Loading your plan…"
        if me and me.get("teamRole") == "member":
            plan += ", paid for by your team"
        ui.label(who, plan, fg=ui.MUTED).pack(anchor="w")
        if me:
            used, limit = me["used"], me["limit"]
            ui.label(box, f"{max(limit - used, 0):,} of {limit:,} corrections left", "ui_strong").pack(anchor="w", pady=(px(16), px(6)))
            ui.Meter(box, used / max(limit, 1)).pack(fill="x")
            reset = time.strptime(me["resetsOn"][:10], "%Y-%m-%d")
            ui.label(box, f"Resets on {time.strftime('%B', reset)} {reset.tm_mday}.", "small", ui.MUTED).pack(anchor="w", pady=(px(6), 0))
        elif error:
            ui.label(box, error, fg=ui.MUTED, wraplength=px(self.WIDTH - 36)).pack(anchor="w", pady=(px(12), 0))
        row = tk.Frame(box, bg="white")
        row.pack(fill="x", pady=(px(14), 0))
        if me and me["plan"] == "free" and site:
            ui.Button(row, "Upgrade", lambda: webbrowser.open(site + "/account/billing"), "primary").pack(side="left", padx=(0, px(8)))
        if error and not me:
            ui.Button(row, "Try again", self.render_account).pack(side="left", padx=(0, px(8)))
        if site:
            ui.Button(row, "Manage account", lambda: webbrowser.open(site + "/account")).pack(side="left")
        ui.Button(row, "Sign out", self.sign_out, "link").pack(side="right")
        if me:
            tk.Frame(box, bg=ui.LINE, height=1).pack(fill="x", pady=px(14))
            row = tk.Frame(box, bg="white")
            row.pack(fill="x")
            paid = me["plan"] != "free"
            ui.Button(row, "Start quiz" if paid else "See plans",
                      self.app.open_quiz if paid or not site else lambda: webbrowser.open(site + "/account/billing")).pack(side="right")
            ui.label(row, "Grammar quiz", "ui_strong").pack(anchor="w")
            ui.label(row, "Five quick questions." if paid else "Included in Pro and Team.", "small", ui.MUTED).pack(anchor="w")

    def sign_in(self, _event=None):
        email, password = self.email.entry.get(), self.password.entry.get()
        if self.signing_in:
            return "break"
        if not email.strip() or not password:
            self.error.config(text="Enter your email and password.")
            return "break"
        self.signing_in = True
        self.error.config(text="")
        self.b_signin.set("Signing in…", enabled=False)

        def work():
            error = ""
            try:
                self.app.account.sign_in(email, password)
            except ServiceError as e:
                error = str(e)
            except Exception:
                error = "Sign-in isn't available right now. Try again in a moment."
            self.app.q.put(("account", self, error))

        threading.Thread(target=work, daemon=True).start()
        return "break"

    def sign_out(self):
        threading.Thread(target=lambda: (self.app.account.sign_out(), self.app.q.put(("account", self, ""))),
                         daemon=True).start()

    # --- writing style ------------------------------------------------
    def pick_style(self, mode):
        self.app.cfg["default_mode"] = mode
        save_config(self.app.cfg)
        self.show_style()

    def show_style(self):
        mode = self.app.cfg["default_mode"]
        self.about.config(text=STYLE[mode][1])
        for m, chip in self.chips.items():
            chip.set(selected=m == mode)

    # --- shortcut -----------------------------------------------------
    def show_shortcut(self, problem=""):
        self.b_record.set("Press new keys…" if self.recording else show_keys(self.app.cfg["hotkey"]))
        if self.recording:
            hint = "Press the keys together, or Esc to keep the current ones."
        else:
            hint = "Highlight text in any app, then press these keys. Click to change them."
        self.hint.config(text=problem or hint, fg=ui.RED if problem else ui.MUTED)

    def toggle_recording(self):
        if self.recording:
            self.stop_recording()
            return
        self.recording = True
        self.app.pause_hotkey()
        self.focus_set()
        self.show_shortcut()

    def stop_recording(self):
        self.recording = False
        self.app.register_hotkey()
        self.show_shortcut()

    def on_key(self, e):
        if not self.recording or e.keysym == "Escape":
            return
        hotkey, problem = macos.read_shortcut(e.state, e.keysym) if IS_MAC else read_shortcut(e.state, e.keycode)
        if hotkey:
            self.app.cfg["hotkey"] = hotkey
            save_config(self.app.cfg)
            self.stop_recording()
        elif problem:
            self.show_shortcut(problem)

    def set_startup(self, on):
        try:
            set_startup(on)
        except OSError:
            self.app.q.put(("toast", "Your computer didn't let EasyCheck change that setting."))

    def close(self):
        if self.recording:
            self.stop_recording()
        self.app.settings = None
        self.destroy()


class QuizWindow(tk.Toplevel):
    """Five questions at a time. A wrong answer shows the right one and why."""
    WIDTH, ROUND = 440, 5

    def __init__(self, app):
        super().__init__(app.root)
        self.withdraw()
        self.app, self.questions, self.answered = app, [], True
        self.title("Grammar quiz")
        self.configure(bg="white", padx=px(24), pady=px(20))
        self.iconphoto(False, app.tk_icon)
        self.resizable(False, False)
        self.bind("<Escape>", lambda e: self.destroy())
        self.bind("<Return>", lambda e: self.next and self.next())
        for n in "123":
            self.bind(n, lambda e, i=int(n) - 1: self.pick(i))
        tk.Frame(self, bg="white", width=px(self.WIDTH), height=0).pack()
        self.box = tk.Frame(self, bg="white")
        self.box.pack(fill="x")
        self.start()
        self.update_idletasks()
        left, top, right, bottom = ui.work_area(*self.winfo_pointerxy(), self)
        self.geometry(f"+{(left + right - self.winfo_reqwidth()) // 2}+{top + (bottom - top) // 5}")
        ui.appear(self)
        self.lift()
        self.focus_force()

    def clear(self):
        self.next = None
        for w in self.box.winfo_children():
            w.destroy()

    def start(self):
        """Deals the next five. Asks the server only when the last batch has run out."""
        self.number = self.score = 0
        if len(self.questions) >= self.ROUND:
            self.show_question()
            return
        self.clear()
        ui.label(self.box, "Getting your questions…", "head", ui.MUTED).pack(anchor="w", pady=px(30))

        def work():
            try:
                self.app.q.put(("quiz", self, self.app.account.quiz(), None))
            except ServiceError as e:
                self.app.q.put(("quiz", self, [], e))
            except Exception:
                self.app.q.put(("quiz", self, [], ServiceError("We can't load the quiz right now. Try again in a moment.")))

        threading.Thread(target=work, daemon=True).start()

    def loaded(self, questions, error):
        if questions:
            self.questions = questions
            self.show_question()
            return
        self.clear()
        site, title, label, action = self.app.service["site_url"], "The quiz couldn't load", "Try again", self.start
        if error.code == "pro_only":
            title, label = "Grammar quiz is a Pro feature", "See plans"
            action = (lambda: webbrowser.open(site + "/account/billing")) if site else self.destroy
        elif error.code == "signed_out":
            title, label, action = "Sign in to play", "Sign in", lambda: (self.destroy(), self.app.open_settings())
        ui.label(self.box, title, "title").pack(anchor="w")
        ui.label(self.box, str(error), fg=ui.MUTED, wraplength=px(self.WIDTH)).pack(anchor="w", pady=(px(4), px(18)))
        self.next = action
        ui.Button(self.box, label, action, "primary").pack(anchor="w")
        ui.settle(self)

    def show_question(self):
        self.clear()
        self.number += 1
        self.question, self.answered = self.questions.pop(), False
        ui.label(self.box, f"Question {self.number} of {self.ROUND}", "small", ui.MUTED).pack(anchor="w", pady=(0, px(6)))
        ui.Meter(self.box, self.number / self.ROUND).pack(fill="x")
        self.sentence = ui.label(self.box, self.question["sentence"].replace("___", "______"), "title", wraplength=px(self.WIDTH))
        self.sentence.pack(anchor="w", pady=(px(20), px(16)))
        self.options = []
        for i, option in enumerate(self.question["options"]):
            b = ui.Button(self.box, f"{i + 1}    {option}", lambda i=i: self.pick(i), "option", width=px(self.WIDTH))
            b.pack(pady=(0, px(8)))
            self.options.append(b)
        self.foot = tk.Frame(self.box, bg="white")
        self.foot.pack(fill="x")
        ui.label(self.foot, "Pick the right word, or press its number.", "small", ui.MUTED).pack(anchor="w", pady=(px(4), 0))
        ui.settle(self)

    def pick(self, i):
        if self.answered or i >= len(self.options):
            return
        self.answered = True
        q = self.question
        choice, answer = q["options"][i], q["answer"]
        right = choice == answer
        self.score += right
        for option, b in zip(q["options"], self.options):
            if option == answer:
                b.set(f"✓   {option}", kind="right", enabled=False)
            elif option == choice:
                b.set(f"✕   {option}", kind="wrong", enabled=False)
            else:
                b.set(enabled=False)
        self.sentence.config(text=q["sentence"].replace("___", answer))
        for w in self.foot.winfo_children():
            w.destroy()
        card = ui.Card(self.foot, ui.MIST, pad=14)
        card.pack(fill="x", pady=(px(4), px(14)))
        ui.label(card.body, "Correct!" if right else f"The right answer is “{answer}”", "head",
                 ui.PRESS if right else ui.INK).pack(anchor="w")
        ui.label(card.body, q["why"], "body", ui.MUTED, wraplength=px(self.WIDTH - 32)).pack(anchor="w", pady=(px(4), 0))
        last = self.number == self.ROUND
        self.next = self.show_score if last else self.show_question
        ui.Button(self.foot, "See your score" if last else "Next question", self.next, "primary").pack(anchor="e")
        self.focus_set()
        ui.settle(self)

    def show_score(self):
        self.clear()
        praise = {5: "Perfect. Great work!", 4: "Very good. Almost perfect."}.get(self.score, "Good practice. Try another round.")
        ui.label(self.box, f"{self.score} out of {self.ROUND}", "title").pack(anchor="w")
        ui.label(self.box, praise, fg=ui.MUTED).pack(anchor="w", pady=(px(4), px(14)))
        ui.Meter(self.box, self.score / self.ROUND).pack(fill="x")
        row = tk.Frame(self.box, bg="white")
        row.pack(fill="x", pady=(px(20), 0))
        self.next = self.start
        ui.Button(row, "Play again", self.start, "primary").pack(side="left", padx=(0, px(8)))
        ui.Button(row, "Done", self.destroy).pack(side="left")
        ui.settle(self)


class UpdateWindow(tk.Toplevel):
    """Offers a new version: what changed, then Install, Later or Skip."""

    def __init__(self, app, update):
        super().__init__(app.root)
        self.app, self.update_info = app, update
        self.title(f"{APP_NAME} update")
        self.configure(bg="white", padx=px(24), pady=px(20))
        self.iconphoto(False, app.tk_icon)
        self.resizable(False, False)
        tk.Frame(self, bg="white", width=px(440), height=0).pack()
        head = "This version is no longer supported" if update["required"] else "A new version is ready"
        ui.label(self, head, "title").pack(anchor="w")
        ui.label(self, f"You have {VERSION}. Version {update['version']} is {update['size'] / 1048576:.1f} MB.",
                 fg=ui.MUTED).pack(anchor="w", pady=(px(2), px(14)))
        card = ui.Card(self, ui.MIST)
        card.pack(fill="x")
        notes = tk.Text(card.body, width=52, height=8, wrap="word", font=ui.fonts["ui"], relief="flat", bd=0,
                        bg=ui.MIST, fg=ui.INK, highlightthickness=0)
        notes.insert("1.0", update["notes"])
        notes.config(state="disabled")
        notes.pack(fill="x")
        self.status = ui.label(self, "", "small", ui.MUTED, wraplength=px(420))
        self.status.pack(anchor="w", pady=(px(8), 0))
        row = tk.Frame(self, bg="white")
        row.pack(fill="x", pady=(px(8), 0))
        self.b_install = ui.Button(row, "Install update", self.install, "primary")
        self.b_install.pack(side="left")
        ui.Button(row, "Later", self.destroy).pack(side="left", padx=px(8))
        if not update["required"]:
            ui.Button(row, "Skip this version", self.skip, "link").pack(side="right")
        ui.settle(self)

    def skip(self):
        self.app.cfg["skip_update"] = self.update_info["version"]
        save_config(self.app.cfg)
        self.destroy()

    def install(self):
        self.b_install.set(enabled=False)
        q, last = self.app.q, [-1]

        def progress(done, total):
            pct = int(done * 100 / max(total, 1))
            if pct != last[0]:
                last[0] = pct
                q.put(("update_progress", self, f"Downloading… {pct}%", None, False))

        def work():
            try:
                path = updater.download(self.update_info, self.app.service["publisher"], progress)
                q.put(("update_progress", self, "Verified. Starting the installer…", path, False))
            except ServiceError as e:
                q.put(("update_progress", self, str(e), None, True))

        threading.Thread(target=work, daemon=True).start()

    def set_progress(self, text, path, failed):
        self.status.config(text=text, fg=ui.RED if failed else ui.MUTED)
        if failed:
            self.b_install.set(enabled=True)
        elif path:
            updater.launch(path)
            self.app.q.put(("quit",))


# ------------------------------------------------------------------- app ---
class App:
    def __init__(self):
        self.cfg = load_config()
        self.service = load_service_config()
        self.account = Account(self.service, os.path.join(CONFIG_DIR, "session.dat"))
        self.root = tk.Tk()
        self.root.withdraw()
        ui.setup(self.root)
        self.tk_icon = ImageTk.PhotoImage(ui.logo(64))
        self.q = queue.Queue()
        self.popup = None
        self.settings = None
        self.me = None  # plan and usage, once the backend has told us
        self.update_win = None
        self.quiz_win = None
        self.busy = False
        self._hotkey_handle = None
        self.mac_hotkey = macos.Hotkey() if IS_MAC else None

        if IS_MAC and not macos.accessibility_allowed(ask=True):
            self.root.after(800, lambda: self.toast(
                "Allow EasyCheck in System Settings > Privacy & Security > Accessibility, then open it again."))
        self.register_hotkey()
        self.tray = pystray.Icon(APP_NAME, ui.logo(64), APP_NAME, menu=pystray.Menu(
            pystray.MenuItem(lambda _: f"Highlight text, then press {show_keys(self.cfg['hotkey'])}",
                             None, enabled=False),
            pystray.MenuItem("Settings…", lambda: self.q.put(("settings",)), default=True),
            pystray.MenuItem("Grammar quiz…", lambda: self.q.put(("open_quiz",)), visible=self.account.configured),
            pystray.MenuItem("Check for updates…",
                             (lambda: webbrowser.open(self.service["site_url"] + "/download")) if IS_MAC
                             else (lambda: self.check_updates(manual=True)),
                             visible=bool(self.service["api_url"])),
            pystray.MenuItem("Quit", lambda: self.q.put(("quit",))),
        ))
        self.tray.run_detached()
        self.root.after(50, self.poll)
        self.root.after(15_000, self.check_updates)
        if not api_key(self.cfg) and not self.account.signed_in:
            self.root.after(300, lambda: self.open_settings())

    # --- hotkey -------------------------------------------------------
    def pause_hotkey(self):
        if IS_MAC:
            self.mac_hotkey.clear()
            return
        if self._hotkey_handle is not None:
            try:
                keyboard.remove_hotkey(self._hotkey_handle)
            except (KeyError, ValueError):
                pass
            self._hotkey_handle = None

    def register_hotkey(self):
        self.pause_hotkey()
        hk = self.cfg.get("hotkey") or DEFAULTS["hotkey"]
        if IS_MAC:
            try:
                self.mac_hotkey.set(hk, self.on_hotkey)
            except Exception:
                self.mac_hotkey.set(DEFAULTS["hotkey"], self.on_hotkey)
            return
        try:
            self._hotkey_handle = keyboard.add_hotkey(hk, self.on_hotkey, suppress=True)
        except Exception:
            self._hotkey_handle = keyboard.add_hotkey(hk, self.on_hotkey)

    def on_hotkey(self):  # runs on the keyboard thread
        if self.busy:
            return
        self.busy = True
        hwnd = foreground_window()
        threading.Thread(target=self._grab_and_check, args=(hwnd,), daemon=True).start()

    def _grab_and_check(self, hwnd):
        try:
            text, old = grab_selection()
        finally:
            self.busy = False
        if not text or not text.strip():
            self.q.put(("toast", "Highlight some text first, then press the hotkey."))
            return
        self.q.put(("open", plain_lines(text), hwnd, old))

    # --- checks -------------------------------------------------------
    def run_check(self, win, text, mode):
        key, pricing = api_key(self.cfg), self.service["site_url"] + "/pricing"
        sign_in = ("Sign in", self.open_settings)

        def work():
            if self.account.signed_in:
                try:
                    self.q.put(("result", win, self.account.check(text, mode)))
                    return
                except ServiceError as e:
                    if e.code != "offline" or not key:
                        action = None
                        if e.code == "signed_out":
                            action = sign_in
                        elif e.code in ("limit_reached", "too_long") and self.service["site_url"]:
                            action = ("See plans", lambda: webbrowser.open(pricing))
                        self.q.put(("error", win, str(e), action))
                        return
                    # EasyCheck can't be reached, but a key saved by an older version still works.
                except Exception:
                    self.q.put(("error", win, "EasyCheck isn't available right now. Try again in a moment."))
                    return
            if not key:
                self.q.put(("error", win, "Sign in to your EasyCheck account to check your writing.", sign_in))
                return
            try:
                self.q.put(("result", win, check_text(key, text, mode)))
            except Exception as e:  # show a friendly message for common problems
                name = type(e).__name__
                if name in ("APIConnectionError", "APITimeoutError"):
                    self.q.put(("error", win, "Couldn't reach EasyCheck. Check your internet connection."))
                elif name == "RateLimitError":
                    self.q.put(("error", win, "Too many requests right now. Wait a moment and try again."))
                else:
                    self.q.put(("error", win, "EasyCheck couldn't check this text. Sign in to your account and try again.", sign_in))

        threading.Thread(target=work, daemon=True).start()

    def load_me(self):
        """Fetches plan and usage for the Settings window."""
        def work():
            try:
                self.q.put(("me", self.account.me()["entitlement"], ""))
            except ServiceError as e:
                self.q.put(("me", None, str(e)))
            except Exception:
                self.q.put(("me", None, "We can't load your plan right now."))

        threading.Thread(target=work, daemon=True).start()

    # --- updates ------------------------------------------------------
    def check_updates(self, manual=False):
        """Looks for a newer stable release now and once a day. Never installs by itself.
        The Mac version is updated from the website for now."""
        if not self.service["api_url"] or IS_MAC:
            return
        if not manual:
            self.root.after(24 * 3600 * 1000, self.check_updates)

        def work():
            try:
                update = updater.find_update(self.service["api_url"])
            except ServiceError as e:
                if manual:
                    self.q.put(("toast", str(e)))
                return
            if update and (manual or update["required"] or update["version"] != self.cfg.get("skip_update")):
                self.q.put(("update", update))
            elif manual:
                self.q.put(("toast", f"You have the latest version ({VERSION})."))

        threading.Thread(target=work, daemon=True).start()

    # --- UI thread ----------------------------------------------------
    def poll(self):
        try:
            while True:
                item = self.q.get_nowait()
                kind = item[0]
                if kind == "open":
                    _, text, hwnd, old = item
                    if self.popup:
                        self.popup.close()
                    mode = self.cfg["default_mode"]
                    self.popup = ResultWindow(self, text, hwnd, old, mode)
                    self.run_check(self.popup, text, mode)
                elif kind in ("result", "error"):
                    _, win, *payload = item
                    if kind == "result":
                        self.show_usage(payload[0].get("usage"))
                    if win.winfo_exists():
                        win.set_result(*payload) if kind == "result" else win.set_error(*payload)
                elif kind == "account":
                    self.me = None
                    if item[1].winfo_exists():
                        item[1].render_account(item[2])
                elif kind == "me":
                    self.show_me(item[1], item[2])
                elif kind == "update":
                    if not (self.update_win and self.update_win.winfo_exists()):
                        self.update_win = UpdateWindow(self, item[1])
                elif kind == "update_progress":
                    if item[1].winfo_exists():
                        item[1].set_progress(*item[2:])
                elif kind == "toast":
                    self.toast(item[1])
                elif kind == "open_quiz":
                    self.open_quiz()
                elif kind == "quiz":
                    if item[1].winfo_exists():
                        item[1].loaded(*item[2:])
                elif kind == "settings":
                    self.open_settings()
                elif kind == "quit":
                    self.quit()
                    return
        except queue.Empty:
            pass
        except tk.TclError:
            pass
        self.root.after(50, self.poll)

    def show_me(self, me, error=""):
        """Keeps an open Settings window in step with the account."""
        if not self.account.signed_in:
            return
        changed = bool(me) and me != self.me
        self.me = me or self.me
        if (changed or (error and not self.me)) and self.settings and self.settings.winfo_exists():
            self.settings.render_account(error, reload=False)

    def show_usage(self, usage):
        if usage and self.me:
            self.show_me({**self.me, **usage})

    def open_settings(self):
        if self.settings and self.settings.winfo_exists():
            self.settings.deiconify()
            self.settings.lift()
            self.settings.focus_force()
            return
        self.settings = SettingsWindow(self)

    def open_quiz(self):
        if not self.account.signed_in:
            self.open_settings()
        elif self.quiz_win and self.quiz_win.winfo_exists():
            self.quiz_win.deiconify()
            self.quiz_win.lift()
            self.quiz_win.focus_force()
        else:
            self.quiz_win = QuizWindow(self)

    def toast(self, msg):
        t = tk.Toplevel(self.root, bg=ui.PINE)
        t.withdraw()
        t.overrideredirect(True)
        t.attributes("-topmost", True)
        ui.label(t, msg, "ui", "white", wraplength=px(420)).pack(padx=px(16), pady=px(11))
        place(t, *t.winfo_pointerxy())
        ui.appear(t)
        t.after(max(2400, len(msg) * 55), t.destroy)

    def quit(self):
        try:
            self.mac_hotkey.clear() if IS_MAC else keyboard.unhook_all()
        except Exception:
            pass
        try:
            self.tray.stop()
        except Exception:
            pass
        self.root.quit()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    App().run()
