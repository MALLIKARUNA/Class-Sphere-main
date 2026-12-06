"""
Application-Layer AES-256-GCM Encryption for Biometric Facial Embeddings.
Protects stored 512-dim ArcFace vectors at rest and binds each ciphertext to its
(institution_id, student_id, model_name) context via Authenticated Associated Data (AAD).
"""
import base64
import os
from threading import Lock
from typing import Tuple
from uuid import UUID

import numpy as np
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import BASE_DIR, settings

_KEY_LOCK = Lock()
_CACHED_KEY: bytes | None = None
_DEV_KEY_FILENAME = os.path.join(BASE_DIR, ".keys", "biometric_aes256.key")


def _parse_configured_key(raw: str) -> bytes:
    cleaned = raw.strip()
    if len(cleaned) == 64:
        try:
            key = bytes.fromhex(cleaned)
            if len(key) == 32:
                return key
        except ValueError:
            pass
    try:
        key = base64.urlsafe_b64decode(cleaned + "=" * (-len(cleaned) % 4))
        if len(key) == 32:
            return key
    except Exception:
        pass
    raise RuntimeError("BIOMETRIC_ENCRYPTION_KEY must be a 32-byte base64 or 64-char hex string.")


def _get_encryption_key() -> bytes:
    global _CACHED_KEY
    if _CACHED_KEY is not None:
        return _CACHED_KEY

    with _KEY_LOCK:
        if _CACHED_KEY is not None:
            return _CACHED_KEY

        if settings.BIOMETRIC_ENCRYPTION_KEY:
            _CACHED_KEY = _parse_configured_key(settings.BIOMETRIC_ENCRYPTION_KEY)
            return _CACHED_KEY

        if settings.ENVIRONMENT == "production":
            raise RuntimeError("BIOMETRIC_ENCRYPTION_KEY must be configured in production!")

        if os.path.exists(_DEV_KEY_FILENAME):
            with open(_DEV_KEY_FILENAME, "r", encoding="utf-8") as f:
                _CACHED_KEY = _parse_configured_key(f.read())
                return _CACHED_KEY

        os.makedirs(os.path.dirname(_DEV_KEY_FILENAME), exist_ok=True)
        dev_key = AESGCM.generate_key(bit_length=256)
        with open(_DEV_KEY_FILENAME, "w", encoding="utf-8") as f:
            f.write(dev_key.hex())
        _CACHED_KEY = dev_key
        return _CACHED_KEY


def _build_aad(institution_id: UUID, student_id: UUID, model_name: str) -> bytes:
    return f"{institution_id}|{student_id}|{model_name}".encode("utf-8")


def encrypt_embedding(
    embedding: np.ndarray,
    *,
    institution_id: UUID,
    student_id: UUID,
    model_name: str,
) -> Tuple[bytes, bytes, str]:
    """
    Encrypts a 512-dimensional float32 facial embedding using AES-256-GCM.
    Returns (ciphertext, nonce_12_bytes, encryption_key_id).
    """
    vec = np.asarray(embedding, dtype=np.float32).reshape(-1)
    if vec.shape != (512,) or not np.all(np.isfinite(vec)):
        raise ValueError("Embedding must be a finite 512-dimensional float32 vector.")

    nonce = os.urandom(12)
    aad = _build_aad(institution_id, student_id, model_name)
    ciphertext = AESGCM(_get_encryption_key()).encrypt(nonce, vec.tobytes(), aad)
    return ciphertext, nonce, settings.BIOMETRIC_ENCRYPTION_KEY_ID


def decrypt_embedding(
    ciphertext: bytes,
    nonce: bytes,
    *,
    institution_id: UUID,
    student_id: UUID,
    model_name: str,
) -> np.ndarray:
    """Decrypts and verifies an AES-256-GCM protected 512-dimensional embedding."""
    if len(nonce) != 12:
        raise ValueError("Encryption nonce must be 12 bytes.")
    aad = _build_aad(institution_id, student_id, model_name)
    plaintext = AESGCM(_get_encryption_key()).decrypt(nonce, ciphertext, aad)
    vec = np.frombuffer(plaintext, dtype=np.float32).copy()
    if vec.shape != (512,):
        raise ValueError("Decrypted embedding payload has invalid shape.")
    return vec
