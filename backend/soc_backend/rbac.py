"""Roles and permissions. Enforced on every endpoint in the API layer.

The same matrix is seeded into the database by the first migration; a test
checks that the two agree. Changing it here requires a new migration.
"""

from __future__ import annotations

ROLE_ANALYST = "soc_analyst"
ROLE_LEAD = "soc_lead"
ROLE_ADMIN = "soc_admin"
ROLE_AUDITOR = "auditor"

ROLES: dict[str, str] = {
    ROLE_ANALYST: "SOC Analyst: investigates and updates incidents assigned to them",
    ROLE_LEAD: "SOC Lead: assigns incidents, updates any incident, approves decisions",
    ROLE_ADMIN: "SOC Administrator: manages configuration, inventory, users and rules",
    ROLE_AUDITOR: "Auditor: read-only access including the audit trail",
}

PERMISSIONS: dict[str, str] = {
    "dashboard.read": "View dashboard summaries",
    "event.read": "Search and view events",
    "incident.read": "View incidents, notes, decisions and linked events",
    "incident.create": "Create an incident manually",
    "incident.update_assigned": "Update status and add notes on incidents assigned to the user",
    "incident.update_any": "Update status and add notes on any incident",
    "incident.assign": "Assign or reassign incidents",
    "decision.propose": "Propose a decision on an incident the user may update",
    "decision.approve": "Approve or reject a proposed decision",
    "detection.read": "View detection rules and results",
    "detection.manage": "Enable or disable detection rules",
    "ai.read": "View AI investigations",
    "ai.request": "Request an AI investigation",
    "ai.review": "Accept or reject an AI investigation result",
    "inventory.read": "View sites, FortiAnalyzers and firewalls",
    "inventory.manage": "Create and change sites, FortiAnalyzers and firewalls",
    "report.read": "View reports and schedules",
    "report.manage": "Create reports and manage schedules",
    "audit.read": "View the audit trail",
    "admin.users": "Manage users and role assignments",
    "admin.config": "Manage system configuration",
    "view.save": "Save and delete personal filter views",
}

_READ_ALL = {"dashboard.read", "event.read", "incident.read", "detection.read", "ai.read", "inventory.read",
             "report.read"}

ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    ROLE_ANALYST: frozenset(_READ_ALL | {"incident.create", "incident.update_assigned", "decision.propose",
                                         "ai.request", "ai.review", "view.save"}),
    ROLE_LEAD: frozenset(_READ_ALL | {"incident.create", "incident.update_assigned", "incident.update_any",
                                      "incident.assign", "decision.propose", "decision.approve", "ai.request",
                                      "ai.review", "report.manage", "view.save"}),
    ROLE_ADMIN: frozenset(_READ_ALL | {"detection.manage", "inventory.manage", "report.manage", "audit.read",
                                       "admin.users", "admin.config", "view.save"}),
    ROLE_AUDITOR: frozenset(_READ_ALL | {"audit.read"}),
}

assert all(p in PERMISSIONS for perms in ROLE_PERMISSIONS.values() for p in perms)
assert set(ROLE_PERMISSIONS) == set(ROLES)
