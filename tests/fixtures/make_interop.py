"""Generate cross-language interop fixtures (Python signs, Kotlin verifies).
Writes apps/android/nexus-core-kt/src/test/resources/interop.json."""
import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "core"))
from nexus.protocol.envelope import build_envelope  # noqa: E402
from nexus.security.identity import Identity  # noqa: E402

ident = Identity.generate()
loc = {"lat_e7": 129776200, "lon_e7": 802226600, "accuracy_m": 15, "source": "gps", "label": "வேளச்சேரி \"canal\"\nside"}
valid = []
for i, (t, p) in enumerate([
    ("INCIDENT_CREATED", {"category": "stranded_people", "title": "குடும்பம் கூரையில் — family on roof 🚣", "description": "tab\tand \\ slash / ctrl\u0001",
                          "location": loc, "severity": 5, "people_affected": 5, "needs": [{"resource_type": "boat", "units": 1}],
                          "observed_at": 1765000000000, "evidence_refs": [], "review_after_ms": None, "synthetic": True}),
    ("SECURITY_ALERT", {"kind": "replay", "subject_node_id": None, "detail": "x", "evidence_event_ids": []}),
]):
    env = build_envelope(signer=ident, event_type=t, payload=p, author_seq=i + 1, logical_clock=i + 1, created_at=1765000000000 + i,
                         refs=[])
    valid.append(env.to_dict())
tampered = []
t1 = copy.deepcopy(valid[0]); t1["body"]["payload"]["severity"] = 1; tampered.append({"reason": "bad_event_id", "env": t1})
t2 = copy.deepcopy(valid[1]); t2["signature"] = ("0" if t2["signature"][0] != "0" else "1") + t2["signature"][1:]
tampered.append({"reason": "bad_signature", "env": t2})
t3 = copy.deepcopy(valid[1]); t3["body"]["protocol_version"] = "2.0"; tampered.append({"reason": "unsupported_version", "env": t3})
out = ROOT / "apps/android/nexus-core-kt/src/test/resources/interop.json"
out.write_text(json.dumps({"public_key": ident.public_key_hex, "node_id": ident.node_id, "valid": valid, "tampered": tampered},
                          ensure_ascii=False, indent=1))
print(out)
