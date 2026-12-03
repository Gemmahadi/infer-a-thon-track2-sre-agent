"""SRE Incident Agent pipeline.

intake alert -> SIE classify (embeddings cosine over failure types)
             -> SIE extraction (GLiNER: service, namespace, error, date)
             -> SIE rerank (runbook corpus) -> structured patch proposal
             -> guard check -> HUMAN APPROVAL -> apply -> automatic verify
             -> audit trail (JSONL, every stage)

The patch is a structured action list, never free-form text: the agent can
only propose actions the guard allowlists, and the human approves the exact
actions before anything touches the system.

Run as a module (from track2/):
  python3 -m agent.pipeline --alert "..." --log "..." --service api \\
      --incident SCENARIO-1 [--auto-approve] [--classify-only]
"""

import argparse
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.audit import AuditTrail          # noqa: E402
from agent.backend import K8sBackend, LocalBackend  # noqa: E402
from guard import check_action, guard_report  # noqa: E402
from sie_client import SIEClient, SIEUnavailable, cosine  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
RUNBOOKS_DIR = os.path.join(ROOT, "runbooks")
APP_DIR = os.path.join(ROOT, "demo", "app")

# Failure types the classifier chooses between. Description text is what the
# alert is compared against by embedding cosine similarity.
FAILURE_TYPES = {
    "CrashLoopBackOff": "pod keeps crashing and restarting in a loop, container "
                        "terminated with exit code 1, panic, traceback, backoff",
    "OOMKilled": "container exceeded its memory limit, OOMKilled, out of memory, "
                 "exit code 137, killed by the kernel for using too much memory",
    "BadReadinessProbe": "readiness probe failed, pod running but never ready, "
                         "0/1 ready, HTTP probe failed 404 or 500, rollout stuck waiting",
    "StuckRollout": "rollout stuck, ProgressDeadlineExceeded, new pods pending, "
                    "unschedulable, insufficient cpu or memory, image pull failed",
    "ImagePullBackOff": "image pull backoff, failed to pull image, image not found, "
                        "unauthorized registry, ErrImagePull",
}

# Structured patch per failure type. Values are filled in from extraction.
PATCH_TEMPLATES = {
    "CrashLoopBackOff": [{"action": "set_env", "service": "{service}",
                          "params": {"key": "APP_MODE", "value": "ok"}}],
    "OOMKilled": [{"action": "set_memory_limit", "service": "{service}",
                   "params": {"mb": 256}}],
    "BadReadinessProbe": [{"action": "set_env", "service": "{service}",
                           "params": {"key": "PROBE_MODE", "value": "ok"}}],
    "StuckRollout": [{"action": "rollback", "service": "{service}", "params": {}}],
    "ImagePullBackOff": [{"action": "rollback", "service": "{service}", "params": {}}],
}

RUNBOOK_FOR_TYPE = {
    "CrashLoopBackOff": "crashloopbackoff",
    "OOMKilled": "oomkilled",
    "BadReadinessProbe": "bad-readiness-probe",
    "StuckRollout": "stuck-rollout",
    "ImagePullBackOff": "imagepullbackoff",
}

UNSURE_COSINE_THRESHOLD = 0.30


def load_runbooks():
    docs = {}
    for fname in sorted(os.listdir(RUNBOOKS_DIR)):
        if fname.endswith(".md"):
            key = fname[:-3]
            with open(os.path.join(RUNBOOKS_DIR, fname)) as f:
                docs[key] = f.read()
    return docs


def keyword_classify(text, runbooks):
    """Baseline (no SIE): count keyword hits per runbook's Keywords section."""
    low = text.lower()
    scores = {}
    for key, doc in runbooks.items():
        m = re.search(r"## Keywords\s*\n(.*?)(?:\n## |\Z)", doc, re.S)
        kws = [k.strip() for k in m.group(1).split(",")] if m else []
        hits = sum(1 for k in kws if k and k.lower() in low)
        # also count the runbook title words
        title = doc.splitlines()[0].lstrip("# ").lower()
        hits += sum(1 for w in title.split() if len(w) > 3 and w in low)
        scores[key] = hits
    best = max(scores, key=scores.get)
    return best, scores


class Diagnosis:
    def __init__(self, incident_id):
        self.incident_id = incident_id
        self.timings = {}
        self.sie_used = False
        self.failure_type = None
        self.failure_scores = {}
        self.runbook = None
        self.rerank_scores = []
        self.entities = []
        self.extracted = {}
        self.unsure = False
        self.unsure_reason = ""
        self.keyword_runbook = None
        self.patch = []
        self.notes = []

    def to_dict(self):
        return {"incident": self.incident_id, "sie_used": self.sie_used,
                "failure_type": self.failure_type,
                "failure_scores": self.failure_scores,
                "runbook": self.runbook,
                "rerank_scores": self.rerank_scores,
                "entities": self.entities, "extracted": self.extracted,
                "unsure": self.unsure, "unsure_reason": self.unsure_reason,
                "keyword_runbook": self.keyword_runbook,
                "patch": self.patch, "timings": self.timings,
                "notes": self.notes}


def regex_extract(text):
    """Deterministic fallback / complement to GLiNER extraction."""
    out = {}
    m = re.search(r"(\d+)\s*Mi\b", text)
    if m:
        out["memory_limit"] = f"{m.group(1)}Mi"
    m = re.search(r"(\d+)\s*MB", text)
    if m:
        out["alloc_mb"] = int(m.group(1))
    m = re.search(r"(/health\w*|/ready\w*)", text)
    if m:
        out["probe_path"] = m.group(1)
    m = re.search(r"exit code (\d+)", text)
    if m:
        out["exit_code"] = int(m.group(1))
    m = re.search(r"(OOMKilled|CrashLoopBackOff|ImagePullBackOff|"
                  r"ErrImagePull|ProgressDeadlineExceeded)", text)
    if m:
        out["error"] = m.group(1)
    return out


def diagnose(incident_id, alert, log_text, service, sie=None, audit=None,
             do_extract=True):
    """Full SIE diagnosis. Returns a Diagnosis."""
    d = Diagnosis(incident_id)
    runbooks = load_runbooks()
    query_text = f"{alert}\n{log_text}".strip()
    t0 = time.time()

    # --- keyword baseline (timed separately, same input) ---
    tk = time.time()
    kw_runbook, kw_scores = keyword_classify(query_text, runbooks)
    d.keyword_runbook = kw_runbook
    d.timings["keyword_baseline_s"] = round(time.time() - tk, 3)

    # --- SIE: classify via embedding cosine over failure types ---
    if sie is None:
        sie = SIEClient()
    try:
        if not sie.healthy():
            raise SIEUnavailable("server /readyz did not answer ok")
        type_vecs = {ft: sie.encode(desc)
                     for ft, desc in FAILURE_TYPES.items()}
        qvec = sie.encode(query_text)
        d.failure_scores = {ft: round(cosine(qvec, v), 4)
                            for ft, v in type_vecs.items()}
        d.failure_type = max(d.failure_scores, key=d.failure_scores.get)
        d.sie_used = True

        # --- SIE: rerank runbooks against the alert ---
        if not sie.healthy():
            d.notes.append("SIE went unhealthy before rerank; skipping rerank, "
                           "using cosine classification only")
            d.runbook = RUNBOOK_FOR_TYPE.get(d.failure_type)
            d.timings["sie_classify_rerank_s"] = round(time.time() - t0, 2)
        else:
            keys = sorted(runbooks)
            docs = [runbooks[k][:1200] for k in keys]
            scores = sie.rerank(query_text, docs)
            ranked = sorted(scores, key=lambda s: s["rank"])
            d.rerank_scores = []
            for s in ranked:
                idx = int(str(s["item_id"]).split("-")[-1])
                d.rerank_scores.append({"runbook": keys[idx],
                                        "score": round(s["score"], 3)})
            top_rb = d.rerank_scores[0]["runbook"]
            d.runbook = top_rb

            # Agreement check: cosine type's runbook vs rerank's runbook.
            expected_rb = RUNBOOK_FOR_TYPE.get(d.failure_type)
            if expected_rb and top_rb != expected_rb:
                d.notes.append(
                    f"classify says {d.failure_type} ({expected_rb}) but rerank "
                    f"top runbook is {top_rb}; keeping rerank's runbook, flagging")
            d.timings["sie_classify_rerank_s"] = round(time.time() - t0, 2)

        # --- SIE: structured extraction ---
        if do_extract:
            if not sie.healthy():
                d.notes.append("SIE unhealthy before extract; using regex only")
            else:
                te = time.time()
                try:
                    d.entities = sie.extract(
                        query_text, labels=["service", "namespace", "error", "date"])
                except SIEUnavailable as exc:
                    d.notes.append(f"SIE extract failed, using regex only: {exc}")
                d.timings["sie_extract_s"] = round(time.time() - te, 2)
    except SIEUnavailable as exc:
        d.notes.append(f"SIE unavailable ({exc}); falling back to keyword classify")
        d.sie_used = False
        # Map keyword runbook back to a failure type.
        inv = {v: k for k, v in RUNBOOK_FOR_TYPE.items()}
        d.failure_type = inv.get(kw_runbook)
        d.runbook = kw_runbook

    d.extracted = regex_extract(query_text)
    for ent in d.entities:
        d.extracted.setdefault(f"sie_{ent.get('label')}", ent.get("text"))

    # --- unsure? ---
    top_score = d.failure_scores.get(d.failure_type, 0) if d.sie_used else 0
    if d.sie_used and top_score < UNSURE_COSINE_THRESHOLD:
        d.unsure = True
        d.unsure_reason = (f"top cosine similarity {top_score:.3f} below "
                           f"threshold {UNSURE_COSINE_THRESHOLD}: evidence too weak")
    if not d.failure_type:
        d.unsure = True
        d.unsure_reason = "no failure type could be determined"

    # --- structured patch proposal ---
    if not d.unsure and d.failure_type in PATCH_TEMPLATES:
        d.patch = json.loads(json.dumps(PATCH_TEMPLATES[d.failure_type])
                             .replace("{service}", service))
    d.timings["sie_total_s"] = round(time.time() - t0, 2)
    if audit:
        audit.record(incident_id, "diagnose", **d.to_dict())
    return d


def apply_patch(backend, diagnosis, service, audit, auto_approve=False):
    """Guard -> human approval -> apply -> returns (applied, report)."""
    report = []
    if diagnosis.unsure:
        report.append(f"AGENT UNSURE: {diagnosis.unsure_reason} — no patch proposed, "
                      "escalating to a human instead of guessing.")
        if audit:
            audit.record(diagnosis.incident_id, "unsure",
                         reason=diagnosis.unsure_reason)
        return False, report
    if not diagnosis.patch:
        report.append("No patch template for this failure type.")
        return False, report

    # Guard check every action BEFORE anything runs.
    for action in diagnosis.patch:
        dec = check_action(action)
        report.append(guard_report(dec))
        if audit:
            audit.record(diagnosis.incident_id, "guard", **dec.to_dict())
        if not dec.allowed:
            report.append("Patch BLOCKED by guard — nothing was applied.")
            return False, report

    # Human approval gate.
    print("\n=== PROPOSED PATCH (structured) ===")
    print(json.dumps(diagnosis.patch, indent=2))
    print(f"Diagnosis: {diagnosis.failure_type} (runbook: {diagnosis.runbook})")
    if auto_approve:
        approval = "auto-approve (operator ran with --auto-approve)"
    else:
        ans = input("Approve this patch? Type APPROVE to apply, anything else aborts: ")
        if ans.strip() != "APPROVE":
            report.append("Operator did NOT approve — patch not applied.")
            if audit:
                audit.record(diagnosis.incident_id, "approval",
                             approved=False, patch=diagnosis.patch)
            return False, report
        approval = "operator typed APPROVE"
    if audit:
        audit.record(diagnosis.incident_id, "approval", approved=True,
                     approval_source=approval, patch=diagnosis.patch)
    report.append(f"Approved: {approval}")

    # Apply via the backend.
    for action in diagnosis.patch:
        verb, svc, params = action["action"], action["service"], action["params"]
        if verb == "set_env":
            rc, out, err = backend.set_env(svc, params["key"], params["value"])
        elif verb == "set_memory_limit":
            rc, out, err = backend.set_memory_limit(svc, params["mb"])
        elif verb == "rollback":
            rc, out, err = backend.rollback(svc)
        elif verb == "restart_service":
            rc, out, err = backend.restart(svc)
        else:
            rc, out, err = 1, "", f"no backend handler for {verb}"
        report.append(f"apply {verb} on {svc}: rc={rc} out={out!r} err={err!r}")
        if audit:
            audit.record(diagnosis.incident_id, "apply", action=action,
                         rc=rc, stdout=out, stderr=err)
        if rc != 0:
            report.append("Apply FAILED — stopping.")
            return False, report
    return True, report


def verify(backend, service, incident_id, audit, timeout_s=90):
    ok, evidence = backend.verify(service, timeout_s=timeout_s)
    if audit:
        audit.record(incident_id, "verify", service=service,
                     healthy=ok, evidence=evidence)
    return ok, evidence


def run_incident(incident_id, alert, log_text, service, auto_approve=False,
                 backend=None, sie=None, audit=None, timeout_s=90,
                 do_extract=True):
    """End-to-end: diagnose -> approve -> apply -> verify. Returns a report dict."""
    backend = backend or LocalBackend(APP_DIR)
    audit = audit or AuditTrail(os.path.join(ROOT, "results", "audit.jsonl"))
    d = diagnose(incident_id, alert, log_text, service, sie=sie, audit=audit,
                 do_extract=do_extract)
    print(f"\n--- diagnosis {incident_id} ---")
    print(f"failure_type: {d.failure_type} scores={d.failure_scores}")
    print(f"runbook: {d.runbook} rerank={d.rerank_scores}")
    print(f"extracted: {d.extracted} entities={d.entities}")
    print(f"keyword baseline runbook: {d.keyword_runbook} "
          f"({d.timings.get('keyword_baseline_s')}s)")
    print(f"SIE time: {d.timings.get('sie_total_s')}s sie_used={d.sie_used} "
          f"unsure={d.unsure}")
    applied, report = apply_patch(backend, d, service, audit,
                                  auto_approve=auto_approve)
    for line in report:
        print(line)
    verified, evidence = (False, {})
    if applied:
        verified, evidence = verify(backend, service, incident_id, audit,
                                    timeout_s=timeout_s)
        print(f"VERIFY: healthy={verified} evidence={json.dumps(evidence, default=str)}")
    return {"incident": incident_id, "diagnosis": d.to_dict(),
            "applied": applied, "report": report,
            "verified": verified, "evidence": evidence}


def main():
    ap = argparse.ArgumentParser(description="SRE Incident Agent")
    ap.add_argument("--alert", required=True)
    ap.add_argument("--log", default="")
    ap.add_argument("--service", default="api")
    ap.add_argument("--incident", default="INC-MANUAL")
    ap.add_argument("--auto-approve", action="store_true")
    ap.add_argument("--classify-only", action="store_true")
    ap.add_argument("--audit", default=os.path.join(ROOT, "results", "audit.jsonl"))
    ap.add_argument("--k8s", action="store_true",
                    help="use kubectl backend instead of local supervisor")
    args = ap.parse_args()
    backend = K8sBackend() if args.k8s else LocalBackend(APP_DIR)
    audit = AuditTrail(args.audit)
    audit.record(args.incident, "intake", alert=args.alert, log=args.log,
                 service=args.service)
    if args.classify_only:
        d = diagnose(args.incident, args.alert, args.log, args.service,
                     audit=audit, do_extract=False)
        print(json.dumps(d.to_dict(), indent=2, default=str))
        return 0
    res = run_incident(args.incident, args.alert, args.log, args.service,
                       auto_approve=args.auto_approve, backend=backend,
                       audit=audit)
    print(json.dumps({"incident": res["incident"], "applied": res["applied"],
                      "verified": res["verified"]}, indent=2))
    return 0 if res["verified"] else 1


if __name__ == "__main__":
    sys.exit(main())
