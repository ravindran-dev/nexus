"""Transport adapters. Every adapter yields authenticated ``SecureLink`` objects,
so the sync layer never knows which radio carried the bytes.

Implemented here:
  * TcpTransport      - LAN / Wi-Fi / hotspot / Wi-Fi Direct group IP links (asyncio TCP)
  * UdpBeaconDiscovery - LAN discovery by signed-free multicast beacons (connection
                          is authenticated afterwards, so beacons carry no trust)
  * MdnsDiscovery     - optional zeroconf/mDNS advertisement + browsing
  * MemoryTransport   - in-process byte pipes for deterministic simulation; runs the
                          same handshake and encryption as TCP

Planned adapters (interface documented in docs/ARCHITECTURE.md): Android Nearby
Connections, Bluetooth RFCOMM, LoRa (low-bandwidth: metadata-only profile).
"""
from __future__ import annotations

import asyncio
import json
import logging
import socket
import struct
from abc import ABC, abstractmethod
from typing import Awaitable, Callable

from .secure_channel import HandshakeError, SecureLink, handshake

log = logging.getLogger("nexus.transport")

LinkHandler = Callable[[SecureLink, str, str], Awaitable[None]]  # (link, transport_name, address)


class Transport(ABC):
    name = "abstract"

    def __init__(self, node):
        self.node = node

    @abstractmethod
    async def start(self, on_link: LinkHandler) -> None: ...

    @abstractmethod
    async def connect(self, address: str) -> SecureLink: ...

    async def stop(self) -> None:  # pragma: no cover - default
        pass

    async def _secure(self, reader, writer, initiator: bool) -> SecureLink:
        return await handshake(reader, writer, identity=self.node.identity, group_id=self.node.group.group_id,
                               initiator=initiator, authorize=self.node.authorize_peer,
                               capabilities=self.node.capability_summary(), cert=self.node.own_cert())


class TcpTransport(Transport):
    name = "tcp"

    def __init__(self, node, host: str = "0.0.0.0", port: int = 0):
        super().__init__(node)
        self.host, self.port = host, port
        self._server: asyncio.base_events.Server | None = None

    async def start(self, on_link: LinkHandler) -> None:
        async def handle(reader, writer):
            addr = "%s:%s" % writer.get_extra_info("peername")[:2]
            try:
                link = await self._secure(reader, writer, initiator=False)
            except (HandshakeError, asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError, ValueError) as exc:
                self.node.store.audit("handshake_failed", "warning", address=addr, error=str(exc)[:200])
                self.node.metrics["handshake_failures"] += 1
                writer.close()
                return
            await on_link(link, self.name, addr)

        self._server = await asyncio.start_server(handle, self.host, self.port, limit=1 << 20)
        self.port = self._server.sockets[0].getsockname()[1]
        log.info("tcp transport listening on %s:%s", self.host, self.port)

    async def connect(self, address: str) -> SecureLink:
        host, port = address.rsplit(":", 1)
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, int(port), limit=1 << 20), 5)
        try:
            return await self._secure(reader, writer, initiator=True)
        except Exception:
            writer.close()
            raise

    async def stop(self) -> None:
        if self._server:
            self._server.close()
            try:
                await asyncio.wait_for(self._server.wait_closed(), 2)
            except Exception:
                pass


# --------------------------------------------------------------------------- discovery
MCAST_GRP, MCAST_PORT = "239.255.77.77", 47700


class UdpBeaconDiscovery:
    """Periodic multicast beacon {group, node, port}. Unauthenticated by design: a
    beacon only suggests an address; the TCP handshake proves identity/membership."""

    def __init__(self, node, tcp_port: int, interval_s: float = 2.0, port: int = MCAST_PORT):
        self.node, self.tcp_port, self.interval, self.port = node, tcp_port, interval_s, port
        self._task: asyncio.Task | None = None
        self._transport = None

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except OSError:
                pass
        sock.bind(("", self.port))
        try:
            mreq = struct.pack("4sl", socket.inet_aton(MCAST_GRP), socket.INADDR_ANY)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        except OSError as exc:
            log.warning("multicast join failed (%s); discovery limited to static peers", exc)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
        sock.setblocking(False)
        node = self.node

        class Proto(asyncio.DatagramProtocol):
            def datagram_received(self, data, addr):
                if len(data) > 512:
                    return
                try:
                    b = json.loads(data)
                    if b.get("g") == node.group.group_id and b.get("n") != node.node_id and isinstance(b.get("p"), int):
                        node.on_discovered(b["n"], f"{addr[0]}:{b['p']}", "udp-beacon")
                except Exception:
                    pass

        self._transport, _ = await loop.create_datagram_endpoint(Proto, sock=sock)
        self._task = asyncio.create_task(self._beacon())

    async def _beacon(self) -> None:
        msg = json.dumps({"g": self.node.group.group_id, "n": self.node.node_id, "p": self.tcp_port}).encode()
        while True:
            try:
                self._transport.sendto(msg, (MCAST_GRP, self.port))
            except Exception as exc:  # network down: keep trying
                log.debug("beacon failed: %s", exc)
            await asyncio.sleep(self.interval)

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
        if self._transport:
            self._transport.close()


class MdnsDiscovery:
    """Optional mDNS (zeroconf) service "_nexus._tcp.local."."""

    SERVICE = "_nexus._tcp.local."

    def __init__(self, node, tcp_port: int):
        self.node, self.tcp_port = node, tcp_port
        self.zc = None

    async def start(self) -> bool:
        try:
            from zeroconf import ServiceInfo, ServiceBrowser
            from zeroconf.asyncio import AsyncZeroconf
        except ImportError:
            return False
        self.zc = AsyncZeroconf()
        ip = _local_ip()
        info = ServiceInfo(self.SERVICE, f"nexus-{self.node.node_id[:12]}.{self.SERVICE}", addresses=[socket.inet_aton(ip)],
                           port=self.tcp_port, properties={"g": self.node.group.group_id, "n": self.node.node_id})
        await self.zc.async_register_service(info)
        node = self.node

        class Listener:
            def add_service(self, zc, type_, name):
                i = zc.get_service_info(type_, name, 2000)
                if not i or not i.addresses:
                    return
                props = {k.decode(): (v.decode() if v else "") for k, v in (i.properties or {}).items()}
                if props.get("g") == node.group.group_id and props.get("n") != node.node_id:
                    node.on_discovered(props["n"], f"{socket.inet_ntoa(i.addresses[0])}:{i.port}", "mdns")

            update_service = add_service

            def remove_service(self, *a):
                pass

        ServiceBrowser(self.zc.zeroconf, self.SERVICE, Listener())
        return True

    async def stop(self) -> None:
        if self.zc:
            await self.zc.async_close()


def local_ipv4s() -> list[str]:
    """Non-loopback IPv4 addresses of this machine (Wi-Fi / hotspot / Ethernet first)."""
    ips: list[tuple[int, str]] = []
    try:
        import fcntl
        for _, name in socket.if_nameindex():
            if name == "lo" or name.startswith(("docker", "veth", "br-", "virbr", "tun", "tailscale")):
                continue
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                try:
                    packed = fcntl.ioctl(s.fileno(), 0x8915, struct.pack("256s", name[:15].encode()))  # SIOCGIFADDR
                except OSError:
                    continue
                ip = socket.inet_ntoa(packed[20:24])
                rank = 0 if name.startswith(("wl", "ap", "swlan")) else 1
                ips.append((rank, ip))
    except (ImportError, OSError, AttributeError):
        pass
    out = [ip for _, ip in sorted(ips)]
    if not out:
        ip = _local_ip()
        out = [] if ip.startswith("127.") else [ip]
    return out


def _local_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # no packet is sent
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


# --------------------------------------------------------------------------- simulation
class _Pipe:
    """Minimal StreamReader/Writer pair over asyncio queues."""

    def __init__(self):
        self.reader = asyncio.StreamReader(limit=1 << 22)
        self.peer: "_Pipe | None" = None
        self.closed = False

    # writer API
    def write(self, data: bytes) -> None:
        if not self.closed and self.peer and not self.peer.closed:
            self.peer.reader.feed_data(data)

    async def drain(self) -> None:
        await asyncio.sleep(0)

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            if self.peer:
                self.peer.reader.feed_eof()
            self.reader.feed_eof()

    async def wait_closed(self) -> None:
        return None

    def get_extra_info(self, key, default=None):
        return ("memory", 0) if key == "peername" else default


class MemoryNetwork:
    """Registry of in-process nodes for simulation. Physical-radio behaviour is NOT
    simulated here; use real TCP (and real devices) for those claims."""

    def __init__(self):
        self.listeners: dict[str, "MemoryTransport"] = {}


class MemoryTransport(Transport):
    name = "memory"

    def __init__(self, node, network: MemoryNetwork):
        super().__init__(node)
        self.network = network
        self.on_link: LinkHandler | None = None

    async def start(self, on_link: LinkHandler) -> None:
        self.on_link = on_link
        self.network.listeners[self.node.node_id] = self

    async def connect(self, address: str) -> SecureLink:
        target = self.network.listeners.get(address)
        if target is None:
            raise ConnectionError("unreachable")
        a, b = _Pipe(), _Pipe()
        a.peer, b.peer = b, a

        async def accept():
            try:
                link = await target._secure(b.reader, b, initiator=False)
            except Exception:
                b.close()
                return
            await target.on_link(link, self.name, self.node.node_id)

        asyncio.create_task(accept())
        return await self._secure(a.reader, a, initiator=True)

    async def stop(self) -> None:
        # A stopped (crashed) node must not stay reachable in the simulation.
        if self.network.listeners.get(self.node.node_id) is self:
            del self.network.listeners[self.node.node_id]
