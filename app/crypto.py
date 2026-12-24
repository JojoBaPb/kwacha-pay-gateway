"""
Protecting personal data at rest (Zambia Data Protection Act 2021: security safeguards).

- encrypt()/decrypt(): Fernet (AES-128-CBC + HMAC). MultiFernet lets us ROTATE keys:
  new data is encrypted with the first key, old data can still be read with older keys.
- fingerprint(): a keyed hash (HMAC-SHA256) so we can find "all payments from this phone"
  without decrypting every row. Same input -> same fingerprint, but it can't be reversed.
"""

import hashlib
import hmac

from cryptography.fernet import Fernet, MultiFernet

from app.config import settings


def _cipher() -> MultiFernet:
    return MultiFernet([Fernet(key.encode()) for key in settings.data_encryption_keys])


def encrypt(plain: str) -> str:
    return _cipher().encrypt(plain.encode()).decode()


def decrypt(token: str) -> str:
    return _cipher().decrypt(token.encode()).decode()


def fingerprint(plain: str) -> str:
    key = f"pii:{settings.secret_pepper}".encode()
    return hmac.new(key, plain.encode(), hashlib.sha256).hexdigest()


def new_key() -> str:
    """For operators: python -c "from app.crypto import new_key; print(new_key())" """
    return Fernet.generate_key().decode()
