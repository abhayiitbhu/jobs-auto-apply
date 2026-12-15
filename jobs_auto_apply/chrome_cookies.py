"""Copy a site's cookies from the user's Chrome profile into the app's saved session (macOS).

Chrome encrypts cookie values with a key kept in the login Keychain ("Chrome Safe Storage");
macOS asks the user to allow that read. Only cookies for the given domain are copied.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import subprocess
import tempfile
from pathlib import Path

_SAMESITE = {0: "None", 1: "Lax", 2: "Strict"}


def _chrome_key() -> bytes:
    result = subprocess.run(
        ["security", "find-generic-password", "-w", "-s", "Chrome Safe Storage", "-a", "Chrome"],
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise RuntimeError(f"Could not read the Chrome key from Keychain: {result.stderr.strip()}")
    return hashlib.pbkdf2_hmac("sha1", result.stdout.strip().encode(), b"saltysalt", 1003, 16)


def _decrypt(blob: bytes, host: str, key: bytes) -> str:
    if blob[:3] not in (b"v10", b"v11"):
        return blob.decode()
    plain = subprocess.run(
        ["openssl", "enc", "-d", "-aes-128-cbc", "-K", key.hex(), "-iv", "20" * 16],
        input=blob[3:],
        capture_output=True,
        check=True,
    ).stdout
    if plain[:32] == hashlib.sha256(host.encode()).digest():  # newer Chrome prefixes a host hash
        plain = plain[32:]
    return plain.decode()


def read_chrome_cookies(profile_dir: Path, domain: str) -> list[dict]:
    """Playwright-format cookies of ``domain`` (and its subdomains) from a Chrome profile."""
    source = profile_dir / "Network" / "Cookies"
    if not source.exists():
        source = profile_dir / "Cookies"
    domain = domain.lstrip(".")
    key = _chrome_key()
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "Cookies"
        shutil.copy(source, copy)  # Chrome keeps the original locked while it runs
        db = sqlite3.connect(copy)
        try:
            rows = db.execute(
                "select host_key, name, encrypted_value, value, path, expires_utc, is_secure, is_httponly, samesite "
                "from cookies where host_key = ? or host_key like ?",
                (domain, f"%.{domain}"),
            ).fetchall()
        finally:
            db.close()
    cookies = []
    for host, name, encrypted, value, path, expires, secure, http_only, samesite in rows:
        cookies.append(
            {
                "name": name,
                "value": value or _decrypt(encrypted, host, key),
                "domain": host,
                "path": path,
                "expires": expires / 1e6 - 11644473600 if expires else -1,
                "httpOnly": bool(http_only),
                "secure": bool(secure),
                "sameSite": _SAMESITE.get(samesite, "Lax"),
            }
        )
    return cookies


def save_into_session(session_path: Path, domain: str, cookies: list[dict]) -> None:
    """Replace the session file's cookies for ``domain`` with ``cookies``; other cookies are kept."""
    domain = domain.lstrip(".")
    state = json.loads(session_path.read_text()) if session_path.exists() else {"cookies": [], "origins": []}
    state["cookies"] = [
        c
        for c in state.get("cookies", [])
        if not (c["domain"].lstrip(".") == domain or c["domain"].endswith("." + domain))
    ] + cookies
    session_path.parent.mkdir(parents=True, exist_ok=True)
    session_path.write_text(json.dumps(state))
