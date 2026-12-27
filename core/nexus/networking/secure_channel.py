"""Authenticated, encrypted point-to-point link over any reliable byte stream.

Handshake (SIGMA-style, built only from vetted primitives in `cryptography`):

    I -> R : HELLO_I  {node_id, public_key, group_id, eph_x25519, nonce, cert?, caps}
    R -> I : HELLO_R  {...}
    T       = SHA-256( canonical(HELLO_I) || canonical(HELLO_R) )
    I -> R : AUTH {sig = Ed25519_I("nexus-auth-v1|I|" || T)}
    R -> I : AUTH {sig = Ed25519_R("nexus-auth-v1|R|" || T)}
    keys    = HKDF-SHA256(X25519(eph_I, eph_R), salt=T, info="nexus-link-v1") -> k_i2r || k_r2i

After the handshake every frame is ChaCha20-Poly1305 encrypted with a per-direction
64-bit counter nonce; a replayed, reordered or modified frame fails authentication and
closes the link. Each side checks that the peer's public key belongs to an enrolled,
non-revoked group member (via the supplied ``authorize`` callback).

This is a conventional construction, but it has not been formally analysed. A
production build should replace it with a reviewed Noise implementation (XX pattern)
- see docs/SECURITY.md.
"""
from __future__ import annotations

import asyncio
import json
import os
import struct
import time
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Any, Awaitable, Callable

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from ..protocol.canonical import canonical_bytes
from ..security.identity import node_id_from_public_key, verify_signature
from .. import PROTOCOL_VERSION

MAX_FRAME = 512 * 1024
HANDSHAKE_TIMEOUT = 10.0


class HandshakeError(Exception):
    pass


async def _frame_size(reader: asyncio.StreamReader) -> int:
    header = await reader.readexactly(4)
    (n,) = struct.unpack(">I", header)
    if n == 0 or n > MAX_FRAME:
        raise HandshakeError(f"frame size {n} out of range")
    return n


async def _read_frame(reader: asyncio.StreamReader) -> bytes:
    return await reader.readexactly(await _frame_size(reader))


def _frame(data: bytes) -> bytes:
    if len(data) > MAX_FRAME:
        raise ValueError("frame too large")
    return struct.pack(">I", len(data)) + data


@dataclass
class PeerInfo:
    node_id: str
    public_key: str
    group_id: str
    capabilities: dict[str, Any] = field(default_factory=dict)
    cert: dict | None = None


class SecureLink:
    """An established encrypted link. ``send``/``recv`` exchange JSON objects."""

    def __init__(self, reader, writer, send_key: bytes, recv_key: bytes, peer: PeerInfo, initiator: bool):
        self._reader, self._writer = reader, writer
        self._send = ChaCha20Poly1305(send_key)
        self._recv = ChaCha20Poly1305(recv_key)
        self._send_ctr = 0
        self._recv_ctr = 0
        self._lock = asyncio.Lock()
        self.peer = peer
        self.initiator = initiator
        self.bytes_sent = 0
        self.bytes_received = 0
        self.closed = False
        self.last_heard = time.monotonic()     # when the last bytes arrived, also in the middle of a message
        self._message_since: float | None = None

    def message_age(self) -> float:
        """Seconds the message that is arriving now has been under way; 0 between messages."""
        return 0.0 if self._message_since is None else time.monotonic() - self._message_since

    @staticmethod
    def _nonce(ctr: int) -> bytes:
        return b"\x00\x00\x00\x00" + struct.pack(">Q", ctr)

    async def send(self, obj: dict) -> None:
        data = json.dumps(obj, separators=(",", ":")).encode()
        async with self._lock:
            ct = self._send.encrypt(self._nonce(self._send_ctr), data, None)
            self._send_ctr += 1
            frame = _frame(ct)
            self._writer.write(frame)
            await self._writer.drain()
            self.bytes_sent += len(frame)

    async def _read_message(self) -> bytes:
        n = await _frame_size(self._reader)
        self._message_since = self.last_heard = time.monotonic()
        try:
            got = bytearray()
            while len(got) < n:
                part = await self._reader.read(n - len(got))
                if not part:
                    raise asyncio.IncompleteReadError(bytes(got), n)
                self.last_heard = time.monotonic()
                got += part
            return bytes(got)
        finally:
            self._message_since = None

    async def recv(self) -> dict:
        ct = await self._read_message()
        self.bytes_received += len(ct) + 4
        pt = self._recv.decrypt(self._nonce(self._recv_ctr), ct, None)  # raises InvalidTag
        self._recv_ctr += 1
        obj = json.loads(pt)
        if not isinstance(obj, dict):
            raise ValueError("link message must be an object")
        return obj

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            self._writer.close()
            await asyncio.wait_for(self._writer.wait_closed(), 2)
        except Exception:
            pass


AuthorizeFn = Callable[[PeerInfo], Awaitable[tuple[bool, str]] | tuple[bool, str]]


async def handshake(reader, writer, *, identity, group_id: str, initiator: bool, authorize: AuthorizeFn,
                    capabilities: dict | None = None, cert: dict | None = None) -> SecureLink:
    async def run() -> SecureLink:
        eph = X25519PrivateKey.generate()
        eph_pub = eph.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
        hello = {
            "type": "HELLO", "protocol_version": PROTOCOL_VERSION, "group_id": group_id,
            "node_id": identity.node_id, "public_key": identity.public_key_hex, "eph": eph_pub,
            "nonce": os.urandom(16).hex(), "caps": capabilities or {}, "cert": cert,
        }
        writer.write(_frame(canonical_bytes(hello)))
        await writer.drain()
        raw = await _read_frame(reader)
        try:
            peer_hello = json.loads(raw)
            assert isinstance(peer_hello, dict) and peer_hello.get("type") == "HELLO"
            peer_pub = peer_hello["public_key"]
            peer_eph = bytes.fromhex(peer_hello["eph"])
            assert len(bytes.fromhex(peer_pub)) == 32 and len(peer_eph) == 32
        except Exception as exc:
            raise HandshakeError(f"malformed HELLO: {exc}") from exc
        if str(peer_hello.get("protocol_version", "")).split(".")[0] != PROTOCOL_VERSION.split(".")[0]:
            raise HandshakeError("incompatible protocol version")
        if peer_hello.get("group_id") != group_id:
            raise HandshakeError("different group")
        if node_id_from_public_key(peer_pub) != peer_hello.get("node_id"):
            raise HandshakeError("node id does not match public key")
        if peer_hello["node_id"] == identity.node_id:
            raise HandshakeError("connected to self")

        first, second = (hello, peer_hello) if initiator else (peer_hello, hello)
        transcript = sha256(canonical_bytes(first) + canonical_bytes(second)).digest()
        my_tag, peer_tag = (b"I", b"R") if initiator else (b"R", b"I")
        sig = identity.sign(b"nexus-auth-v1|" + my_tag + b"|" + transcript).hex()
        writer.write(_frame(canonical_bytes({"type": "AUTH", "sig": sig})))
        await writer.drain()
        auth = json.loads(await _read_frame(reader))
        if not isinstance(auth, dict) or not verify_signature(peer_pub, b"nexus-auth-v1|" + peer_tag + b"|" + transcript, str(auth.get("sig", ""))):
            raise HandshakeError("peer failed to prove key possession")

        peer = PeerInfo(peer_hello["node_id"], peer_pub, group_id, peer_hello.get("caps") or {}, peer_hello.get("cert"))
        res = authorize(peer)
        if asyncio.iscoroutine(res):
            res = await res
        ok, reason = res
        if not ok:
            raise HandshakeError(f"peer not authorized: {reason}")

        shared = eph.exchange(X25519PublicKey.from_public_bytes(peer_eph))
        okm = HKDF(algorithm=hashes.SHA256(), length=64, salt=transcript, info=b"nexus-link-v1").derive(shared)
        k_i2r, k_r2i = okm[:32], okm[32:]
        send_key, recv_key = (k_i2r, k_r2i) if initiator else (k_r2i, k_i2r)
        return SecureLink(reader, writer, send_key, recv_key, peer, initiator)

    return await asyncio.wait_for(run(), HANDSHAKE_TIMEOUT)
