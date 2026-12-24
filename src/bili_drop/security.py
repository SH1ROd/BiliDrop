"""Security utilities: SSRF validation, safe redirect resolution, token crypto, and log redaction."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import os
import secrets
import socket
import time
from pathlib import Path
from typing import Iterable, Sequence
from urllib.parse import urljoin, urlsplit

import httpx
from cryptography.fernet import Fernet, InvalidToken


class SecurityError(ValueError):
    """Raised when a URL, host, or authentication token violates security boundaries."""


_BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "metadata.google.internal",
}


def host_in(host: str, domains: Sequence[str]) -> bool:
    """Return True if `host` equals or is a subdomain of any domain in `domains`."""
    h = (host or "").strip().lower().rstrip(".")
    if not h:
        return False
    for d in domains:
        dom = d.strip().lower().lstrip(".").rstrip(".")
        if h == dom or h.endswith("." + dom):
            return True
    return False


def url_in(url: str | None, domains: Sequence[str]) -> bool:
    if not url:
        return False
    try:
        p = urlsplit(url.strip())
    except ValueError:
        return False
    return p.scheme in ("http", "https") and host_in(p.hostname or "", domains)


def _check_ip(ip_str: str) -> None:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError as exc:
        raise SecurityError(f"Invalid IP address: {ip_str}") from exc
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    ):
        raise SecurityError(f"Blocked non-public IP target: {ip_str}")


def validate_public_url(url: str, *, resolve_dns: bool = True) -> str:
    """Validate that `url` is http(s) and points strictly to a public host (SSRF defense)."""
    raw = (url or "").strip()
    try:
        parsed = urlsplit(raw)
    except ValueError as exc:
        raise SecurityError("Malformed URL") from exc
    if parsed.scheme not in ("http", "https"):
        raise SecurityError(f"Unsupported URL scheme: {parsed.scheme!r}")
    if parsed.username or parsed.password:
        raise SecurityError("Embedded credentials in URL are not allowed")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise SecurityError("URL is missing hostname")
    if host in _BLOCKED_HOSTNAMES or host.endswith((".local", ".localhost", ".internal")):
        raise SecurityError(f"Blocked local hostname: {host}")

    # Direct IP literal check (parse first so SecurityError is never caught by ValueError)
    parsed_ip = None
    try:
        parsed_ip = ipaddress.ip_address(host)
    except ValueError:
        parsed_ip = None
    if parsed_ip is not None:
        _check_ip(str(parsed_ip))
        return raw

    if resolve_dns:
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise SecurityError(f"DNS resolution failed for {host}") from exc
        if not infos:
            raise SecurityError(f"No DNS records for {host}")
        for info in infos:
            _check_ip(info[4][0])
    return raw


def resolve_safe_redirects(
    url: str,
    *,
    max_hops: int = 5,
    timeout: float = 10.0,
    user_agent: str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
) -> str:
    """Follow HTTP 3xx redirects manually while checking every hop for SSRF."""
    current = validate_public_url(url)
    with httpx.Client(follow_redirects=False, timeout=timeout, headers={"User-Agent": user_agent}) as client:
        for _ in range(max_hops):
            resp = client.get(current)
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = (resp.headers.get("location") or "").strip()
                if not loc:
                    break
                nxt = urljoin(current, loc)
                current = validate_public_url(nxt)
                continue
            break
    return current


# ---- Token & Secret helpers -------------------------------------------------

def generate_member_token() -> str:
    return "bd_" + secrets.token_urlsafe(24)


def hash_token(token: str) -> str:
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def make_token_hint(token: str) -> str:
    t = (token or "").strip()
    if len(t) <= 8:
        return "****"
    return f"{t[:6]}...{t[-4:]}"


def _load_or_create_fernet(secrets_dir: Path) -> Fernet:
    key_path = secrets_dir / "app.key"
    if key_path.is_file():
        key = key_path.read_bytes().strip()
        return Fernet(key)
    secrets_dir.mkdir(parents=True, exist_ok=True)
    key = Fernet.generate_key()
    fd = os.open(str(key_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(key)
    except Exception:
        key_path.unlink(missing_ok=True)
        raise
    return Fernet(key)


def encrypt_value(plaintext: str, secrets_dir: Path) -> str:
    return _load_or_create_fernet(secrets_dir).encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_value(ciphertext: str, secrets_dir: Path) -> str:
    if not ciphertext:
        return ""
    try:
        return _load_or_create_fernet(secrets_dir).decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except InvalidToken:
        return ""


def make_admin_session_cookie(password: str, *, ttl_seconds: int = 7 * 86400) -> str:
    exp = int(time.time()) + ttl_seconds
    payload = f"admin:{exp}".encode("utf-8")
    sig = hmac.new(password.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    raw = f"{exp}.{sig}".encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def verify_admin_session_cookie(cookie_value: str, password: str) -> bool:
    if not cookie_value or not password:
        return False
    try:
        raw = base64.urlsafe_b64decode(cookie_value.encode("ascii")).decode("utf-8")
        exp_str, sig = raw.split(".", 1)
        exp = int(exp_str)
    except Exception:
        return False
    if exp < int(time.time()):
        return False
    expected = hmac.new(password.encode("utf-8"), f"admin:{exp}".encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def redact_secrets(text: str, secret_values: Iterable[str]) -> str:
    out = str(text or "")
    for secret in secret_values:
        if secret and len(secret) >= 6:
            out = out.replace(secret, "[REDACTED]")
    return out
