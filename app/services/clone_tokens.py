from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken


class CloneTokenCipher:
    """Encrypt clone bot tokens at rest with a Fernet key derived from settings."""

    def __init__(self, secret: str) -> None:
        self._enabled = bool(secret.strip())
        raw = hashlib.sha256(secret.encode("utf-8")).digest() if self._enabled else b""
        self._fernet = (
            Fernet(base64.urlsafe_b64encode(raw)) if self._enabled else None
        )

    @property
    def enabled(self) -> bool:
        return self._enabled

    def encrypt(self, token: str) -> str:
        if self._fernet is None:
            raise ValueError("CLONE_TOKEN_KEY 未配置，克隆功能不可用")
        return self._fernet.encrypt(token.encode("utf-8")).decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        if self._fernet is None:
            raise ValueError("CLONE_TOKEN_KEY 未配置，克隆功能不可用")
        try:
            return self._fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
        except InvalidToken as exc:
            raise ValueError("克隆 token 解密失败，请重新输入 token") from exc

    @staticmethod
    def fingerprint(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()
