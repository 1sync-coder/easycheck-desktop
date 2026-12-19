"""EasyCheck account: sign-in through Supabase and corrections through the EasyCheck API.

Standard library only. With an empty service_config.json accounts are off, and only a
key saved by an older version still works.
"""
import ctypes
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request

from version import VERSION

IS_WIN = sys.platform == "win32"


class ServiceError(Exception):
    """A problem to show to the user as it is. `code` is the API's error code."""

    def __init__(self, message, code=""):
        super().__init__(message)
        self.code = code


def load_service_config() -> dict:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    cfg = {"api_url": "", "supabase_url": "", "supabase_anon_key": "", "site_url": "", "publisher": ""}
    try:
        with open(os.path.join(base, "service_config.json"), encoding="utf-8") as f:
            cfg.update(json.load(f))
    except (OSError, json.JSONDecodeError):
        pass
    if not getattr(sys, "frozen", False):  # development only; a shipped app can't be redirected
        for k in cfg:
            cfg[k] = os.environ.get("EASYCHECK_" + k.upper(), cfg[k])
    return {k: str(v).rstrip("/") for k, v in cfg.items()}


def http_json(url, body=None, headers=None, timeout=75):
    """Returns (status, parsed JSON or {})."""
    h = {"User-Agent": f"EasyCheck/{VERSION}", "Accept": "application/json", **(headers or {})}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        h["Content-Type"] = "application/json"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data, h), timeout=timeout) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        with e:
            status, raw = e.code, e.read()
    except (urllib.error.URLError, OSError) as e:
        raise ServiceError("Couldn't reach EasyCheck. Check your internet connection.", "offline") from e
    try:
        parsed = json.loads(raw) if raw else {}
    except ValueError:
        parsed = {}
    return status, parsed if isinstance(parsed, dict) else {}


# --- session file, encrypted for the current Windows user ---------------
class _Blob(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.POINTER(ctypes.c_char))]


def _dpapi(name: str, data: bytes) -> bytes:
    src = _Blob(len(data), ctypes.cast(ctypes.create_string_buffer(data, len(data)), ctypes.POINTER(ctypes.c_char)))
    out = _Blob()
    if not getattr(ctypes.windll.crypt32, name)(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(out)):
        raise OSError(f"{name} failed")
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        kernel32 = ctypes.windll.kernel32
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree(out.data)


class Account:
    def __init__(self, cfg: dict, session_path: str):
        self.cfg, self.path = cfg, session_path
        self.lock = threading.Lock()
        self.session = self._load()

    @property
    def configured(self) -> bool:
        return all(self.cfg[k] for k in ("api_url", "supabase_url", "supabase_anon_key"))

    @property
    def signed_in(self) -> bool:
        return self.configured and bool(self.session)

    @property
    def email(self) -> str:
        return (self.session or {}).get("email", "")

    def _load(self):
        if sys.platform == "darwin":
            import macos
            saved = macos.load_secret("session")
            try:
                return json.loads(saved) if saved else None
            except ValueError:
                return None
        if not IS_WIN:
            return None
        try:
            with open(self.path, "rb") as f:
                return json.loads(_dpapi("CryptUnprotectData", f.read()))
        except (OSError, ValueError):
            return None

    def _store(self, session):
        self.session = session
        if sys.platform == "darwin":
            import macos
            macos.store_secret("session", None if session is None else json.dumps(session))
            return
        if session is None:
            try:
                os.remove(self.path)
            except OSError:
                pass
        elif IS_WIN:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path, "wb") as f:
                f.write(_dpapi("CryptProtectData", json.dumps(session).encode("utf-8")))

    def _token_request(self, grant: str, body: dict):
        status, data = http_json(
            f"{self.cfg['supabase_url']}/auth/v1/token?grant_type={grant}", body,
            {"apikey": self.cfg["supabase_anon_key"]}, timeout=30)
        if status == 200 and data.get("access_token"):
            self._store({
                "access": data["access_token"], "refresh": data["refresh_token"],
                "expires": time.time() + int(data.get("expires_in", 3600)),
                "email": (data.get("user") or {}).get("email", self.email),
            })
        return status, data

    def sign_in(self, email: str, password: str):
        with self.lock:
            status, data = self._token_request("password", {"email": email.strip(), "password": password})
        if status == 200:
            return
        if data.get("error_code") == "email_not_confirmed":
            raise ServiceError("Confirm your email first: open the link we sent you.")
        if status in (400, 401, 422):
            raise ServiceError("That email and password don't match an account.")
        if status == 429:
            raise ServiceError("Too many attempts. Wait a few minutes and try again.")
        raise ServiceError("Sign-in isn't available right now. Try again in a moment.")

    def sign_out(self):
        with self.lock:
            session, self.session = self.session, None
            self._store(None)
        if session:
            try:
                http_json(f"{self.cfg['supabase_url']}/auth/v1/logout?scope=local", {},
                          {"apikey": self.cfg["supabase_anon_key"], "Authorization": "Bearer " + session["access"]}, timeout=10)
            except ServiceError:
                pass

    def _access_token(self, force=False) -> str:
        with self.lock:  # refresh tokens are single-use, so only one thread refreshes
            if not self.session:
                raise ServiceError("Sign in again in Settings.", "signed_out")
            if force or time.time() > self.session["expires"] - 60:
                status, _ = self._token_request("refresh_token", {"refresh_token": self.session["refresh"]})
                if status in (400, 401, 403):
                    self._store(None)
                    raise ServiceError("Your session ended. Sign in again in Settings.", "signed_out")
                if status != 200:
                    raise ServiceError("Couldn't refresh your sign-in. Try again in a moment.")
            return self.session["access"]

    def _call(self, path: str, body=None) -> dict:
        for attempt in (0, 1):
            token = self._access_token(force=attempt == 1)
            status, data = http_json(self.cfg["api_url"] + path, body, {"Authorization": "Bearer " + token})
            if status != 401:
                break
        if status == 200:
            return data
        err = data.get("error") if isinstance(data.get("error"), dict) else {}
        raise ServiceError(err.get("message") or "EasyCheck isn't available right now. Try again in a moment.", err.get("code", ""))

    def check(self, text: str, mode: str) -> dict:
        data = self._call("/v1/check", {"text": text, "mode": mode})
        return {"corrected": str(data["corrected"]), "changes": [str(c) for c in data.get("changes", [])],
                "usage": data.get("usage")}

    def quiz(self) -> list:
        """Every quiz question in a new order. The API refuses Free accounts with the code "pro_only"."""
        return self._call("/v1/quiz")["questions"]

    def me(self) -> dict:
        return self._call("/v1/me")
