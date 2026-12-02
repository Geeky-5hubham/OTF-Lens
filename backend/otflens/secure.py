"""Secret references, secret redaction and outbound endpoint validation (SSRF protection)."""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import os
import re
import socket
from pathlib import Path
from urllib.parse import urlparse

from cryptography.fernet import Fernet, InvalidToken

from otflens.config import get_settings
from otflens.errors import SsrfBlocked, ValidationFailed

REDACTED = "***REDACTED***"
SECRET_REF_RE = re.compile(r"^(env|secret|local)://(.+)$")

SENSITIVE_KEYS = re.compile(
    r"(secret|password|passwd|token|credential|api[_-]?key|access[_-]?key|session[_-]?token|authorization|bearer|private[_-]?key)",
    re.I,
)
# keys that look sensitive but only carry a reference or a flag (safe to display)
SAFE_KEY_SUFFIXES = ("_ref", "_configured", "_source")

_SECRET_VALUE_PATTERNS = [
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{16,}"),
    re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{5,}"),
]


def is_secret_ref(value: object) -> bool:
    return isinstance(value, str) and SECRET_REF_RE.match(value) is not None


def _fernet() -> Fernet:
    seed = get_settings().secret_key or "otflens-insecure-dev-key"
    key = base64.urlsafe_b64encode(hashlib.sha256(seed.encode()).digest())
    return Fernet(key)


def encrypt_secret(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt_secret(token: str) -> str:
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken as exc:  # pragma: no cover - key rotation error
        raise ValidationFailed(
            "Stored secret cannot be decrypted",
            hint="OTFLENS_SECRET_KEY changed since the secret was stored; re-enter the credential.",
        ) from exc


def resolve_secret_ref(ref: str, db_lookup=None) -> str:
    """Resolve env://NAME, secret://name (encrypted DB store) and local://relative/path."""
    m = SECRET_REF_RE.match(ref)
    if not m:
        raise ValidationFailed(f"Not a secret reference: {redact_text(ref)}")
    scheme, name = m.group(1), m.group(2)
    if scheme == "env":
        val = os.environ.get(name)
        if val is None:
            raise ValidationFailed(
                f"Environment variable '{name}' referenced by env:// is not set",
                hint="Set the variable on the OTF Lens server/worker process.",
            )
        return val
    if scheme == "secret":
        if db_lookup is None:
            raise ValidationFailed("secret:// references need the secret store")
        val = db_lookup(name)
        if val is None:
            raise ValidationFailed(f"Secret '{name}' does not exist", hint="Create it in Connections > Secrets.")
        return val
    root = get_settings().secret_files_dir
    if not root:
        raise ValidationFailed(
            "local:// secrets are disabled", hint="Set OTFLENS_SECRET_FILES_DIR to enable file-based secrets."
        )
    base = Path(root).resolve()
    target = (base / name).resolve()
    if base != target and base not in target.parents:
        raise ValidationFailed("local:// secret path escapes the secrets directory")
    if not target.is_file():
        raise ValidationFailed(f"Secret file '{name}' not found")
    return target.read_text(encoding="utf-8").strip()


def redact_text(text: str) -> str:
    for pat in _SECRET_VALUE_PATTERNS:
        text = pat.sub(REDACTED, text)
    return text


def redact(obj, _key: str | None = None):
    """Recursively redact sensitive keys/values. Secret *references* are kept (they are not secrets)."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            ks = str(k)
            sensitive = SENSITIVE_KEYS.search(ks) and not ks.lower().endswith(SAFE_KEY_SUFFIXES)
            if sensitive and isinstance(v, str | bytes) and not is_secret_ref(v):
                out[k] = REDACTED if v else v
            elif sensitive and isinstance(v, dict | list):
                out[k] = redact(v, ks)
            else:
                out[k] = redact(v, ks)
        return out
    if isinstance(obj, list | tuple):
        return [redact(v, _key) for v in obj]
    if isinstance(obj, str):
        return redact_text(obj)
    return obj


# ---------------------------------------------------------------- SSRF protection

_BLOCKED_ALWAYS = [
    ipaddress.ip_network("169.254.0.0/16"),  # link-local incl. cloud metadata
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("fd00:ec2::/32"),
]


def _is_private(ip: ipaddress._BaseAddress) -> bool:
    return ip.is_private or ip.is_loopback or ip.is_reserved or ip.is_multicast or ip.is_unspecified  # type: ignore[attr-defined]


def validate_outbound_url(url: str, *, purpose: str = "endpoint", allow_schemes=("http", "https")) -> str:
    """Reject URLs that would let a user make the server reach internal services.

    Cloud metadata ranges are *always* blocked. Private/loopback ranges are blocked unless
    OTFLENS_ALLOW_PRIVATE_ENDPOINTS=true or the host is in OTFLENS_ENDPOINT_ALLOWLIST.
    """
    settings = get_settings()
    parsed = urlparse(url)
    if parsed.scheme not in allow_schemes:
        raise SsrfBlocked(
            f"{purpose} URL scheme '{parsed.scheme}' is not allowed", hint=f"Use one of: {', '.join(allow_schemes)}"
        )
    host = parsed.hostname
    if not host:
        raise ValidationFailed(f"{purpose} URL has no host")
    allowlisted = host.lower() in {h.lower() for h in settings.endpoint_allowlist}
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValidationFailed(f"{purpose} host '{host}' cannot be resolved", hint="Check the endpoint spelling and DNS.") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if any(ip in net for net in _BLOCKED_ALWAYS):
            raise SsrfBlocked(f"{purpose} host resolves to a blocked address range ({ip})")
        if _is_private(ip) and not (allowlisted or settings.allow_private_endpoints):
            raise SsrfBlocked(
                f"{purpose} host '{host}' resolves to a private address",
                hint="Add the host to OTFLENS_ENDPOINT_ALLOWLIST or set OTFLENS_ALLOW_PRIVATE_ENDPOINTS=true for trusted networks.",
            )
    return url
