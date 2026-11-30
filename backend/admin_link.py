import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import bcrypt

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ADMIN_LINK_PATH = (
    PROJECT_ROOT / "movie_project" / "data" / "user_added" / "admin_link.json"
)
_ADMIN_LINK_LOCK = threading.Lock()


def _strip_env_quotes(value):
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1].strip()
    return value


class PasswordRateLimiter:
    """In-memory password-attempt limiter for a 15-minute window."""

    def __init__(self, limit=5, window=900):
        self.limit = limit
        self.window = window
        self._hits = {}
        self._lock = threading.Lock()

    def allow(self, key):
        now = time.monotonic()
        with self._lock:
            hits = [
                timestamp
                for timestamp in self._hits.get(key, [])
                if now - timestamp < self.window
            ]
            if len(hits) >= self.limit:
                self._hits[key] = hits
                return False
            hits.append(now)
            self._hits[key] = hits
            if len(self._hits) > 5000:
                cutoff = now - self.window
                self._hits = {
                    item_key: values
                    for item_key, values in self._hits.items()
                    if values and values[-1] > cutoff
                }
            return True


def verify_admin_password(password):
    if not isinstance(password, str):
        return False

    password_hash = _strip_env_quotes(os.getenv("ADMIN_LINK_PASSWORD_HASH", ""))
    if password_hash:
        try:
            encoded_hash = password_hash.encode("utf-8")
            if not encoded_hash.startswith((b"$2a$", b"$2b$", b"$2y$")):
                return False
            return bcrypt.checkpw(password.encode("utf-8"), encoded_hash)
        except (TypeError, ValueError):
            return False

    plain_password = _strip_env_quotes(os.getenv("ADMIN_LINK_PASSWORD", ""))
    if not plain_password:
        return False
    hashed_password = bcrypt.hashpw(
        plain_password.encode("utf-8"),
        bcrypt.gensalt(),
    )
    return bcrypt.checkpw(password.encode("utf-8"), hashed_password)


def validate_admin_link_url(url):
    if not isinstance(url, str):
        raise ValueError("Base URL must be text.")
    url = url.strip()
    if not url:
        return ""
    if len(url) > 500:
        raise ValueError("Base URL must be 500 characters or fewer.")
    if any(character.isspace() or ord(character) < 32 for character in url):
        raise ValueError("Base URL must be a valid HTTP or HTTPS URL.")
    try:
        parsed = urlsplit(url)
    except ValueError as error:
        raise ValueError("Base URL must be a valid HTTP or HTTPS URL.") from error
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.hostname is None:
        raise ValueError("Base URL must start with http:// or https://.")
    return url


def resolve_admin_link_path():
    configured = _strip_env_quotes(os.getenv("ADMIN_LINK_PATH", "")).strip()
    if configured:
        path = Path(configured).expanduser()
        return path if path.is_absolute() else PROJECT_ROOT / path
    return DEFAULT_ADMIN_LINK_PATH


def load_admin_link(path=None):
    link_path = Path(path) if path is not None else resolve_admin_link_path()
    with _ADMIN_LINK_LOCK:
        try:
            with link_path.open("r", encoding="utf-8") as file:
                data = json.load(file)
            if not isinstance(data, dict):
                return {"url": "", "updated_at": None}
            return {
                "url": data.get("url", "") if isinstance(data.get("url", ""), str) else "",
                "updated_at": data.get("updated_at"),
            }
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return {"url": "", "updated_at": None}


def save_admin_link(url, path=None):
    cleaned_url = validate_admin_link_url(url)
    link_path = Path(path) if path is not None else resolve_admin_link_path()
    record = {
        "url": cleaned_url,
        "updated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    with _ADMIN_LINK_LOCK:
        link_path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = link_path.with_name(f".{link_path.name}.{threading.get_ident()}.tmp")
        try:
            with temporary_path.open("w", encoding="utf-8") as file:
                json.dump(record, file, ensure_ascii=False)
            os.replace(str(temporary_path), str(link_path))
        finally:
            if temporary_path.exists():
                temporary_path.unlink()
    return record