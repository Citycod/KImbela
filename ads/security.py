"""Validation shared by ad creation and ad delivery."""

import os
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
