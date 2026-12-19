"""Updates for EasyCheck: stable releases only, always checked, never silent.

An installer runs only when its size and SHA-256 match the published release AND
Windows reports a valid code signature from the expected publisher.
"""
import hashlib
import os
import re
import subprocess
import tempfile
import urllib.request

from service import ServiceError, http_json
from version import VERSION

_STABLE = re.compile(r"^\d+\.\d+\.\d+$")


def parse(version: str):
    return tuple(int(p) for p in version.split("."))


def find_update(api_url: str, current: str = VERSION):
    """The newest stable release when it is newer than `current`, else None."""
    status, data = http_json(api_url + "/v1/releases/latest", timeout=20)
    if status == 404:
        return None
    r = data.get("release")
    if status != 200 or not isinstance(r, dict):
        raise ServiceError("Couldn't check for updates. Try again later.")
    version, url, sha = str(r.get("version")), str(r.get("downloadUrl")), str(r.get("sha256"))
    if not _STABLE.match(version) or not url.startswith("https://") or not re.match(r"^[0-9a-f]{64}$", sha):
        raise ServiceError("The update information isn't valid, so it was ignored.")
    if parse(version) <= parse(current):
        return None
    minimum = r.get("minSupportedVersion")
    return {
        "version": version, "url": url, "sha256": sha, "size": int(r.get("fileSize") or 0),
        "notes": str(r.get("releaseNotes") or ""),
        "required": bool(minimum and _STABLE.match(str(minimum)) and parse(current) < parse(str(minimum))),
    }


def signature(path: str):
    """(status, signer subject) from Windows' own Authenticode check."""
    env = {**os.environ, "EC_FILE": path}
    env.pop("PSModulePath", None)  # a PowerShell 7 path breaks Windows PowerShell's modules
    root = os.environ.get("SystemRoot", r"C:\Windows")
    out = subprocess.run(
        [os.path.join(root, r"System32\WindowsPowerShell\v1.0\powershell.exe"), "-NoProfile", "-NonInteractive", "-Command",
         "$s = Get-AuthenticodeSignature -LiteralPath $env:EC_FILE; $s.Status; $s.SignerCertificate.Subject"],
        capture_output=True, text=True, env=env, timeout=60, creationflags=0x08000000)
    lines = out.stdout.strip().splitlines()
    return (lines[0].strip() if lines else "Unknown"), (lines[1].strip() if len(lines) > 1 else "")


def publisher_matches(subject: str, publisher: str) -> bool:
    """`publisher` must equal the certificate's CN exactly, not merely appear in it."""
    m = re.match(r'CN=(?:"((?:[^"]|"")*)"|([^,]*))(?:,|$)', subject)
    name = (m.group(1) or m.group(2) or "").replace('""', '"').strip() if m else ""
    return bool(publisher) and name == publisher


def download(update: dict, publisher: str, progress=lambda done, total: None) -> str:
    """Downloads and verifies an installer. Returns its path, or raises and deletes it."""
    folder = tempfile.mkdtemp(prefix="EasyCheck-update-")
    path = os.path.join(folder, f"EasyCheck-Setup-{update['version']}.exe")
    digest, done = hashlib.sha256(), 0
    try:
        with urllib.request.urlopen(update["url"], timeout=60) as r, open(path, "wb") as f:
            if not r.geturl().startswith("https://"):
                raise ServiceError("The update server isn't secure, so nothing was installed.")
            while chunk := r.read(256 * 1024):
                done += len(chunk)
                if done > update["size"]:
                    break
                digest.update(chunk)
                f.write(chunk)
                progress(done, update["size"])
        verify(path, update, publisher, done, digest.hexdigest())
        return path
    except Exception as e:
        discard(path)
        if isinstance(e, ServiceError):
            raise
        raise ServiceError("The update couldn't be downloaded. Try again later.") from e


def verify(path, update, publisher, size, sha256):
    if size != update["size"] or sha256 != update["sha256"]:
        raise ServiceError("The download doesn't match the published release, so it was deleted.")
    status, subject = signature(path)
    if status != "Valid" or not publisher_matches(subject, publisher):
        raise ServiceError("The update isn't signed by EasyCheck's publisher, so it was deleted.")


def discard(path):
    try:
        os.remove(path)
        os.rmdir(os.path.dirname(path))
    except OSError:
        pass


def launch(path: str):
    os.startfile(path)  # the installer closes and restarts EasyCheck itself
