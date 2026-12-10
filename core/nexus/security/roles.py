"""Role-based permissions for replicated events.

Roles: civilian_reporter, rescue_volunteer, authorized_responder, incident_coordinator,
observer, administrator. Ownership rules (e.g. only the advertising node may update
its resource) are enforced in the reducer/validator, on top of this matrix.
"""
from __future__ import annotations

from enum import Enum

from ..protocol.envelope import EventType as E


class Role(str, Enum):
    CIVILIAN_REPORTER = "civilian_reporter"
    RESCUE_VOLUNTEER = "rescue_volunteer"
    AUTHORIZED_RESPONDER = "authorized_responder"
    INCIDENT_COORDINATOR = "incident_coordinator"
    OBSERVER = "observer"
    ADMINISTRATOR = "administrator"


_REPORT = {E.INCIDENT_CREATED, E.INCIDENT_OBSERVATION, E.CAPABILITY_ADVERTISEMENT, E.SECURITY_ALERT, E.ROAD_STATUS}
_FIELD = _REPORT | {E.RESOURCE_ADVERTISEMENT, E.RESOURCE_UPDATED, E.INCIDENT_UPDATED, E.OBSERVATION_LINKED}
_RESPONDER = _FIELD | {E.ASSIGNMENT_PROPOSED, E.OBSERVATION_UNLINKED}
_COORD = _RESPONDER | {E.ASSIGNMENT_APPROVED, E.ASSIGNMENT_CANCELLED, E.CONFLICT_RESOLVED, E.TOMBSTONE}

PERMISSIONS: dict[Role, frozenset[E]] = {
    Role.OBSERVER: frozenset({E.CAPABILITY_ADVERTISEMENT, E.SECURITY_ALERT}),
    Role.CIVILIAN_REPORTER: frozenset(_REPORT),
    Role.RESCUE_VOLUNTEER: frozenset(_FIELD),
    Role.AUTHORIZED_RESPONDER: frozenset(_RESPONDER),
    Role.INCIDENT_COORDINATOR: frozenset(_COORD),
    # The administrator manages membership. It can also coordinate, so a small
    # demo group can run with one admin/coordinator device.
    Role.ADMINISTRATOR: frozenset(_COORD | {E.MEMBERSHIP_GRANTED, E.MEMBERSHIP_REVOKED}),
}

# Incident status transitions a civilian/volunteer may NOT make (safety-relevant).
RESTRICTED_STATUSES = {"resolved", "assigned", "corroborated", "disputed"}


def can_emit(role: str | Role, event_type: str | E) -> bool:
    try:
        r = Role(role)
        e = E(event_type)
    except ValueError:
        return False
    return e in PERMISSIONS[r]


def can_set_status(role: str | Role, status: str) -> bool:
    r = Role(role)
    if status in RESTRICTED_STATUSES:
        return r in (Role.AUTHORIZED_RESPONDER, Role.INCIDENT_COORDINATOR, Role.ADMINISTRATOR)
    return True
