"""Cross-language interop: an envelope signed by the Kotlin/JVM core (apps/android/nexus-core-kt)
must validate and verify in Python. Regenerate with `gradle :nexus-core-kt:test` and copy
build/kotlin_envelope.json to tests/fixtures/."""
import json
from pathlib import Path

from nexus.protocol import Envelope, canonical_bytes
from nexus.security.identity import verify_signature

FIX = Path(__file__).parent / "fixtures" / "kotlin_envelope.json"


def test_kotlin_signed_envelope_verifies_in_python():
    d = json.loads(FIX.read_text())
    env = Envelope.from_dict(d["envelope"])          # structure + content-hash event id
    assert verify_signature(d["public_key"], canonical_bytes(env.body), env.signature)
    tampered = dict(env.body, payload=dict(env.payload, detail="changed"))
    assert not verify_signature(d["public_key"], canonical_bytes(tampered), env.signature)
