"""Audit trail: every agent decision and action appended as one JSON line.

The trail is the PS Track 2 requirement "keep a log of everything done":
intake, SIE classification (scores), extraction, runbook retrieval, proposed
patch, guard decision, human approval, apply result, verification evidence.
"""

import json
import os
import time


class AuditTrail:
    def __init__(self, path):
        self.path = path
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)

    def record(self, incident_id, stage, **fields):
        entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                 "incident": incident_id, "stage": stage, **fields}
        with open(self.path, "a") as f:
            f.write(json.dumps(entry, default=str) + "\n")
        return entry

    def read_all(self):
        if not os.path.exists(self.path):
            return []
        with open(self.path) as f:
            return [json.loads(line) for line in f if line.strip()]
