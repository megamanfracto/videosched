"""Encrypts secrets (YouTube refresh tokens) before they touch the database."""
import base64
import hashlib

from cryptography.fernet import Fernet
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


def _fernet():
    key = settings.FERNET_KEY
    if not key:
        raise ImproperlyConfigured("FERNET_KEY is not set - see .env.example for how to generate one.")
    try:
        return Fernet(key.encode())
    except ValueError:
        # Not a ready-made Fernet key (for example a random string made by a hosting dashboard):
        # turn it into one. The same string always gives the same key.
        return Fernet(base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()))


def encrypt(text: str) -> str:
    return _fernet().encrypt(text.encode()).decode()


def decrypt(token: str) -> str:
    return _fernet().decrypt(token.encode()).decode()
