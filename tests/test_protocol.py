import copy

import pytest

from nexus.protocol import canonical_bytes, CanonicalError, Envelope, ProtocolError, build_envelope
from nexus.protocol.envelope import MAX_PAYLOAD_BYTES
from nexus.protocol.schemas import validate_payload, export_json_schemas
from nexus.security.identity import Identity


def make(ident, payload=None, seq=1, **kw):
    return build_envelope(signer=ident, event_type="SECURITY_ALERT",
                          payload=payload or {"kind": "flooding", "subject_node_id": None, "detail": "x", "evidence_event_ids": []},
                          author_seq=seq, logical_clock=seq, **kw)


def test_canonical_is_deterministic_and_order_independent():
    a = {"b": 1, "a": [1, 2, {"z": None, "y": "ப"}]}
    b = {"a": [1, 2, {"y": "ப", "z": None}], "b": 1}
    assert canonical_bytes(a) == canonical_bytes(b)
    assert canonical_bytes(a) == '{"a":[1,2,{"y":"ப","z":null}],"b":1}'.encode()


@pytest.mark.parametrize("bad", [1.5, {"x": float("nan")}, {1: "a"}, 2**60, b"bytes"])
def test_canonical_rejects_ambiguous_values(bad):
    with pytest.raises(CanonicalError):
        canonical_bytes(bad)


def test_roundtrip_and_event_id_is_content_hash():
    ident = Identity.generate()
    env = make(ident)
    parsed = Envelope.from_dict(env.to_dict())
    assert parsed.event_id == env.event_id
    tampered = copy.deepcopy(env.to_dict())
    tampered["body"]["payload"]["detail"] = "y"
    with pytest.raises(ProtocolError) as e:
        Envelope.from_dict(tampered)
    assert e.value.code == "bad_event_id"


def test_relay_metadata_is_not_part_of_signed_content():
    ident = Identity.generate()
    env = make(ident)
    d = env.to_dict()
    d["relay"]["hops"] = 5
    assert Envelope.from_dict(d).signed_bytes() == env.signed_bytes()


@pytest.mark.parametrize("field,value,code", [
    ("protocol_version", "2.0", "unsupported_version"),
    ("event_type", "NOPE", "unknown_type"),
    ("author_seq", 0, "malformed"),
    ("hop_limit", 99, "malformed"),
    ("refs", ["short"], "malformed"),
    ("payload", [], "malformed"),
])
def test_malformed_fields_rejected(field, value, code):
    env = make(Identity.generate()).to_dict()
    env["body"][field] = value
    with pytest.raises(ProtocolError) as e:
        Envelope.from_dict(env)
    assert e.value.code == code


def test_extra_or_missing_fields_rejected():
    env = make(Identity.generate()).to_dict()
    env["body"]["extra"] = 1
    with pytest.raises(ProtocolError):
        Envelope.from_dict(env)
    env = make(Identity.generate()).to_dict()
    del env["body"]["refs"]
    with pytest.raises(ProtocolError):
        Envelope.from_dict(env)


def test_oversized_payload_rejected_at_build():
    with pytest.raises(ProtocolError) as e:
        make(Identity.generate(), {"kind": "flooding", "subject_node_id": None, "detail": "x" * (MAX_PAYLOAD_BYTES + 10),
                                   "evidence_event_ids": []})
    assert e.value.code == "oversized"


def test_signature_encoding_checked():
    env = make(Identity.generate()).to_dict()
    env["signature"] = "zz" * 64
    with pytest.raises(ProtocolError):
        Envelope.from_dict(env)


def test_payload_schema_validation():
    with pytest.raises(ProtocolError):
        validate_payload("INCIDENT_CREATED", {"category": "flooding"})
    with pytest.raises(ProtocolError):  # model observation needs detection metadata
        validate_payload("INCIDENT_OBSERVATION", {
            "category": "flooding", "description": "x", "observed_at": 1, "reported_urgency": 3, "source_type": "model",
            "location": {"lat_e7": 1, "lon_e7": 1, "accuracy_m": 1, "source": "gps"}})
    assert len(export_json_schemas()) >= 17


def test_expiry():
    env = make(Identity.generate(), ttl_ms=1000, created_at=1_000_000)
    assert env.is_expired(1_002_000) and not env.is_expired(1_000_500)
