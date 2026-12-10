"""Field-level encryption for credentials stored in the local SQLite file.

The key comes from ``TOKEN_ENCRYPTION_KEY`` (falling back to the existing
``CLONE_TOKEN_KEY``), so backups of the SQLite database do not expose Telegram
sessions, API hashes, bot tokens or third-party API keys on their own.

AES-SIV is used because it is deterministic: equal plaintexts produce equal
ciphertexts, which keeps the ``ads_tokens.token`` UNIQUE constraint and token
lookups working. All values are prefixed with ``enc:v1:``; unprefixed values
are treated as legacy plaintext and are encrypted on the next startup.
"""

from __future__ import annotations

import base64
import hashlib
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESSIV

PREFIX = "enc:v1:"
_ASSOCIATED_DATA = [b"adstg-sqlite-v1"]


class SecretBox:
    """Deterministic authenticated encryption for short credential strings."""

    def __init__(self, key: str, fallback_key: str = "") -> None:
        material = str(key or "").encode("utf-8")
        if not material:
            raise ValueError("encryption key is empty")
        self._primary = self._derive(material)
        fallback = str(fallback_key or "").encode("utf-8")
        self._fallback = (
            self._derive(fallback) if fallback and fallback != material else None
        )

    @staticmethod
    def _derive(material: bytes) -> AESSIV:
        derived = hashlib.sha256(b"adstg-sqlite-secret\0" + material).digest()
        return AESSIV(derived)

    @classmethod
    def from_settings(cls, settings: Any) -> SecretBox | None:
        token_key = settings.token_encryption_key.get_secret_value().strip()
        clone_key = settings.clone_token_key.get_secret_value().strip()
        key = token_key or clone_key
        if not key:
            return None
        # Data encrypted before TOKEN_ENCRYPTION_KEY was introduced used
        # CLONE_TOKEN_KEY; keep it readable after the new key is configured.
        return cls(key, fallback_key=clone_key if token_key else "")

    def encrypt(self, value: str) -> str:
        if not value or value.startswith(PREFIX):
            return value
        encrypted = self._primary.encrypt(value.encode("utf-8"), _ASSOCIATED_DATA)
        return PREFIX + base64.urlsafe_b64encode(encrypted).decode("ascii")

    def decrypt(self, value: str) -> str:
        if not value or not value.startswith(PREFIX):
            return value
        raw = base64.urlsafe_b64decode(value[len(PREFIX) :].encode("ascii"))
        try:
            return self._primary.decrypt(raw, _ASSOCIATED_DATA).decode("utf-8")
        except InvalidTag:
            if self._fallback is None:
                raise
            return self._fallback.decrypt(raw, _ASSOCIATED_DATA).decode("utf-8")
