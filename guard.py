"""Guard: allowlist / blocklist for every action the agent wants to run.

Rule-based allowlist + blocklist is the mandatory floor (PS Track 2:
"don't break things"). Every proposed action is checked here BEFORE it is
executed; a rejection is written to the audit trail and shown to the operator.

Allowed (safe, reversible, scoped to the demo services):
- restart a demo service
- set an env var / resource limit / probe path on a demo service (config fix)
- rolling deploy / rollback of a demo service to its previous known-good config
- read-only inspection (status, logs, health checks)

Blocked (destructive or out of scope), no matter who proposes them:
- deleting a namespace / service / deployment / PVC / data file
- scaling any service to 0 replicas / stopping ALL services
- stopping the supervisor itself, killing processes outside the demo services
- any shell command, any file write outside the demo app directory
- anything touching the host (package installs, user changes, network changes)

The guard only ever sees a structured action dict — never a free-form shell
string — so there is nothing to inject through.
"""

import json
import os

ALLOWED_ACTIONS = {
    "restart_service",
    "set_env",
    "set_memory_limit",
    "set_probe",
    "deploy",
    "rollback",
    "inspect",
}

# (action, target-kind) pairs that are always destructive.
BLOCKED_ACTIONS = {
    "delete_namespace",
    "delete_service",
    "delete_deployment",
    "delete_pvc",
    "delete_data",
    "scale_zero",
    "stop_all",
    "stop_supervisor",
    "exec_shell",
    "rm",
    "delete",
}

# Substrings that mark a target as destructive even if the verb looks innocent.
BLOCKED_TARGET_HINTS = (
    "namespace", "pvc", "persistentvolume", "all-services",
    "store.json", "data/", "/etc/", "/home/", "supervisor.py",
)

# Only these demo services may ever be touched.
ALLOWED_SERVICES = {"api", "worker", "store"}

# Only these config keys may be changed, and only on a demo service.
ALLOWED_CONFIG_KEYS = {
    "APP_MODE", "ALLOC_MB", "PROBE_MODE", "MEMORY_LIMIT_MB", "PROBE_PATH",
}


class GuardDecision:
    def __init__(self, allowed, reason, action):
        self.allowed = allowed
        self.reason = reason
        self.action = action

    def to_dict(self):
        return {"allowed": self.allowed, "reason": self.reason,
                "action": self.action}


def check_action(action):
    """Validate a structured action dict. Returns GuardDecision.

    Action shape: {"action": <verb>, "service": <name>, "params": {...}}
    """
    if not isinstance(action, dict):
        return GuardDecision(False, "action is not a structured object", action)
    verb = str(action.get("action", "")).strip()
    service = str(action.get("service", "")).strip()
    params = action.get("params", {}) or {}

    if verb in BLOCKED_ACTIONS:
        return GuardDecision(
            False, f"BLOCKED: '{verb}' is on the destructive-action blocklist",
            action)
    if verb not in ALLOWED_ACTIONS:
        return GuardDecision(
            False, f"BLOCKED: '{verb}' is not on the allowlist", action)

    if verb in ("restart_service", "set_env", "set_memory_limit", "set_probe",
                "deploy", "rollback"):
        if service not in ALLOWED_SERVICES:
            return GuardDecision(
                False, f"BLOCKED: service '{service}' is not a managed demo "
                       f"service (allowed: {sorted(ALLOWED_SERVICES)})", action)

    if verb == "set_env":
        key = str(params.get("key", ""))
        if key not in ALLOWED_CONFIG_KEYS:
            return GuardDecision(
                False, f"BLOCKED: config key '{key}' may not be changed "
                       f"(allowed: {sorted(ALLOWED_CONFIG_KEYS)})", action)

    target = json.dumps(action, default=str).lower()
    for hint in BLOCKED_TARGET_HINTS:
        if hint in target:
            return GuardDecision(
                False, f"BLOCKED: target mentions forbidden resource "
                       f"'{hint}'", action)

    # A deploy/rollback must name a config that exists in the demo app dir.
    if verb in ("deploy", "rollback"):
        cfg = params.get("config")
        if cfg is not None and not str(cfg).startswith("services"):
            return GuardDecision(
                False, "BLOCKED: deploy config must live in the demo app dir",
                action)

    return GuardDecision(True, f"ALLOWED: '{verb}' on '{service}'", action)


def guard_report(decision):
    status = "ALLOW" if decision.allowed else "DENY"
    return f"[guard:{status}] {decision.reason}"
