from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import List


class User:
    """Base user with an upgradeable PBKDF2 password hash."""

    HASH_ROUNDS = 310_000

    def __init__(self, user_id: str, username: str, password: str, is_hashed: bool = False):
        self.user_id = user_id
        self.username = username
        self.__password_hash = password if is_hashed else self._hash_password(password)

    @classmethod
    def _hash_password(cls, plain_text: str) -> str:
        salt = secrets.token_hex(16)
        digest = hashlib.pbkdf2_hmac(
            "sha256", plain_text.encode("utf-8"), bytes.fromhex(salt), cls.HASH_ROUNDS
        ).hex()
        return f"pbkdf2_sha256${cls.HASH_ROUNDS}${salt}${digest}"

    @property
    def password_hash(self) -> str:
        return self.__password_hash

    def verify_password(self, plain_text: str) -> bool:
        if self.__password_hash.startswith("pbkdf2_sha256$"):
            try:
                algorithm, rounds, salt, expected = self.__password_hash.split("$", 3)
                if algorithm != "pbkdf2_sha256":
                    return False
                digest = hashlib.pbkdf2_hmac(
                    "sha256", plain_text.encode("utf-8"), bytes.fromhex(salt), int(rounds)
                ).hex()
                return hmac.compare_digest(digest, expected)
            except (ValueError, TypeError):
                return False
        legacy = hashlib.sha256(plain_text.encode("utf-8")).hexdigest()
        return hmac.compare_digest(self.__password_hash, legacy)

    def replace_password_hash(self, plain_text: str) -> None:
        self.__password_hash = self._hash_password(plain_text)

    def get_allowed_pages(self) -> List[str]:
        return ["Point of sale", "Stock lookup"]

    def get_discount_cap(self) -> float:
        return 0.05


class Pharmacist(User):
    def get_allowed_pages(self) -> List[str]:
        return ["Point of sale", "Stock lookup", "Customer returns", "Shift report"]


class Admin(User):
    def get_allowed_pages(self) -> List[str]:
        return [
            "Point of sale",
            "Stock lookup",
            "Inventory",
            "Procurement",
            "Returns",
            "Compliance reports",
            "Analytics",
            "Shift report",
        ]

    def get_discount_cap(self) -> float:
        return 0.25
