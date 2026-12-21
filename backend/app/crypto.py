from __future__ import annotations

import hashlib
import os
from pathlib import Path
from uuid import uuid4

from cryptography.fernet import Fernet

from app.config import get_settings

ENCRYPTION_ALG = "fernet-aes128-cbc-hmac"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_or_create_fernet() -> Fernet:
    """
    Load the symmetric encryption key from FILE_ENCRYPTION_KEY or STORAGE_KEY_FILE.

    In local dev mode, if neither exists, a fresh Fernet key is generated and
    persisted to STORAGE_KEY_FILE (gitignored) with restricted permissions.
    """
    settings = get_settings()
    settings.ensure_storage_dirs()

    env_key = settings.file_encryption_key.strip()
    if env_key:
        return Fernet(env_key.encode("utf-8"))

    key_path = settings.storage_key_path
    if key_path.exists():
        raw_key = key_path.read_bytes().strip()
        return Fernet(raw_key)

    new_key = Fernet.generate_key()
    key_path.write_bytes(new_key)
    try:
        os.chmod(key_path, 0o600)
    except OSError:
        # Windows ACLs handle user-scoped permissions differently; ignore chmod failures.
        pass
    return Fernet(new_key)


def encrypt_bytes(plaintext: bytes, fernet: Fernet | None = None) -> bytes:
    cipher = fernet or load_or_create_fernet()
    return cipher.encrypt(plaintext)


def decrypt_bytes(ciphertext: bytes, fernet: Fernet | None = None) -> bytes:
    cipher = fernet or load_or_create_fernet()
    return cipher.decrypt(ciphertext)


def store_encrypted_blob(plaintext: bytes, matter_code: str) -> tuple[str, str, int]:
    """
    Encrypt bytes and write to an opaque server-generated path under ENCRYPTED_FILES_DIR.

    Returns (storage_relpath, sha256_hash, plaintext_size_bytes).
    User-supplied filenames are never used on disk to prevent path traversal or leakage.
    """
    settings = get_settings()
    settings.ensure_storage_dirs()

    safe_bucket = "".join(ch for ch in matter_code.lower() if ch.isalnum() or ch in ("-", "_")) or "case"
    relpath = f"{safe_bucket}/{uuid4().hex}.enc"
    target_path = (settings.encrypted_files_path / relpath).resolve()

    if not str(target_path).startswith(str(settings.encrypted_files_path.resolve())):
        raise ValueError("Resolved storage path escapes encrypted storage root.")

    target_path.parent.mkdir(parents=True, exist_ok=True)
    digest = sha256_bytes(plaintext)
    ciphertext = encrypt_bytes(plaintext)
    target_path.write_bytes(ciphertext)
    return relpath, digest, len(plaintext)


def read_encrypted_blob(storage_relpath: str) -> bytes:
    """Decrypt and return an encrypted blob stored under ENCRYPTED_FILES_DIR."""
    settings = get_settings()
    root = settings.encrypted_files_path.resolve()
    target_path = (root / storage_relpath).resolve()
    if not str(target_path).startswith(str(root)):
        raise ValueError("Invalid storage path.")
    if not target_path.exists():
        raise FileNotFoundError("Stored source file is unavailable.")
    return decrypt_bytes(target_path.read_bytes())
