"""EasyCheck's look: colors, type and the few controls Tk doesn't draw well itself.

Every control answers on press, acts on release, and can be canceled by dragging away.
"""
import ctypes
import sys
import tkinter as tk
import tkinter.font as tkfont
from functools import lru_cache

from PIL import Image, ImageChops, ImageColor, ImageDraw, ImageFilter, ImageTk

GREEN, PRESS, PINE, MINT = "#16a34a", "#15803d", "#0b3d26", "#dcfce7"
INK, MUTED, LINE, MIST = "#0c1f16", "#3d4f46", "#d9e2dc", "#f2f7f3"
RED = "#b91c1c"
LOGO = ((0, "#3ddb80"), (0.5, "#16a34a"), (1, "#0a6a35"))  # the gradient, top to bottom
CHECK = ((19.2, 33.4), (28.2, 42.4), (45.4, 22.8))

_scale, fonts = 1.0, {}


def setup(root) -> None:
    """Call once, after Tk starts and before any window is made."""
    global _scale
    _scale = root.winfo_fpixels("1i") / 96
    names = set(tkfont.families(root))
    if sys.platform == "darwin":  # the Mac's own system font, at Mac sizes; Tk there counts 72 points to the inch
        _scale = 1.0
        for name, size, extra in (("title", 20, {"weight": "bold"}), ("head", 14, {"weight": "bold"}), ("body", 14, {}),
                                  ("ui", 13, {}), ("ui_strong", 13, {"weight": "bold"}), ("small", 11, {}),
                                  ("del", 14, {"overstrike": 1})):
            fonts[name] = tkfont.Font(root, family="Helvetica Neue" if "Helvetica Neue" in names else "Helvetica",
                                      size=size, **extra)
        return
    text = "Segoe UI Variable Text" if "Segoe UI Variable Text" in names else "Segoe UI"
    display = "Segoe UI Variable Display" if "Segoe UI Variable Display" in names else "Segoe UI"
    strong = text + " Semibold" if "Variable" in text else "Segoe UI Semibold"
    if strong[:31] in names:  # Windows cuts font names at 31 characters
        strong = strong[:31]
    for name, family, size, extra in (
        ("title", display, 16, {"weight": "bold"}), ("head", strong, 11, {}), ("body", text, 11, {}),
        ("ui", text, 10, {}), ("ui_strong", strong, 10, {}), ("small", text, 9, {}), ("del", text, 11, {"overstrike": 1}),
    ):
        fonts[name] = tkfont.Font(root, family=family, size=size, **extra)


def px(n: float) -> int:
    return max(1, round(n * _scale))


def motion_allowed() -> bool:
    """Windows' own "Animation effects" setting."""
    if sys.platform != "win32":
        return True
    on = ctypes.c_int(1)
    ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0)
    return bool(on.value)


@lru_cache(maxsize=256)
def rounded(w, h, r, fill, bg, outline=None, line=1):
    """A smooth-edged rounded rectangle, which Tk can't draw."""
    k = 4
    img = Image.new("RGB", (w * k, h * k), bg)
    ImageDraw.Draw(img).rounded_rectangle((0, 0, w * k - 1, h * k - 1), r * k, fill=fill, outline=outline, width=line * k)
    return ImageTk.PhotoImage(img.resize((w, h), Image.LANCZOS))


def label(parent, text="", font="ui", fg=INK, **kw):
    return tk.Label(parent, text=text, font=fonts[font], fg=fg, bg=parent["bg"], justify="left", anchor="w", bd=0, padx=0, pady=0, **kw)


class Button(tk.Canvas):
    """kind: primary, quiet, chip (can be selected), link, or a full-width quiz option (option, right, wrong)."""
    COLORS = {  # normal, hover, pressed, text
        "primary": (PRESS, "#166f37", PINE, "white"),
        "quiet": ("#e7ede9", "#dce5df", "#cbd8d0", INK),
        "chip": ("white", "#f2f6f3", "#dce5df", INK),
        "link": (None, None, None, PRESS),
        "option": ("white", "#f2f7f3", "#dce5df", INK),
        "right": (MINT, MINT, MINT, PINE),
        "wrong": ("#fee2e2", "#fee2e2", "#fee2e2", RED),
    }

    def __init__(self, parent, text, command, kind="quiet", width=0):
        super().__init__(parent, bg=parent["bg"], highlightthickness=0, bd=0, cursor="hand2", takefocus=1)
        self.kind, self.command, self.width = kind, command, width
        self.enabled, self.selected, self.hover, self.down, self.ring = True, False, False, False, False
        self.bind("<Enter>", lambda e: self._set(hover=True))
        self.bind("<Leave>", lambda e: self._set(hover=False))
        self.bind("<ButtonPress-1>", lambda e: self._set(down=True, hover=True))
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<FocusIn>", lambda e: self._set(ring=True))
        self.bind("<FocusOut>", lambda e: self._set(ring=False))
        self.bind("<space>", self._key)
        self.bind("<Return>", self._key)
        self.set(text)

    def set(self, text=None, enabled=None, selected=None, command=None, kind=None):
        self.text = self.text if text is None else text
        self.enabled = self.enabled if enabled is None else enabled
        self.selected = self.selected if selected is None else selected
        self.command = command or self.command
        self.kind = kind or self.kind
        pad = {"link": 2, "chip": 12}.get(self.kind, 16)
        self.font = fonts["ui_strong" if self.kind == "primary" else "ui"]
        self.w = self.width or self.font.measure(self.text) + 2 * px(pad)
        self.h = px(44 if self.width else {"link": 24, "chip": 30}.get(self.kind, 34))
        self.configure(width=self.w, height=self.h, cursor="hand2" if self.enabled else "", takefocus=int(self.enabled))
        self._draw()

    def _set(self, **state):
        self.__dict__.update(state)
        self._draw()

    def _draw(self):
        self.delete("all")
        normal, hover, pressed, fg = self.COLORS[self.kind]
        over = self.enabled and self.hover
        fill, outline = pressed if over and self.down else hover if over else normal, None
        if self.kind == "chip":
            outline = LINE
            if self.selected:
                fill, outline, fg = MINT, PRESS, PINE
        if self.kind in ("option", "right", "wrong"):
            outline = {"option": LINE, "right": PRESS, "wrong": RED}[self.kind]
        elif not self.enabled:
            fill, fg = (fill and "#eef2ef"), "#75837b"
        if self.ring and self.enabled:
            outline = PINE if self.kind != "primary" else GREEN
        if fill or outline:
            r = self.h // 2 if self.kind == "chip" else px(9)
            self.image = rounded(self.w, self.h, r, fill or self["bg"], self["bg"], outline, px(2) if self.ring else px(1))
            self.create_image(0, 0, image=self.image, anchor="nw")
        if self.kind == "link" and over:
            fg = PINE
        if self.width:
            self.create_text(px(16), self.h // 2, text=self.text, font=self.font, fill=fg, anchor="w")
        else:
            self.create_text(self.w // 2, self.h // 2, text=self.text, font=self.font, fill=fg)

    def _release(self, e):
        was = self.down
        self._set(down=False)
        if was and self.enabled and 0 <= e.x < self.w and 0 <= e.y < self.h:
            self.command()

    def _key(self, _e):
        if self.enabled:
            self.command()
        return "break"  # Enter must not also press the window's main button


class Toggle(tk.Canvas):
    def __init__(self, parent, value, command):
        self.w, self.h = px(42), px(24)
        super().__init__(parent, bg=parent["bg"], width=self.w, height=self.h, highlightthickness=0, bd=0, cursor="hand2", takefocus=1)
        self.value, self.command, self.at, self.ring, self.job = value, command, float(value), False, None
        self.bind("<ButtonRelease-1>", self.flip)
        self.bind("<space>", self.flip)
        self.bind("<FocusIn>", lambda e: self._ring(True))
        self.bind("<FocusOut>", lambda e: self._ring(False))
        self._draw()

    def _ring(self, on):
        self.ring = on
        self._draw()

    def flip(self, _e=None):
        self.set(not self.value)
        self.command(self.value)

    def set(self, value):
        self.value = value
        if self.job is None:
            self._step()

    def _step(self):
        self.job = None
        left = float(self.value) - self.at  # always from where the knob is now, so a second click turns it around
        if abs(left) < 0.03 or not motion_allowed():
            self.at = float(self.value)
        else:
            self.at += left * 0.38
            self.job = self.after(14, self._step)
        self._draw()

    def _draw(self):
        self.delete("all")
        self.track = rounded(self.w, self.h, self.h // 2, PRESS if self.value else "#a9b8af", self["bg"], PINE if self.ring else None, px(2))
        size, gap = self.h - 2 * px(3), px(3)
        self.knob = rounded(size, size, size // 2, "white", PRESS if self.value else "#a9b8af")
        self.create_image(0, 0, image=self.track, anchor="nw")
        self.create_image(gap + (self.w - size - 2 * gap) * self.at, gap, image=self.knob, anchor="nw")


class Card(tk.Canvas):
    """A rounded panel that is as tall as what's in `body`."""

    def __init__(self, parent, fill="white", pad=16, outline=None):
        super().__init__(parent, bg=parent["bg"], highlightthickness=0, bd=0, height=10, width=10)
        self.fill, self.pad, self.outline = fill, px(pad), outline
        self.body = tk.Frame(self, bg=fill)
        self.item = self.create_window(self.pad, self.pad, window=self.body, anchor="nw")
        self.body.bind("<Configure>", lambda e: self.fit())
        self.bind("<Configure>", self._draw)

    def fit(self):
        h = self.body.winfo_reqheight() + 2 * self.pad
        if h != int(self["height"]):
            self.configure(height=h)

    def _draw(self, e):
        self.itemconfigure(self.item, width=max(1, e.width - 2 * self.pad))
        self.delete("back")
        self.image = rounded(e.width, e.height, px(14), self.fill, self["bg"], self.outline)
        self.create_image(0, 0, image=self.image, anchor="nw", tags="back")
        self.tag_lower("back")


class Field(Card):
    """A text box with a rounded border that turns green while you type in it."""

    def __init__(self, parent, secret=False):
        super().__init__(parent, pad=8, outline=LINE)
        self.entry = tk.Entry(self.body, font=fonts["ui"], relief="flat", bd=0, highlightthickness=0, bg="white", fg=INK,
                              insertbackground=INK, show="•" if secret else "")
        self.entry.pack(fill="x", padx=px(4))
        self.entry.bind("<FocusIn>", lambda e: self._outline(PRESS))
        self.entry.bind("<FocusOut>", lambda e: self._outline(LINE))
        self.bind("<Button-1>", lambda e: self.entry.focus_set())

    def _outline(self, color):
        self.outline = color
        self.image = rounded(self.winfo_width(), self.winfo_height(), px(14), self.fill, self["bg"], color)
        self.itemconfigure("back", image=self.image)


class Meter(tk.Canvas):
    def __init__(self, parent, share):
        super().__init__(parent, bg=parent["bg"], height=px(8), width=10, highlightthickness=0, bd=0)
        self.share = max(0.0, min(1.0, share))
        self.bind("<Configure>", self._draw)

    def _draw(self, e):
        self.delete("all")
        self.back = rounded(e.width, e.height, e.height // 2, "#e1e9e4", self["bg"])
        self.create_image(0, 0, image=self.back, anchor="nw")
        if self.share:
            w = max(e.height, round(e.width * self.share))
            self.front = rounded(w, e.height, e.height // 2, RED if self.share >= 1 else GREEN, "#e1e9e4")
            self.create_image(0, 0, image=self.front, anchor="nw")


def logo(size: int) -> Image.Image:
    """The EasyCheck mark, drawn on a 64-unit grid."""
    k = max(2, min(8, 2048 // size))
    big, u = size * k, size * k / 64
    ramp = Image.linear_gradient("L").resize((big, big))
    stops = [(at * 255, ImageColor.getrgb(color)) for at, color in LOGO]

    def mix(v, i):
        for (a, low), (b, high) in zip(stops, stops[1:]):
            if v <= b:
                return round(low[i] + (high[i] - low[i]) * (v - a) / (b - a))

    img = Image.merge("RGB", (ramp,) * 3).point([mix(v, i) for i in range(3) for v in range(256)])

    def shape(inset):
        """A continuous curve instead of a square with corner arcs."""
        mask, points, r = Image.new("L", (big, big), 0), [], 30 - inset
        for sx, sy, flip in ((1, -1, False), (1, 1, True), (-1, 1, False), (-1, -1, True)):
            quarter = []
            for n in range(65):
                t = n / 64
                a, b, c, d = (1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t ** 3
                quarter.append((b * 23 / 30 + c + d, a + b + c * 23 / 30))
            if flip:
                quarter.reverse()
            points += [((32 + sx * x * r) * u, (32 + sy * y * r) * u) for x, y in quarter]
        ImageDraw.Draw(mask).polygon(points, fill=255)
        return mask

    body = shape(0)
    if size >= 32:  # light catching the top edge
        edge = ImageChops.subtract(body, shape(1))
        fade = ramp.point([max(0, round(115 * (1 - v / 128))) for v in range(256)])
        img.paste("white", mask=ImageChops.multiply(edge, fade))
    width = (8 if size <= 24 else 7 if size <= 48 else 6) * u  # a thicker check stays clear when tiny

    def check(dy):
        mask = Image.new("L", (big, big), 0)
        d, points = ImageDraw.Draw(mask), [(x * u, (y + dy) * u) for x, y in CHECK]
        d.line(points, fill=255, width=round(width))
        for x, y in points:
            d.ellipse((x - width / 2, y - width / 2, x + width / 2, y + width / 2), fill=255)
        return mask

    if size >= 48:
        img.paste("#053d1d", mask=check(1.6).filter(ImageFilter.GaussianBlur(1.4 * u)).point(lambda v: round(v * 0.28)))
    img.paste("white", mask=check(0))
    img.putalpha(body)
    return img.resize((size, size), Image.LANCZOS)


def settle(win):
    """Gives every card its full height now. Tk only does it by itself for cards already on screen."""
    def visit(w):
        for child in w.winfo_children():
            visit(child)
        if isinstance(w, Card):
            w.update_idletasks()
            if w.winfo_width() > 2 * w.pad:
                w.itemconfigure(w.item, width=w.winfo_width() - 2 * w.pad)
                w.update_idletasks()
            w.fit()

    visit(win)
    win.update_idletasks()


def work_area(x, y, root):
    """The usable part of the screen that holds this point: left, top, right, bottom."""
    if sys.platform == "win32":
        from ctypes import wintypes

        class Info(ctypes.Structure):
            _fields_ = [("size", wintypes.DWORD), ("screen", wintypes.RECT), ("work", wintypes.RECT), ("flags", wintypes.DWORD)]

        u, info = ctypes.WinDLL("user32"), Info(size=ctypes.sizeof(Info))
        u.MonitorFromPoint.argtypes, u.MonitorFromPoint.restype = [wintypes.POINT, wintypes.DWORD], wintypes.HMONITOR
        u.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(Info)]
        if u.GetMonitorInfoW(u.MonitorFromPoint(wintypes.POINT(x, y), 2), ctypes.byref(info)):
            r = info.work
            return r.left, r.top, r.right, r.bottom
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()


def appear(win):
    """A short fade. The window takes clicks and keys from the first frame."""
    if not motion_allowed():
        win.attributes("-alpha", 1.0)
        win.deiconify()
        return
    win.attributes("-alpha", 0.0)
    win.deiconify()

    def step(a=0.0):
        if win.winfo_exists():
            a += (1 - a) * 0.4
            win.attributes("-alpha", 1.0 if a > 0.97 else a)
            if a <= 0.97:
                win.after(14, step, a)

    step()
