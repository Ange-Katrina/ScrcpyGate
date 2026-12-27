"""Encryption helpers for ALAS credentials stored in SQLite."""

from __future__ import annotations

import base64
import binascii
import os
import re
import secrets
import stat
import sqlite3
from contextlib import closing
from pathlib import Path

from .config import env_str
from .config_defaults import DEFAULTS

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


PUSH_PREFIX = "p1:"
PUSH_AAD = b"scrcpygate:push-config:v1"
TOKEN_KEY_ENV = "ALAS_TOKEN_ENCRYPTION_KEY"
TOKEN_PREVIOUS_KEY_ENV = "ALAS_TOKEN_ENCRYPTION_KEY_PREVIOUS"
TOKEN_KEY_FILE_ENV = "ALAS_TOKEN_ENCRYPTION_KEY_FILE"
TOKEN_KEY_FILE_NAME = ".alas-token-encryption-key"


class AlasTokenError(ValueError):
    """Raised when an ALAS password cannot be safely encrypted or decrypted."""


def _decode_urlsafe_base64(value: str) -> bytes:
    """Decode canonical URL-safe Base64 without silently discarding invalid bytes."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", value):
        raise ValueError("invalid base64")
    unpadded = value.rstrip("=")
    padding = len(value) - len(unpadded)
    if len(unpadded) % 4 == 1:
        raise ValueError("invalid base64")
    expected_padding = (-len(unpadded)) % 4
    if padding not in (0, expected_padding):
        raise ValueError("invalid base64")
    padded = unpadded + "=" * expected_padding
    decoded = base64.b64decode(padded.encode("ascii"), altchars=b"-_", validate=True)
    if base64.urlsafe_b64encode(decoded).decode("ascii").rstrip("=") != unpadded:
        raise ValueError("invalid base64")
    return decoded


def _decode_key(raw: str, name: str) -> bytes:
    value = str(raw or "").strip()
    if not value:
        raise AlasTokenError(f"{name} is not configured")
    try:
        if len(value) == 64 and all(char in "0123456789abcdefABCDEF" for char in value):
            key = bytes.fromhex(value)
        else:
            key = _decode_urlsafe_base64(value)
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise AlasTokenError(f"{name} is invalid") from exc
    if len(key) != 32:
        raise AlasTokenError(f"{name} must decode to 32 bytes")
    return key


def _token_key_file_path() -> Path:
    """Return the server-side key path used when no key env value is injected."""
    configured = os.environ.get(TOKEN_KEY_FILE_ENV, "").strip()
    if configured:
        return Path(configured).expanduser()
    data_dir = env_str("WEB_SCRCPY_DATA_DIR", DEFAULTS["WEB_SCRCPY_DATA_DIR"]) or DEFAULTS["WEB_SCRCPY_DATA_DIR"]
    return Path(data_dir).expanduser() / TOKEN_KEY_FILE_NAME


def _read_provisioned_key() -> str:
    """Read a bounded, regular key file without accepting symlinked secrets."""
    path = _token_key_file_path()
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return ""
    except OSError as exc:
        raise AlasTokenError(f"{TOKEN_KEY_ENV} file is unavailable") from exc
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
        raise AlasTokenError(f"{TOKEN_KEY_ENV} file is invalid")
    try:
        with path.open("r", encoding="ascii") as handle:
            value = handle.read(4097)
    except (OSError, UnicodeError) as exc:
        raise AlasTokenError(f"{TOKEN_KEY_ENV} file is unavailable") from exc
    if len(value) > 4096:
        raise AlasTokenError(f"{TOKEN_KEY_ENV} file is invalid")
    return value.strip()


def _current_key_raw() -> str:
    """Resolve the current key, preferring explicit process injection."""
    injected = os.environ.get(TOKEN_KEY_ENV, "")
    if injected.strip():
        return injected
    return _read_provisioned_key()


def _key_candidates() -> list[tuple[str, bytes]]:
    current = _current_key_raw()
    previous = os.environ.get(TOKEN_PREVIOUS_KEY_ENV, "")
    candidates = []
    if current.strip():
        candidates.append((TOKEN_KEY_ENV, _decode_key(current, TOKEN_KEY_ENV)))
    if previous.strip():
        candidates.append((TOKEN_PREVIOUS_KEY_ENV, _decode_key(previous, TOKEN_PREVIOUS_KEY_ENV)))
    return candidates


def injected_key_present() -> bool:
    """Whether the key arrives through the process environment."""
    return bool(os.environ.get(TOKEN_KEY_ENV, "").strip())


def _restrict_key_file(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError as exc:
        raise AlasTokenError(f"{TOKEN_KEY_ENV} file permissions could not be restricted") from exc


def _check_database_before_key_creation() -> None:
    database = Path(
        env_str("WEB_SCRCPY_DATA_DIR", DEFAULTS["WEB_SCRCPY_DATA_DIR"])
        or DEFAULTS["WEB_SCRCPY_DATA_DIR"]
    ) / "webscrcpy.db"
    if database.is_symlink():
        raise AlasTokenError("database must not be a symlink during key provisioning")
    if not database.exists():
        return
    try:
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            rows = dict(conn.execute(
                "SELECT key,value FROM settings WHERE key IN ('alas_password','push_onepush_config')"
            ).fetchall())
    except sqlite3.Error as exc:
        raise AlasTokenError("database cannot be checked; no key was created") from exc
    if str(rows.get("push_onepush_config") or "").startswith(PUSH_PREFIX):
        raise AlasTokenError("encrypted push configuration exists; restore its matching key before provisioning")
    if str(rows.get("alas_password") or "").startswith("a1:"):
        raise AlasTokenError("encrypted ALAS password exists; restore its matching key before provisioning")


def provision_key_file() -> dict[str, object]:
    """Create the server-side key file once.

    Returns a redacted summary (never the key). An existing path is reused when
    it already holds a valid key, and rejected when it is a symlink, not a
    regular file, or holds an invalid key — provisioning never silently
    replaces a broken key, because the old one may still decrypt stored tokens.
    """
    path = _token_key_file_path()
    if path.is_symlink():
        raise AlasTokenError(f"{TOKEN_KEY_ENV} file must not be a symlink")
    if path.exists():
        if not path.is_file():
            raise AlasTokenError(f"{TOKEN_KEY_ENV} path is not a regular file")
        try:
            existing = path.read_text(encoding="ascii", errors="replace").strip()
            _decode_key(existing, TOKEN_KEY_ENV)
        except (OSError, UnicodeError) as exc:
            raise AlasTokenError(f"{TOKEN_KEY_ENV} file is unreadable") from exc
        except AlasTokenError as exc:
            raise AlasTokenError(
                f"{TOKEN_KEY_ENV} file is invalid; restore a valid matching key from backup"
            ) from exc
        _restrict_key_file(path)
        return {"ok": True, "action": "reused", "path": str(path), "source": "file"}

    _check_database_before_key_creation()
    path.parent.mkdir(parents=True, exist_ok=True)
    value = secrets.token_hex(32)
    temp_path = path.parent / f"{path.name}.{secrets.token_hex(4)}.tmp"
    descriptor = os.open(temp_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="ascii") as handle:
            handle.write(value + "\n")
        # Publish without replacing a key another process has just created.
        os.link(temp_path, path)
        temp_path.unlink()
    except OSError as exc:
        temp_path.unlink(missing_ok=True)
        raise AlasTokenError("key file could not be created without replacing existing state") from exc
    except BaseException:
        try:
            temp_path.unlink()
        except OSError:
            pass
        raise
    _restrict_key_file(path)
    return {"ok": True, "action": "created", "path": str(path), "source": "file"}


def key_is_valid(name: str = TOKEN_KEY_ENV) -> bool:
    """Return whether an injected or provisioned key decodes to 32 bytes."""
    try:
        raw = _current_key_raw() if name == TOKEN_KEY_ENV else os.environ.get(name, "")
    except AlasTokenError:
        return False
    if not raw.strip():
        return False
    try:
        _decode_key(raw, name)
    except AlasTokenError:
        return False
    return True


def encrypt_push_config(value: str) -> str:
    candidates = _key_candidates()
    if not candidates or candidates[0][0] != TOKEN_KEY_ENV:
        raise AlasTokenError(f"{TOKEN_KEY_ENV} is not configured")
    nonce = secrets.token_bytes(12)
    ciphertext = AESGCM(candidates[0][1]).encrypt(nonce, value.encode("utf-8"), PUSH_AAD)
    return PUSH_PREFIX + base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii").rstrip("=")


def decrypt_push_config(value: str) -> str:
    raw = str(value or "")
    if not raw.startswith(PUSH_PREFIX):
        raise AlasTokenError("push configuration ciphertext is invalid")
    try:
        payload = _decode_urlsafe_base64(raw[len(PUSH_PREFIX):])
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise AlasTokenError("push configuration ciphertext is invalid") from exc
    if len(payload) <= 12:
        raise AlasTokenError("push configuration ciphertext is invalid")
    for _name, key in _key_candidates():
        try:
            return AESGCM(key).decrypt(payload[:12], payload[12:], PUSH_AAD).decode("utf-8")
        except (ValueError, UnicodeError):
            continue
    raise AlasTokenError("push configuration ciphertext cannot be authenticated")
