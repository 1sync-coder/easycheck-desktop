"""What EasyCheck needs from macOS: the shortcut, copy and paste in the front app, which app
is in front, the Keychain and starting at login. Imported only on a Mac.

macOS asks the user once to allow EasyCheck under Privacy & Security > Accessibility; until
they do, the shortcut and copy/paste don't work, and accessibility_allowed() is False.
"""
import os
import plistlib
import sys
import time

import keyring
from AppKit import NSApplicationActivateIgnoringOtherApps, NSRunningApplication, NSWorkspace
from ApplicationServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt
from pynput import keyboard
from Quartz import (CGEventSourceFlagsState, kCGEventFlagMaskAlternate, kCGEventFlagMaskCommand,
                    kCGEventFlagMaskControl, kCGEventFlagMaskShift, kCGEventSourceStateCombinedSessionState)

APP_ID = "com.easycheckapp.EasyCheck"
_keys = keyboard.Controller()


# --- permission -----------------------------------------------------------
def accessibility_allowed(ask: bool = False) -> bool:
    """With ask=True, macOS shows its own dialog that sends the user to System Settings."""
    return bool(AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: ask}))


def open_accessibility_settings():
    os.system("open 'x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility'")


# --- keys -----------------------------------------------------------------
def modifiers_down() -> bool:
    flags = CGEventSourceFlagsState(kCGEventSourceStateCombinedSessionState)
    return bool(flags & (kCGEventFlagMaskCommand | kCGEventFlagMaskShift | kCGEventFlagMaskControl | kCGEventFlagMaskAlternate))


def _press_cmd(letter: str):
    with _keys.pressed(keyboard.Key.cmd):
        _keys.press(letter)
        _keys.release(letter)


def send_copy():
    _press_cmd("c")


def send_paste():
    _press_cmd("v")


def pynput_hotkey(hotkey: str) -> str:
    """"ctrl+shift+g" -> "<ctrl>+<shift>+g", the form pynput takes."""
    names = {"ctrl": "<ctrl>", "shift": "<shift>", "alt": "<alt>", "cmd": "<cmd>", "space": "<space>"}
    parts = []
    for part in hotkey.lower().split("+"):
        part = part.strip()
        parts.append(names.get(part) or (f"<{part}>" if part.startswith("f") and part[1:].isdigit() else part))
    return "+".join(parts)


class Hotkey:
    """One global shortcut, listened for on pynput's own thread."""

    def __init__(self):
        self._listener = None

    def set(self, hotkey: str, callback):
        self.clear()
        self._listener = keyboard.GlobalHotKeys({pynput_hotkey(hotkey): callback})
        self._listener.daemon = True
        self._listener.start()

    def clear(self):
        if self._listener is not None:
            self._listener.stop()
            self._listener = None


# Tk on macOS: state bits and the keys a shortcut may use.
_MODS = ((0x4, "ctrl"), (0x10, "alt"), (0x8, "cmd"), (0x1, "shift"))
TAKEN = {"cmd+c", "cmd+v", "cmd+x", "cmd+z", "cmd+a", "cmd+q", "cmd+w", "cmd+s", "cmd+tab", "cmd+space", "ctrl+space"}


def read_shortcut(state: int, keysym: str):
    """(shortcut, problem) for a key press in Tk, or (None, None) while only modifiers are down."""
    key = keysym.lower()
    if key.startswith(("shift", "control", "alt", "option", "meta", "super", "command", "caps")):
        return None, None
    mods = [name for bit, name in _MODS if state & bit]
    function = key.startswith("f") and key[1:].isdigit() and 1 <= int(key[1:]) <= 12
    if not (function or key == "space" or (len(key) == 1 and key.isalnum())):
        return None, "Use a letter, a number, Space or F1 to F12."
    if not function and not {"ctrl", "alt", "cmd"} & set(mods):
        return None, "Hold Control, Option or Command as well, so normal typing doesn't start EasyCheck."
    hotkey = "+".join([*mods, key])
    if hotkey in TAKEN:
        return None, "Other apps already use those keys. Try adding Shift."
    return hotkey, None


# --- the app in front -----------------------------------------------------
def foreground_app():
    app = NSWorkspace.sharedWorkspace().frontmostApplication()
    return int(app.processIdentifier()) if app else None


def focus_app(pid):
    app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid) if pid else None
    if app:
        app.activateWithOptions_(NSApplicationActivateIgnoringOtherApps)


def is_foreground(pid) -> bool:
    return bool(pid) and foreground_app() == pid


# --- sign-in, kept in the Keychain ----------------------------------------
def load_secret(name: str):
    try:
        return keyring.get_password(APP_ID, name)
    except Exception:
        return None


def store_secret(name: str, value):
    try:
        if value is None:
            keyring.delete_password(APP_ID, name)
        else:
            keyring.set_password(APP_ID, name, value)
    except Exception:
        pass


# --- start at login -------------------------------------------------------
AGENT = os.path.expanduser(f"~/Library/LaunchAgents/{APP_ID}.plist")


def _program():
    """The app bundle's own executable, or this script when run from source."""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    return [sys.executable, os.path.abspath(sys.argv[0])]


def startup_enabled() -> bool:
    return os.path.exists(AGENT)


def set_startup(enabled: bool):
    if not enabled:
        if os.path.exists(AGENT):
            os.remove(AGENT)
        return
    os.makedirs(os.path.dirname(AGENT), exist_ok=True)
    with open(AGENT, "wb") as f:
        plistlib.dump({"Label": APP_ID, "ProgramArguments": _program(), "RunAtLoad": True}, f)


def wait(seconds: float):
    time.sleep(seconds)
