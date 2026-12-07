"""Encryption of broker credentials at rest (Fernet / AES-128-CBC + HMAC).

Set BROKER_ENCRYPTION_KEY to a Fernet key in production
(`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`).
In development a key is derived from DJANGO_SECRET_KEY. Changing the key makes stored
credentials unreadable; users then reconnect.
"""

import base64
import hashlib
import json

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings


def _fernet() -> Fernet:
    key = settings.BROKER_ENCRYPTION_KEY
    if not key:
        key = base64.urlsafe_b64encode(hashlib.sha256(("broker-credentials:" + settings.SECRET_KEY).encode()).digest()).decode()
    return Fernet(key.encode() if isinstance(key, str) else key)


def encrypt(data: dict) -> str:
    return _fernet().encrypt(json.dumps(data).encode()).decode()


def decrypt(token: str) -> dict:
    if not token:
        return {}
    try:
        return json.loads(_fernet().decrypt(token.encode()))
    except (InvalidToken, ValueError):
        return {}
