import hashlib
import http.server
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import checker
import easycheck
import service
import updater
from service import Account, ServiceError

WINDOWS_ONLY = unittest.skipIf(sys.platform == "darwin", "Windows only")
MAC_ONLY = unittest.skipUnless(sys.platform == "darwin", "Mac only")


class OriginalBehaviour(unittest.TestCase):
    """What EasyCheck did before accounts existed must keep working."""

    def test_parse_result(self):
        r = checker.parse_result('```json\n{"corrected": "Hi.", "changes": ["a"]}\n```', " hi\n")
        self.assertEqual(r, {"corrected": " Hi.\n", "changes": ["a"]})
        self.assertEqual(checker.parse_result("plain", "x")["corrected"], "plain")
        with self.assertRaises(ValueError):  # cut off halfway
            checker.parse_result('{"corrected": "Hi the', "hi")

    def test_word_diff_rebuilds_both_sides(self):
        a, b = "he go home", "He goes home."
        parts = checker.word_diff(a, b)
        self.assertEqual("".join(t for k, t in parts if k != "ins"), a)
        self.assertEqual("".join(t for k, t in parts if k != "del"), b)

    def test_unconfigured_service_is_off(self):
        acc = Account(dict.fromkeys(("api_url", "supabase_url", "supabase_anon_key"), ""), "nope")
        self.assertFalse(acc.configured or acc.signed_in)

    def test_default_hotkey(self):
        import easycheck
        self.assertEqual(easycheck.DEFAULTS["hotkey"], "ctrl+shift+g")
        self.assertEqual(checker.MODEL, "claude-haiku-5-5")


class Backend(http.server.BaseHTTPRequestHandler):
    refreshes, release, used = 0, None, 0

    def log_message(self, *a): pass

    def reply(self, status, data):
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.reply(200, {"release": Backend.release}) if Backend.release else self.reply(404, {})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        token = {"access_token": "t1", "refresh_token": "refresh-token-one", "expires_in": 3600, "user": {"email": "a@example.com"}}
        if "grant_type=password" in self.path:
            return self.reply(200, token) if body["password"] == "right" else self.reply(400, {"error_code": "invalid_credentials"})
        if "grant_type=refresh" in self.path:
            Backend.refreshes += 1
            return self.reply(200, {**token, "access_token": "t2"}) if body["refresh_token"] == "refresh-token-one" else self.reply(400, {})
        if self.path == "/v1/check":
            if self.headers["Authorization"] != "Bearer t2":
                return self.reply(401, {"error": {"code": "signed_out", "message": "Sign in"}})
            if body["text"] == "over":
                return self.reply(402, {"error": {"code": "limit_reached", "message": "You've used all 30"}})
            return self.reply(200, {"corrected": "Hi.", "changes": [], "usage": {"used": 1, "limit": 30}})


class Service(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Backend)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def account(self, path):
        return Account({"api_url": self.url, "supabase_url": self.url, "supabase_anon_key": "k"}, path)

    @WINDOWS_ONLY
    def test_sign_in_refresh_check_and_limit(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "session.dat")
            acc = self.account(path)
            with self.assertRaisesRegex(ServiceError, "don't match"):
                acc.sign_in("a@example.com", "wrong")
            acc.sign_in("a@example.com", "right")
            with open(path, "rb") as f:
                self.assertNotIn(b"refresh-token-one", f.read())  # encrypted on disk
            again = self.account(path)  # a restart keeps the session
            self.assertEqual(again.email, "a@example.com")
            self.assertEqual(again.check("hi", "fix")["corrected"], "Hi.")  # 401, refresh, retry
            with self.assertRaises(ServiceError) as e:
                again.check("over", "fix")
            self.assertEqual(e.exception.code, "limit_reached")
            again.session.update(expires=time.time() - 1, refresh="revoked")
            with self.assertRaisesRegex(ServiceError, "session ended"):
                again.check("hi", "fix")
            self.assertFalse(again.signed_in or os.path.exists(path))

    def test_find_update(self):
        base = {"version": "1.2.0", "downloadUrl": "https://x.test/a.exe", "sha256": "a" * 64, "fileSize": 5, "releaseNotes": "n"}
        Backend.release = None
        self.assertIsNone(updater.find_update(self.url, "1.0.0"))
        Backend.release = base
        self.assertFalse(updater.find_update(self.url, "1.0.0")["required"])
        self.assertIsNone(updater.find_update(self.url, "1.2.0"))
        self.assertIsNone(updater.find_update(self.url, "1.10.0"))
        Backend.release = {**base, "minSupportedVersion": "1.1.0"}
        self.assertTrue(updater.find_update(self.url, "1.0.0")["required"])
        for bad in ({"version": "2.0.0-beta"}, {"downloadUrl": "http://x.test/a"}, {"sha256": "zz"}):
            Backend.release = {**base, **bad}
            with self.assertRaises(ServiceError):
                updater.find_update(self.url, "1.0.0")


@WINDOWS_ONLY
class UpdateVerification(unittest.TestCase):
    def test_publisher_is_an_exact_match(self):
        self.assertTrue(updater.publisher_matches('CN="Acme, Inc.", O=x', "Acme, Inc."))
        self.assertTrue(updater.publisher_matches("CN=Acme, O=x", "Acme"))
        self.assertFalse(updater.publisher_matches("CN=Acme Evil, O=x", "Acme"))
        self.assertFalse(updater.publisher_matches("CN=Evil, O=Acme", "Acme"))
        self.assertFalse(updater.publisher_matches("CN=, O=x", ""))

    def test_wrong_checksum_unsigned_and_wrong_publisher_are_refused(self):
        notepad = os.path.join(os.environ["SystemRoot"], r"System32\WindowsPowerShell\v1.0\powershell.exe")
        with open(notepad, "rb") as f:
            data = f.read()
        info = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        with self.assertRaisesRegex(ServiceError, "doesn't match"):
            updater.verify(notepad, info, "x", len(data), "0" * 64)
        status, subject = updater.signature(notepad)
        self.assertEqual(status, "Valid")
        with self.assertRaisesRegex(ServiceError, "isn't signed"):
            updater.verify(notepad, info, "Someone Else", len(data), info["sha256"])
        updater.verify(notepad, info, "Microsoft Windows", len(data), info["sha256"])
        with tempfile.TemporaryDirectory() as d:
            unsigned = os.path.join(d, "u.exe")
            with open(unsigned, "wb") as f:
                f.write(b"MZ not signed")
            self.assertNotEqual(updater.signature(unsigned)[0], "Valid")

    def test_failed_download_leaves_nothing_behind(self):
        body = mock.MagicMock()
        body.__enter__.return_value = body
        body.geturl.return_value = "https://x.test/a.exe"
        body.read.side_effect = [b"tampered", b""]
        with tempfile.TemporaryDirectory() as d, mock.patch("urllib.request.urlopen", return_value=body), \
                mock.patch("tempfile.mkdtemp", side_effect=lambda **k: (os.mkdir(os.path.join(d, "u")), os.path.join(d, "u"))[1]):
            with self.assertRaisesRegex(ServiceError, "doesn't match"):
                updater.download({"version": "1.1.0", "url": "https://x.test/a.exe", "size": 8, "sha256": "0" * 64}, "P")
            self.assertEqual(os.listdir(d), [])


class Replace(unittest.TestCase):
    def test_never_pastes_into_another_window(self):
        import easycheck
        with mock.patch.object(easycheck, "is_foreground", return_value=False), \
             mock.patch.object(easycheck, "focus_window"), mock.patch.object(easycheck.time, "sleep"), \
             mock.patch.object(easycheck.keyboard, "send") as send, mock.patch.object(easycheck.pyperclip, "copy") as copy:
            self.assertFalse(easycheck.paste_text("fixed", "old", 1))
        send.assert_not_called()
        copy.assert_called_once_with("fixed")


class LineBreaks(unittest.TestCase):
    """Text copied from Word and Outlook has Windows line breaks."""

    def test_only_the_word_is_marked(self):
        app = mock.Mock(busy=True)
        with mock.patch.object(easycheck, "grab_selection", return_value=("Hi,\r\n\r\nHappy to be hear.", "old")):
            easycheck.App._grab_and_check(app, 1)
        text = app.q.put.call_args[0][0][1]
        changed = [p for p in checker.word_diff(text, "Hi,\n\nHappy to be here.") if p[0] != "same"]
        self.assertEqual(changed, [("del", "hear"), ("ins", "here")])

    @WINDOWS_ONLY
    def test_clipboard_gets_windows_line_breaks(self):
        self.assertEqual(easycheck.windows_lines("a\n\nb\r\nc"), "a\r\n\r\nb\r\nc")


class Usage(unittest.TestCase):
    def test_open_settings_follow_each_correction(self):
        app = mock.Mock(me={"plan": "free", "used": 0, "limit": 30, "resetsOn": "2027-01-01"})
        app.show_me = lambda me, error="": easycheck.App.show_me(app, me, error)
        for used in (1, 2):
            easycheck.App.show_usage(app, {"plan": "free", "used": used, "limit": 30})
            self.assertEqual((app.me["used"], app.me["resetsOn"]), (used, "2027-01-01"))
            self.assertEqual(app.settings.render_account.call_count, used)
        easycheck.App.show_me(app, dict(app.me))  # nothing new: don't redraw under the pointer
        easycheck.App.show_usage(app, None)  # a correction made with the backup key isn't counted
        self.assertEqual(app.settings.render_account.call_count, 2)


class Settings(unittest.TestCase):
    @WINDOWS_ONLY
    def test_shortcut_recording(self):
        ctrl, shift, alt = 0x4, 0x1, 0x20000
        self.assertEqual(easycheck.read_shortcut(ctrl | shift, 0x48), ("ctrl+shift+h", None))
        self.assertEqual(easycheck.read_shortcut(ctrl | alt, 0x20), ("ctrl+alt+space", None))
        self.assertEqual(easycheck.read_shortcut(0, 0x77), ("f8", None))
        self.assertEqual(easycheck.read_shortcut(ctrl, 17), (None, None))
        for state, key in ((ctrl, 0x43), (shift, 0x48), (0, 0x48), (ctrl, 0xBC)):  # copy, capital H, plain h, comma
            hotkey, problem = easycheck.read_shortcut(state, key)
            self.assertIsNone(hotkey)
            self.assertTrue(problem)

    def test_unknown_writing_style_falls_back(self):
        for saved, used in (("casual", "casual"), ("reply", "fix"), ("gone", "fix")):
            with tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, "config.json")
                with open(path, "w", encoding="utf-8") as f:
                    json.dump({"default_mode": saved, "api_key": "kept"}, f)
                with mock.patch.object(easycheck, "CONFIG_PATH", path):
                    cfg = easycheck.load_config()
                self.assertEqual((cfg["default_mode"], cfg["api_key"]), (used, "kept"))


if __name__ == "__main__":
    unittest.main()


@MAC_ONLY
class Mac(unittest.TestCase):
    def test_shortcut_recording(self):
        import macos
        ctrl, shift, opt, cmd = 0x4, 0x1, 0x10, 0x8
        self.assertEqual(macos.read_shortcut(ctrl | shift, "H"), ("ctrl+shift+h", None))
        self.assertEqual(macos.read_shortcut(cmd | opt, "space"), ("alt+cmd+space", None))
        self.assertEqual(macos.read_shortcut(0, "F8"), ("f8", None))
        self.assertEqual(macos.read_shortcut(ctrl, "Control_L"), (None, None))
        for state, key in ((cmd, "c"), (shift, "h"), (0, "h"), (ctrl, "comma")):
            hotkey, problem = macos.read_shortcut(state, key)
            self.assertIsNone(hotkey)
            self.assertTrue(problem)
        self.assertEqual(macos.pynput_hotkey("ctrl+shift+g"), "<ctrl>+<shift>+g")
        self.assertEqual(macos.pynput_hotkey("alt+f8"), "<alt>+<f8>")

    def test_session_is_kept_in_the_keychain_not_a_file(self):
        import macos
        saved = {}
        with mock.patch.object(macos, "load_secret", lambda n: saved.get(n)), \
             mock.patch.object(macos, "store_secret", lambda n, v: saved.pop(n, None) if v is None else saved.update({n: v})), \
             tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "session.dat")
            acc = Account({"api_url": "x", "supabase_url": "x", "supabase_anon_key": "k"}, path)
            acc._store({"access": "a", "refresh": "r", "expires": 0, "email": "a@example.com"})
            self.assertFalse(os.path.exists(path))
            again = Account(acc.cfg, path)
            self.assertEqual(again.email, "a@example.com")
            again._store(None)
            self.assertEqual(saved, {})
