"""NEXUS command line.

  nexus group init  --out ./nexus-data [--devices 4]   create a group + enrolled device dirs
  nexus identity    --data ./nexus-data/nodeB          print node id, public key, fingerprint
  nexus enroll      --data <admin dir> --pubkey HEX --role R --name NAME   (admin only)
  nexus node        --data <dir> [--port 47800] [--api-port 8080] [--peer host:port ...]
                    [--discovery] [--mdns] [--host 0.0.0.0] [--api-host 127.0.0.1]
  nexus up          [--name N] [--join CODE]                 run this device (creates a group, or joins one)
  nexus demo        [--base ./demo-data] [--reset]           4 local enrolled nodes on one machine, APIs on 8081-8084
  nexus schemas     --out docs/schemas                        export payload JSON Schemas
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import shutil
import sys
import time
from pathlib import Path


def _load_node(data: Path, display_name: str | None = None):
    from .node import NexusNode
    from .security.membership import GroupConfig
    group = GroupConfig.load(data / "group.json")
    enr = json.loads((data / "enrollment.json").read_text()) if (data / "enrollment.json").exists() else {}
    pw = os.environ.get("NEXUS_KEY_PASSPHRASE")
    node = NexusNode.open(data, group, display_name or enr.get("display_name", data.name), pw.encode() if pw else None)
    for ev in enr.get("membership_events", []):
        node.replica.ingest(ev, "enrollment")
    from .agents.registry import attach
    from .intelligence.perception import OnnxDetector
    node.detector = OnnxDetector.from_env()
    attach(node)
    return node


def cmd_group_init(a) -> None:
    from .scenario import DEVICES, bootstrap_group, save_bootstrap
    devices = DEVICES[: a.devices] if a.devices <= len(DEVICES) else DEVICES + [
        (f"{chr(65 + i)} - Volunteer", "rescue_volunteer") for i in range(len(DEVICES), a.devices)]
    b = bootstrap_group(devices)
    dirs = save_bootstrap(b, a.out)
    print(f"group {b.group.group_id} '{b.group.name}'")
    for d, n, r, i in zip(dirs, b.names, b.roles, b.identities):
        print(f"  {d}  {n:<24} {r:<22} {i.node_id}  fp {i.fingerprint}")
    print("Copy each directory to its device. Verify fingerprints out-of-band (QR / read aloud).")


def cmd_backup(a) -> None:
    from .storage.store import EventStore
    out = Path(a.out)
    if out.exists():
        sys.exit(f"{out} exists; choose a new file")
    st = EventStore(Path(a.data) / "events.db")
    st.backup(out)
    st.close()
    print(f"backup written to {out} (restore: stop the node, copy it over {Path(a.data) / 'events.db'})")


def cmd_verify(a) -> None:
    from .storage.store import EventStore, StoreCorruptedError
    try:
        st = EventStore(Path(a.data) / "events.db")
    except StoreCorruptedError as exc:
        sys.exit(f"CORRUPT: {exc}")
    problems = st.integrity_problems()
    counts = st.counts()
    st.close()
    if problems:
        sys.exit("CORRUPT:\n  " + "\n  ".join(problems[:20]))
    print(f"ok: {counts.get('total', 0)} events, integrity check and content hashes pass")


def cmd_identity(a) -> None:
    from .security.identity import Identity
    i = Identity.load_or_create(Path(a.data) / "identity.pem")
    print(json.dumps({"node_id": i.node_id, "public_key": i.public_key_hex, "fingerprint": i.fingerprint}, indent=2))


def cmd_enroll(a) -> None:
    node = _load_node(Path(a.data))
    env = node.replica.grant_membership(a.pubkey, a.role, a.name)
    print(f"membership granted: event {env.event_id} (propagates to peers on next sync)")


async def _serve(nodes_and_ports, log_level="warning"):
    import uvicorn
    from .gateway.app import create_app
    servers = []
    for node, host, port in nodes_and_ports:
        cfg = uvicorn.Config(create_app(node), host=host, port=port, log_level=log_level, lifespan="off")
        servers.append(uvicorn.Server(cfg))
    await asyncio.gather(*(s.serve() for s in servers))


def cmd_node(a) -> None:
    from .networking.transports import TcpTransport
    data = Path(a.data)
    node = _load_node(data)
    if a.api_host not in ("127.0.0.1", "localhost", "::1") and not os.environ.get("NEXUS_API_TOKEN"):
        sys.exit("refusing to expose the API on a non-loopback address without NEXUS_API_TOKEN")
    if 0 < len(os.environ.get("NEXUS_API_TOKEN", "")) < 16:
        sys.exit("NEXUS_API_TOKEN must be at least 16 characters")

    async def main():
        await node.start([TcpTransport(node, a.host, a.port)], discovery=a.discovery, mdns=a.mdns)
        for p in a.peer or []:
            node.add_static_peer(p)
        print(f"NEXUS node {node.node_id} ({node.config.display_name}, role={node.replica.role})")
        print(f"  peer transport tcp://{a.host}:{node.transports[0].port}   API/dashboard http://{a.api_host}:{a.api_port}")
        try:
            await _serve([(node, a.api_host, a.api_port)], "info" if a.verbose else "warning")
        finally:
            await node.stop()

    asyncio.run(main())


def _default_data_dir() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "nexus"


def cmd_up(a) -> None:
    """Run this device as a real NEXUS node: create a group (this device becomes its
    administrator) or join one with a join code. LAN discovery is on; the dashboard is
    served on loopback only."""
    import socket
    import uuid
    from .agents.registry import attach
    from .intelligence.perception import OnnxDetector
    from .joincode import JoinCodeError, parse
    from .networking.transports import TcpTransport
    from .node import NexusNode
    from .security.identity import Identity
    from .security.membership import GroupConfig

    data = Path(a.data).expanduser()
    data.mkdir(parents=True, exist_ok=True)
    cfg_path = data / "node.json"
    cfg = json.loads(cfg_path.read_text()) if cfg_path.exists() else {}
    if a.name:
        cfg["display_name"] = a.name
    cfg.setdefault("display_name", socket.gethostname())
    if a.role:
        cfg["requested_role"] = a.role
    pw = os.environ.get("NEXUS_KEY_PASSPHRASE")
    ident = Identity.load_or_create(data / "identity.pem", pw.encode() if pw else None)

    group_path = data / "group.json"
    if a.join:
        try:
            group, addrs = parse(a.join)
        except JoinCodeError as exc:
            sys.exit(str(exc))
        if group_path.exists() and GroupConfig.load(group_path).group_id != group.group_id:
            sys.exit(f"{data} already belongs to another group. Use a different --data directory.")
        group.save(group_path)
        cfg["peers"] = sorted(set(cfg.get("peers", [])) | set(addrs))
    elif not group_path.exists():
        group = GroupConfig(uuid.uuid4().hex[:16], a.group or "NEXUS Response Group", ident.public_key_hex, (a.name or "Group administrator")[:80])
        group.save(group_path)
        print(f"Created group '{group.name}'. This device is its administrator.")
    group = GroupConfig.load(group_path)
    cfg_path.write_text(json.dumps(cfg, indent=2))

    busy = _busy_ports([a.port], "0.0.0.0") + _busy_ports([a.api_port])
    if busy:
        sys.exit(f"Ports already in use: {', '.join(map(str, busy))}. Is NEXUS already running? Or use --port / --api-port.")

    node = NexusNode.open(data, group, cfg["display_name"], pw.encode() if pw else None, demo_mode=False,
                          requested_role=cfg.get("requested_role", "rescue_volunteer"))
    node.detector = OnnxDetector.from_env()
    attach(node)

    async def main():
        await node.start([TcpTransport(node, "0.0.0.0", a.port)], discovery=True)
        for p in cfg.get("peers", []):
            node.add_static_peer(p)
        role = node.replica.role
        print(f"NEXUS · {node.config.display_name} · group '{group.name}'")
        print(f"  role        {role or 'not enrolled yet: waiting for the administrator to approve this device'}")
        print(f"  fingerprint {ident.fingerprint}")
        print(f"  mesh        tcp://0.0.0.0:{a.port}  (LAN discovery on)")
        print(f"  dashboard   http://127.0.0.1:{a.api_port}")
        if node.is_admin:
            print(f"  join code   {node.join_code()}")
        try:
            await _serve([(node, "127.0.0.1", a.api_port)], "info" if a.verbose else "warning")
        finally:
            await node.stop()

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass


def _busy_ports(ports: list[int], host: str = "127.0.0.1") -> list[int]:
    import socket
    busy = []
    for p in ports:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # same as asyncio's server: ignore TIME_WAIT
            try:
                s.bind((host, p))
            except OSError:
                busy.append(p)
    return busy


def cmd_demo(a) -> None:
    from .networking.transports import TcpTransport
    from .scenario import bootstrap_group, save_bootstrap
    busy = _busy_ports([a.port + i for i in range(4)] + [a.api_port + i for i in range(4)])
    if busy:
        sys.exit(f"Ports already in use: {', '.join(map(str, busy))}. Another NEXUS demo is probably still running.\n"
                 f"Stop it (Ctrl+C in its terminal, or: pkill -f 'nexus demo'), or pick other ports with --port / --api-port.")
    base = Path(a.base)
    if a.reset and base.exists():
        shutil.rmtree(base)
    if not (base / "nodeA" / "group.json").exists():
        save_bootstrap(bootstrap_group(), base)
    nodes = [_load_node(base / f"node{c}") for c in "ABCD"]

    async def main():
        for i, n in enumerate(nodes):
            await n.start([TcpTransport(n, "127.0.0.1", a.port + i)], discovery=a.discovery)
        # Chain topology A-B-C-D (A and D are never directly connected: multi-hop relay)
        for i in range(3):
            nodes[i].add_static_peer(f"127.0.0.1:{a.port + i + 1}")
        print("NEXUS - 4 local nodes, topology A-B-C-D over localhost TCP (A and D only meet through relays).")
        for i, n in enumerate(nodes):
            print(f"  {n.config.display_name:<24} role={n.replica.role:<22} dashboard http://127.0.0.1:{a.api_port + i}")
        await _serve([(n, "127.0.0.1", a.api_port + i) for i, n in enumerate(nodes)])

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass


def cmd_schemas(a) -> None:
    from .protocol.schemas import export_json_schemas
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, schema in export_json_schemas().items():
        (out / f"{name}.schema.json").write_text(json.dumps(schema, indent=2))
    print(f"wrote {len(export_json_schemas())} schemas to {out}")


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="nexus", description="NEXUS offline-first disaster coordination node")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("up", help="run this device as a NEXUS node (create a group, or --join one)")
    u.add_argument("--data", default=str(_default_data_dir()))
    u.add_argument("--name", help="how this device appears to others")
    u.add_argument("--group", help="name for a new group")
    u.add_argument("--join", metavar="CODE", help="join code from the administrator's dashboard")
    u.add_argument("--role", choices=["civilian_reporter", "rescue_volunteer", "authorized_responder", "incident_coordinator", "observer"],
                   help="role to request when joining")
    u.add_argument("--port", type=int, default=47800)
    u.add_argument("--api-port", type=int, default=8080)
    u.set_defaults(fn=cmd_up)
    g = sub.add_parser("group").add_subparsers(dest="sub", required=True).add_parser("init")
    g.add_argument("--out", default="nexus-data")
    g.add_argument("--devices", type=int, default=4)
    g.set_defaults(fn=cmd_group_init)
    i = sub.add_parser("identity")
    i.add_argument("--data", required=True)
    i.set_defaults(fn=cmd_identity)
    e = sub.add_parser("enroll")
    e.add_argument("--data", required=True)
    e.add_argument("--pubkey", required=True)
    e.add_argument("--role", required=True)
    e.add_argument("--name", required=True)
    e.set_defaults(fn=cmd_enroll)
    n = sub.add_parser("node")
    n.add_argument("--data", required=True)
    n.add_argument("--host", default="0.0.0.0")
    n.add_argument("--port", type=int, default=47800)
    n.add_argument("--api-host", default="127.0.0.1")
    n.add_argument("--api-port", type=int, default=8080)
    n.add_argument("--peer", action="append")
    n.add_argument("--discovery", action="store_true", help="UDP multicast LAN discovery")
    n.add_argument("--mdns", action="store_true", help="mDNS/zeroconf discovery")
    n.set_defaults(fn=cmd_node)
    d = sub.add_parser("demo")
    d.add_argument("--base", default="demo-data")
    d.add_argument("--port", type=int, default=47801)
    d.add_argument("--api-port", type=int, default=8081)
    d.add_argument("--discovery", action="store_true")
    d.add_argument("--reset", action="store_true")
    d.set_defaults(fn=cmd_demo)
    bk = sub.add_parser("backup", help="consistent copy of a node's event database (safe while running)")
    bk.add_argument("--data", required=True)
    bk.add_argument("--out", required=True)
    bk.set_defaults(fn=cmd_backup)
    vf = sub.add_parser("verify", help="check a node's database: SQLite integrity and every event's content hash")
    vf.add_argument("--data", required=True)
    vf.set_defaults(fn=cmd_verify)
    s = sub.add_parser("schemas")
    s.add_argument("--out", default="docs/schemas")
    s.set_defaults(fn=cmd_schemas)
    a = p.parse_args(argv)
    a.verbose = getattr(a, "verbose", False)
    logging.basicConfig(level=logging.INFO if a.verbose else logging.WARNING, format="%(asctime)s %(name)s %(message)s")
    a.fn(a)


if __name__ == "__main__":
    main()
