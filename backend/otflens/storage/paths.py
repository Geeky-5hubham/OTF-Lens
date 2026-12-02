"""URI parsing, normalisation and authorisation. This is the single choke point for path safety."""

from __future__ import annotations

import os
import re
from urllib.parse import unquote

from otflens.errors import PathNotAuthorized, ValidationFailed

_S3_SCHEMES = {"s3", "s3a", "s3n"}
_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_WIN_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")


def split_uri(uri: str) -> tuple[str, str, str]:
    """Return (scheme, bucket, key). Local paths -> ('file', '', '/abs/path')."""
    if _WIN_DRIVE.match(uri):
        return "file", "", uri.replace("\\", "/")
    if "://" not in uri:
        return "file", "", uri
    scheme, rest = uri.split("://", 1)
    scheme = scheme.lower()
    if scheme in _S3_SCHEMES:
        scheme = "s3"
    if scheme == "file":
        return "file", "", rest if (rest.startswith("/") or _WIN_DRIVE.match(rest)) else "/" + rest
    bucket, _, key = rest.partition("/")
    return scheme, bucket, key


def normalize_uri(uri: str, *, local_roots: list[str] | None = None) -> str:
    """Canonical form; rejects traversal, control characters and encoded dot segments."""
    if not uri or _CTRL.search(uri):
        raise ValidationFailed("Invalid storage path")
    decoded = unquote(unquote(uri))  # defeat single and double percent-encoding tricks
    if _CTRL.search(decoded):
        raise PathNotAuthorized("Path contains forbidden characters")
    scheme, bucket, key = split_uri(uri)
    _, _, dec_key = split_uri(decoded)
    for k in (key, dec_key):
        if any(s == ".." for s in k.replace("\\", "/").split("/")):
            raise PathNotAuthorized("Path traversal is not allowed")
    if scheme == "file":
        return local_to_uri(local_path_from_uri(uri))
    if "\\" in decoded:
        raise PathNotAuthorized("Path contains forbidden characters")
    if not bucket:
        raise ValidationFailed("Storage URI has no bucket/container")
    return f"{scheme}://{bucket}/{key}" if key else f"{scheme}://{bucket}"


def local_to_uri(abs_path: str) -> str:
    posix = os.path.realpath(abs_path).replace("\\", "/")
    return "file://" + (posix if posix.startswith("/") else "/" + posix)


def local_path_from_uri(uri: str) -> str:
    _, _, key = split_uri(uri)
    if _WIN_DRIVE.match(key.lstrip("/")):
        key = key.lstrip("/")
    return os.path.realpath(key)


def prefix_contains(prefix: str, uri: str) -> bool:
    """True when ``uri`` equals ``prefix`` or is strictly beneath it (segment boundary aware)."""
    p = prefix.rstrip("/")
    u = uri.rstrip("/")
    if os.name == "nt" and prefix.startswith("file://"):
        p, u = p.lower(), u.lower()
    return u == p or u.startswith(p + "/")


def authorize(uri: str, allowed_prefixes: list[str]) -> str:
    """Normalise ``uri`` and require it to live under one of ``allowed_prefixes``."""
    norm = normalize_uri(uri)
    for pre in allowed_prefixes:
        try:
            npre = normalize_uri(pre)
        except Exception:  # noqa: BLE001 - malformed configured prefix never authorises anything
            continue
        if prefix_contains(npre, norm):
            return norm
    raise PathNotAuthorized(
        "Path is outside the authorised storage locations of this table",
        hint="Only the table location and locations referenced by its metadata can be read.",
    )


def join_uri(base: str, *parts: str) -> str:
    return "/".join([base.rstrip("/"), *[p.strip("/") for p in parts if p]])


def basename(uri: str) -> str:
    return uri.rstrip("/").rsplit("/", 1)[-1]


def parent(uri: str) -> str:
    return uri.rstrip("/").rsplit("/", 1)[0]
