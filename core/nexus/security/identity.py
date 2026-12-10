"""Device identity: an Ed25519 signing key per device (via the `cryptography` library).

node_id = first 128 bits of SHA-256(raw public key), hex. Keys are stored as PKCS#8,
encrypted with a passphrase when one is supplied (BestAvailableEncryption), and written
with 0600 permissions. On Android the equivalent key lives in the Android Keystore
(see docs/ANDROID_SETUP.md); this module is the desktop/edge implementation.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey


def node_id_from_public_key(pub_hex: str) -> str:
    return hashlib.sha256(bytes.fromhex(pub_hex)).hexdigest()[:32]


def verify_signature(pub_hex: str, message: bytes, sig_hex: str) -> bool:
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(pub_hex)).verify(bytes.fromhex(sig_hex), message)
        return True
    except (InvalidSignature, ValueError):
        return False


def fingerprint(pub_hex: str) -> str:
    """Human-comparable fingerprint for out-of-band (QR / read-aloud) verification."""
    h = hashlib.sha256(b"nexus-fp" + bytes.fromhex(pub_hex)).hexdigest()[:20].upper()
    return "-".join(h[i:i + 4] for i in range(0, 20, 4))


class Identity:
    def __init__(self, private_key: Ed25519PrivateKey):
        self._sk = private_key
        raw = private_key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        self.public_key_hex = raw.hex()
        self.node_id = node_id_from_public_key(self.public_key_hex)

    @classmethod
    def generate(cls) -> "Identity":
        return cls(Ed25519PrivateKey.generate())

    def sign(self, message: bytes) -> bytes:
        return self._sk.sign(message)

    @property
    def fingerprint(self) -> str:
        return fingerprint(self.public_key_hex)

    # ---- persistence ------------------------------------------------------
    def save(self, path: str | Path, passphrase: bytes | None = None) -> None:
        enc = serialization.BestAvailableEncryption(passphrase) if passphrase else serialization.NoEncryption()
        pem = self._sk.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, enc)
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(pem)

    @classmethod
    def load(cls, path: str | Path, passphrase: bytes | None = None) -> "Identity":
        sk = serialization.load_pem_private_key(Path(path).read_bytes(), password=passphrase)
        if not isinstance(sk, Ed25519PrivateKey):
            raise ValueError("not an Ed25519 key")
        return cls(sk)

    @classmethod
    def load_or_create(cls, path: str | Path, passphrase: bytes | None = None) -> "Identity":
        p = Path(path)
        if p.exists():
            return cls.load(p, passphrase)
        ident = cls.generate()
        ident.save(p, passphrase)
        return ident
