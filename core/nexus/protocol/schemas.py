"""Payload schemas for every replicated event type (protocol 1.0).

Pydantic models with ``extra='forbid'`` and strict integer types. Coordinates are
integers in 1e-7 degrees (``lat_e7``/``lon_e7``), confidences in permille.
The JSON Schema export of these models is published in ``docs/schemas/``.
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, ValidationError, model_validator

from .envelope import EventType, ProtocolError

ID = Field(min_length=1, max_length=64)
SHORT = Field(max_length=120)
LONG = Field(max_length=2000)

INCIDENT_CATEGORIES = (
    "flooding", "blocked_road", "stranded_people", "medical", "fire", "structural_damage",
    "power_outage", "shelter_need", "supply_need", "missing_person_report", "other",
)
RESOURCE_TYPES = (
    "boat", "vehicle", "rescue_team", "medical_team", "first_aid_kit", "shelter",
    "comm_equipment", "food_water", "generator",
)
ROLES = (
    "civilian_reporter", "rescue_volunteer", "authorized_responder",
    "incident_coordinator", "observer", "administrator",
)
INCIDENT_STATUSES = ("reported", "under_review", "corroborated", "disputed", "assigned", "resolved", "reopened")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Location(_Strict):
    lat_e7: StrictInt = Field(ge=-900_000_000, le=900_000_000)
    lon_e7: StrictInt = Field(ge=-1_800_000_000, le=1_800_000_000)
    accuracy_m: StrictInt = Field(ge=0, le=100_000)
    source: Literal["gps", "manual", "approximate", "landmark"]
    label: Optional[StrictStr] = Field(default=None, max_length=120)


class Need(_Strict):
    resource_type: Literal[RESOURCE_TYPES]  # type: ignore[valid-type]
    units: StrictInt = Field(ge=1, le=10_000)


class MembershipGranted(_Strict):
    group_id: StrictStr = ID
    node_id: StrictStr = Field(min_length=32, max_length=32)
    public_key: StrictStr = Field(min_length=64, max_length=64)
    role: Literal[ROLES]  # type: ignore[valid-type]
    display_name: StrictStr = SHORT
    valid_from: StrictInt
    valid_until: StrictInt
    key_epoch: StrictInt = Field(ge=0, default=0)


class MembershipRevoked(_Strict):
    group_id: StrictStr = ID
    node_id: StrictStr = Field(min_length=32, max_length=32)
    reason: StrictStr = SHORT
    effective_from: StrictInt
    # Events by the revoked node with author_seq above this are invalid everywhere.
    # Deterministic (does not depend on arrival order or on device clocks).
    max_valid_seq: StrictInt = Field(ge=0)


class CapabilityAdvertisement(_Strict):
    display_name: StrictStr = SHORT
    platform: StrictStr = SHORT
    transports: list[StrictStr] = Field(max_length=8)
    agents: list[StrictStr] = Field(max_length=16)
    inference: list[StrictStr] = Field(max_length=8)
    battery_permille: Optional[StrictInt] = Field(default=None, ge=0, le=1000)


class IncidentCreated(_Strict):
    category: Literal[INCIDENT_CATEGORIES]  # type: ignore[valid-type]
    title: StrictStr = Field(min_length=1, max_length=120)
    description: StrictStr = LONG
    location: Location
    severity: StrictInt = Field(ge=1, le=5)
    people_affected: Optional[StrictInt] = Field(default=None, ge=0, le=1_000_000)
    needs: list[Need] = Field(default_factory=list, max_length=8)
    observed_at: StrictInt
    evidence_refs: list[StrictStr] = Field(default_factory=list, max_length=8)
    review_after_ms: Optional[StrictInt] = Field(default=None, ge=0)
    synthetic: bool = False


class ModelDetection(_Strict):
    model_id: StrictStr = SHORT
    model_version: StrictStr = SHORT
    detection_class: StrictStr = SHORT
    confidence_permille: StrictInt = Field(ge=0, le=1000)
    bbox: Optional[list[StrictInt]] = Field(default=None, min_length=4, max_length=4)
    count: StrictInt = Field(ge=1, le=10_000, default=1)


class IncidentObservation(_Strict):
    incident_id: Optional[StrictStr] = Field(default=None, min_length=32, max_length=32)
    category: Literal[INCIDENT_CATEGORIES]  # type: ignore[valid-type]
    description: StrictStr = LONG
    location: Location
    observed_at: StrictInt
    reported_urgency: StrictInt = Field(ge=1, le=5)
    source_type: Literal["human", "model", "sensor"]
    stance: Literal["supports", "contradicts"] = "supports"
    detection: Optional[ModelDetection] = None
    evidence_ref: Optional[StrictStr] = Field(default=None, max_length=80)
    synthetic: bool = False

    @model_validator(mode="after")
    def _model_needs_detection(self):
        if self.source_type == "model" and self.detection is None:
            raise ValueError("model observations require detection metadata")
        return self


class IncidentUpdated(_Strict):
    incident_id: StrictStr = Field(min_length=32, max_length=32)
    status: Optional[Literal[INCIDENT_STATUSES]] = None  # type: ignore[valid-type]
    severity: Optional[StrictInt] = Field(default=None, ge=1, le=5)
    people_affected: Optional[StrictInt] = Field(default=None, ge=0, le=1_000_000)
    needs: Optional[list[Need]] = Field(default=None, max_length=8)
    note: StrictStr = Field(default="", max_length=500)


class ObservationLinked(_Strict):
    source_id: StrictStr = Field(min_length=32, max_length=32)
    target_id: StrictStr = Field(min_length=32, max_length=32)
    relation: Literal["DUPLICATE_OF", "CORROBORATES", "CONTRADICTS"]
    rationale: StrictStr = Field(default="", max_length=500)


class ObservationUnlinked(_Strict):
    link_event_id: StrictStr = Field(min_length=32, max_length=32)
    rationale: StrictStr = Field(default="", max_length=500)


class ResourceAdvertisement(_Strict):
    resource_id: StrictStr = ID
    resource_type: Literal[RESOURCE_TYPES]  # type: ignore[valid-type]
    name: StrictStr = SHORT
    capacity: StrictInt = Field(ge=1, le=100_000)
    available: bool
    location: Location
    capabilities: list[StrictStr] = Field(default_factory=list, max_length=12)
    constraints: StrictStr = Field(default="", max_length=300)
    synthetic: bool = False


class ResourceUpdated(_Strict):
    resource_id: StrictStr = ID
    available: Optional[bool] = None
    capacity: Optional[StrictInt] = Field(default=None, ge=0, le=100_000)
    location: Optional[Location] = None
    note: StrictStr = Field(default="", max_length=300)


class RoadStatus(_Strict):
    segment_id: StrictStr = ID
    status: Literal["blocked", "flooded", "passable", "unknown"]
    observed_at: StrictInt
    note: StrictStr = Field(default="", max_length=300)


class AssignmentProposed(_Strict):
    assignment_id: StrictStr = ID
    incident_id: StrictStr = Field(min_length=32, max_length=32)
    resource_id: StrictStr = ID
    units: StrictInt = Field(ge=1, le=10_000)
    score_permille: StrictInt = Field(ge=0, le=1000)
    rationale: StrictStr = Field(max_length=1500)
    algorithm: StrictStr = SHORT


class AssignmentApproved(_Strict):
    assignment_id: StrictStr = ID
    incident_id: StrictStr = Field(min_length=32, max_length=32)
    resource_id: StrictStr = ID
    units: StrictInt = Field(ge=1, le=10_000)
    note: StrictStr = Field(default="", max_length=500)


class AssignmentCancelled(_Strict):
    assignment_id: StrictStr = ID
    reason: StrictStr = Field(max_length=500)


class ConflictResolved(_Strict):
    conflict_key: StrictStr = Field(max_length=200)
    chosen_event_id: Optional[StrictStr] = Field(default=None, min_length=32, max_length=32)
    note: StrictStr = Field(max_length=500)


class Tombstone(_Strict):
    target_event_id: StrictStr = Field(min_length=32, max_length=32)
    reason: StrictStr = Field(max_length=300)


class SecurityAlert(_Strict):
    kind: Literal["equivocation", "invalid_signature", "unauthorized", "flooding", "replay", "revoked_author"]
    subject_node_id: Optional[StrictStr] = Field(default=None, max_length=32)
    detail: StrictStr = Field(max_length=500)
    evidence_event_ids: list[StrictStr] = Field(default_factory=list, max_length=8)


PAYLOAD_MODELS: dict[str, type[_Strict]] = {
    EventType.MEMBERSHIP_GRANTED.value: MembershipGranted,
    EventType.MEMBERSHIP_REVOKED.value: MembershipRevoked,
    EventType.CAPABILITY_ADVERTISEMENT.value: CapabilityAdvertisement,
    EventType.INCIDENT_CREATED.value: IncidentCreated,
    EventType.INCIDENT_UPDATED.value: IncidentUpdated,
    EventType.INCIDENT_OBSERVATION.value: IncidentObservation,
    EventType.OBSERVATION_LINKED.value: ObservationLinked,
    EventType.OBSERVATION_UNLINKED.value: ObservationUnlinked,
    EventType.RESOURCE_ADVERTISEMENT.value: ResourceAdvertisement,
    EventType.RESOURCE_UPDATED.value: ResourceUpdated,
    EventType.ROAD_STATUS.value: RoadStatus,
    EventType.ASSIGNMENT_PROPOSED.value: AssignmentProposed,
    EventType.ASSIGNMENT_APPROVED.value: AssignmentApproved,
    EventType.ASSIGNMENT_CANCELLED.value: AssignmentCancelled,
    EventType.CONFLICT_RESOLVED.value: ConflictResolved,
    EventType.TOMBSTONE.value: Tombstone,
    EventType.SECURITY_ALERT.value: SecurityAlert,
}


def validate_payload(event_type: str, payload: dict) -> BaseModel:
    model = PAYLOAD_MODELS.get(event_type)
    if model is None:
        raise ProtocolError("unknown_type", event_type)
    try:
        return model.model_validate(payload)
    except ValidationError as exc:
        raise ProtocolError("schema", exc.errors(include_url=False)[0].get("msg", "invalid")) from exc


def normalize_payload(event_type: str, payload: dict) -> dict:
    """Validate and return the payload with defaults filled, ready for canonical encoding."""
    return validate_payload(event_type, payload).model_dump(mode="json")


def export_json_schemas() -> dict[str, dict]:
    return {name: model.model_json_schema() for name, model in PAYLOAD_MODELS.items()}
