"""Validation shared by ad creation and ad delivery."""

import os
import re
from ipaddress import ip_address
from urllib.parse import urlsplit

from flask import current_app, has_app_context


def valid_destination_url(value):
    if not isinstance(value, str) or not value or "\\" in value or any(c.isspace() or ord(c) < 32 for c in value):
        return False
    try:
        parsed = urlsplit(value)
        return parsed.scheme.lower() in {"http", "https"} and bool(parsed.hostname)
    except ValueError:
        return False


_DOMAIN = re.compile(
    r"(?=.{1,253}$)(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}"
)
_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")


def normalize_destination_url(value):
    """Add HTTPS to a bare domain, then keep the existing URL validator in force."""
    if not isinstance(value, str) or not value or "\\" in value or any(
        char.isspace() or ord(char) < 32 for char in value
    ):
        return None
    has_scheme = bool(_SCHEME.match(value))
    if has_scheme and not value.lower().startswith(("http://", "https://")):
        return None
    if not has_scheme and value.startswith(("/", ".")):
        return None
    normalized = value if has_scheme else f"https://{value}"
    if not valid_destination_url(normalized):
        return None
    try:
        parsed = urlsplit(normalized)
        if parsed.username is not None or parsed.password is not None or "%" in parsed.netloc:
            return None
        parsed.port  # Reject malformed ports even when the host parses.
        if parsed.netloc.endswith(":"):
            return None
        host = parsed.hostname or ""
        if not _DOMAIN.fullmatch(host):
            if not has_scheme:
                return None
            try:
                ip_address(host)
            except ValueError:
                return None
    except ValueError:
        return None
    return normalized


def valid_media_url(value):
    if not isinstance(value, str) or not value or "\\" in value or any(c.isspace() or ord(c) < 32 for c in value):
        return False
    cloud_name = (
        current_app.config.get("CLOUDINARY_CLOUD_NAME") if has_app_context() else None
    ) or os.getenv("CLOUDINARY_CLOUD_NAME")
    if not cloud_name:
        return False
    try:
        parsed = urlsplit(value)
        return (
            parsed.scheme == "https"
            and parsed.hostname == "res.cloudinary.com"
            and parsed.username is None
            and parsed.password is None
            and parsed.port in (None, 443)
            and parsed.path.startswith(f"/{cloud_name}/")
        )
    except ValueError:
        return False


def safe_destination_url(value):
    return value if valid_destination_url(value) else "#"


def safe_media_url(value):
    return value if valid_media_url(value) else None
