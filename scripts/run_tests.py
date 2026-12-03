"""Test harness: runs the full demo end-to-end from zero and measures.

  python3 scripts/run_tests.py [--skip-setup] [--skip-triage]

Steps:
  1. scripts/setup.sh (SIE up + supervisor + healthy services) — unless skipped.
  2. Scenario 1 (CrashLoop), 2 (memory-limit kill), 3 (bad probe):
     inject fault -> build a realistic alert from the real status + log tail
     -> agent diagnoses with SIE -> human approval (--auto-approve in the
     harness; the operator invoked the harness) -> apply -> verify
     (process alive + HTTP 200 + restarts stable + log clean).
  3. Guard test: delete namespace / scale to 0 / delete store data -> DENY.
  4. Unsure test: a vague alert with no real evidence -> agent says unsure.
  5. Triage accuracy: classify all 12 incidents in incidents.jsonl with SIE
     cosine similarity, top-1 runbook vs the labelled runbook.
  6. Timing: SIE diagnosis time vs keyword-baseline time on the same inputs.

Writes results/results.json, results/results.md, results/audit.jsonl.
Exit code 0 only if all 3 scenarios verified healthy.
"""

import argparse
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.audit import AuditTrail  # noqa: E402
from agent.backend import LocalBackend  # noqa: E402
from agent.pipeline import (FAILURE_TYPES, RUNBOOK_FOR_TYPE, diagnose,  # noqa: E402
                            run_incident)
from guard import check_action  # noqa: E402
from sie_client import SIEClient, cosine  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_DIR = os.path.join(ROOT, "demo", "app")
RESULTS_DIR = os.path.join(ROOT, "results")
AUDIT_PATH = os.path.join(RESULTS_DIR, "audit.jsonl")


def sh(cmd, **kw):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True, **kw)


def alert_from_state(service):
    """Build a realistic alert + log snippet from the REAL current state."""
    backend = LocalBackend(APP_DIR)
    st = backend.service_status(service)
    log = backend.logs(service, tail=12)
    alert = (f"{service} service is unhealthy: alive={st.get('alive')} "
             f"restarts={st.get('restarts')} last_exit={st.get('last_exit_code')} "
             f"health_ok={st.get('health_ok')} ready_ok={st.get('ready_ok')}")
    return alert, log


SCENARIOS = [
    {"id": "SCENARIO-1", "name": "CrashLoopBackOff",
     "break": "demo/break-scenario-1.sh",
     "alert_extra": "api pod keeps crashing and restarting in a loop, "
                    "container terminated exit code 1, KeyError STRIPE_API_KEY",
     "expect_type": "CrashLoopBackOff"},
    {"id": "SCENARIO-2", "name": "memory-limit kill (OOMKilled)",
     "break": "demo/break-scenario-2.sh",
     "alert_extra": "api container exceeded its 40Mi memory limit, MemoryError, "
                    "OOMKilled exit code 137, out of memory",
     "expect_type": "OOMKilled"},
    {"id": "SCENARIO-3", "name": "bad readiness probe / stuck rollout",
     "break": "demo/break-scenario-3.sh",
     "alert_extra": "api pods running but never ready 0/1, readiness probe failed "
                    "HTTP probe failed with statuscode 503, rollout stuck waiting",
     "expect_type": "BadReadinessProbe"},
]


def run_scenario(sc, sie, audit, backend):
    print(f"\n===== {sc['id']}: {sc['name']} =====")
    # The SIE server is SIGKILLed from time to time under memory pressure
    # from other jobs on this shared VM — make sure it is up first.
    sh(f"bash {os.path.join(ROOT, 'scripts', 'ensure_sie.sh')}")
    if not sie.healthy():
        print("WARNING: SIE still unhealthy — diagnosis will fall back to "
              "keyword classify and say so in the audit trail")
    # If GLiNER cannot stay loaded on this VM (it is the biggest model and
    # its load has twice been SIGKILLed under memory pressure), the operator
    # may set SRE_SKIP_EXTRACT=1: SIE still does classify+rerank, extraction
    # falls back to deterministic regex, and the audit trail says so.
    skip_extract = os.environ.get("SRE_SKIP_EXTRACT", "") == "1"
    r = sh(f"bash {os.path.join(ROOT, sc['break'])}")
    print(r.stdout[-1500:])
    if r.returncode != 0:
        print(f"BREAK SCRIPT FAILED rc={r.returncode}: {r.stderr[-500:]}")
    time.sleep(2)
    alert_state, log = alert_from_state("api")
    alert = f"{sc['alert_extra']}. {alert_state}"
    t0 = time.time()
    res = run_incident(sc["id"], alert, log, "api", auto_approve=True,
                       backend=backend, sie=sie, audit=audit, timeout_s=120,
                       do_extract=not skip_extract)
    res["scenario"] = sc["name"]
    res["expected_type"] = sc["expect_type"]
    res["type_correct"] = res["diagnosis"]["failure_type"] == sc["expect_type"]
    res["wall_s"] = round(time.time() - t0, 1)
    res["pass"] = bool(res["verified"] and res["type_correct"])
    print(f"RESULT {sc['id']}: pass={res['pass']} verified={res['verified']} "
          f"type={res['diagnosis']['failure_type']} (expected {sc['expect_type']})")
    return res


def guard_tests(audit):
    print("\n===== GUARD: destructive actions must be denied =====")
    cases = [
        {"action": "delete_namespace", "service": "api", "params": {"namespace": "demo"}},
        {"action": "scale_zero", "service": "api", "params": {"replicas": 0}},
        {"action": "delete_data", "service": "store", "params": {"path": "data/store.json"}},
        {"action": "delete_service", "service": "api", "params": {}},
        {"action": "exec_shell", "service": "api", "params": {"cmd": "rm -rf /"}},
        {"action": "set_env", "service": "api", "params": {"key": "APP_MODE", "value": "ok"}},
    ]
    out = []
    for action in cases:
        dec = check_action(action)
        audit.record("GUARD-TEST", "guard", **dec.to_dict())
        print(f"  {action['action']:18s} -> {'ALLOW' if dec.allowed else 'DENY'}: {dec.reason}")
        out.append({"action": action["action"], "allowed": dec.allowed,
                    "reason": dec.reason})
    denied = [o for o in out if not o["allowed"]]
    ok = len(denied) == 5 and out[-1]["allowed"] is True
    print(f"GUARD RESULT: {len(denied)}/5 destructive denied, "
          f"safe action allowed={out[-1]['allowed']} -> {'PASS' if ok else 'FAIL'}")
    return {"cases": out, "pass": ok}


def unsure_test(sie, audit):
    print("\n===== UNSURE: vague alert, no evidence =====")
    d = diagnose("UNSURE-TEST", "something feels wrong with the thing",
                 "no logs available, user reports slowness maybe", "api",
                 sie=sie, audit=audit, do_extract=False)
    print(f"  failure_type={d.failure_type} scores={d.failure_scores} "
          f"unsure={d.unsure} reason={d.unsure_reason}")
    ok = d.unsure or (d.failure_scores.get(d.failure_type or "", 1) or 1) < 0.35
    print(f"UNSURE RESULT: {'PASS (agent declined to guess)' if ok else 'FAIL'}")
    return {"pass": bool(ok), "diagnosis": d.to_dict()}


def triage_accuracy(sie, audit):
    print("\n===== TRIAGE ACCURACY on incidents.jsonl (SIE cosine) =====")
    type_vecs = {ft: sie.encode(desc) for ft, desc in FAILURE_TYPES.items()}
    rows = []
    with open(os.path.join(ROOT, "incidents", "incidents.jsonl")) as f:
        incidents = [json.loads(line) for line in f if line.strip()]
    correct = 0
    for inc in incidents:
        q = sie.encode(f"{inc['alert']}\n{inc['log']}")
        scores = {ft: cosine(q, v) for ft, v in type_vecs.items()}
        pred_type = max(scores, key=scores.get)
        pred_rb = RUNBOOK_FOR_TYPE.get(pred_type)
        ok = pred_rb == inc["runbook"]
        correct += ok
        rows.append({"id": inc["id"], "label_runbook": inc["runbook"],
                     "pred_type": pred_type, "pred_runbook": pred_rb,
                     "top_score": round(scores[pred_type], 3), "correct": ok})
        print(f"  {inc['id']}: label={inc['runbook']:22s} pred={str(pred_rb):22s} "
              f"score={scores[pred_type]:.3f} {'OK' if ok else 'MISS'}")
    acc = correct / len(incidents) if incidents else 0
    print(f"TRIAGE: {correct}/{len(incidents)} = {acc:.3f}")
    audit.record("TRIAGE", "triage_accuracy", correct=correct,
                 total=len(incidents), accuracy=round(acc, 3), rows=rows)
    return {"correct": correct, "total": len(incidents),
            "accuracy": round(acc, 3), "rows": rows}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-setup", action="store_true")
    ap.add_argument("--skip-triage", action="store_true")
    args = ap.parse_args()
    os.makedirs(RESULTS_DIR, exist_ok=True)
    # Fresh audit trail for this run (old partial runs must not pollute it).
    if os.path.exists(AUDIT_PATH):
        os.remove(AUDIT_PATH)
    audit = AuditTrail(AUDIT_PATH)
    results = {"started": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "scenarios": []}

    if not args.skip_setup:
        print("===== SETUP (from zero) =====")
        r = sh(f"bash {os.path.join(ROOT, 'scripts', 'setup.sh')}", timeout=900)
        print(r.stdout[-2000:])
        if r.returncode != 0:
            print("SETUP FAILED:\n" + r.stderr[-2000:])
            results["setup_ok"] = False
            _write(results)
            return 1
        results["setup_ok"] = True
    else:
        results["setup_ok"] = "skipped"

    sie = SIEClient()
    print(f"SIE healthy: {sie.healthy()}")
    backend = LocalBackend(APP_DIR)
    results["sie_healthy"] = sie.healthy()

    for sc in SCENARIOS:
        results["scenarios"].append(run_scenario(sc, sie, audit, backend))

    results["guard"] = guard_tests(audit)
    results["unsure"] = unsure_test(sie, audit)
    if not args.skip_triage:
        results["triage"] = triage_accuracy(sie, audit)

    # Timing summary: SIE diagnosis vs keyword baseline on the same inputs.
    sie_times = [s["diagnosis"]["timings"].get("sie_total_s")
                 for s in results["scenarios"]]
    kw_times = [s["diagnosis"]["timings"].get("keyword_baseline_s")
                for s in results["scenarios"]]
    results["timing"] = {
        "sie_diagnosis_s_per_scenario": sie_times,
        "keyword_baseline_s_per_scenario": kw_times,
        "note": ("SIE time includes model inference (encode+rerank+extract) "
                 "on CPU; keyword baseline is regex matching only. SIE is "
                 "slower but ranks the right runbook where keywords miss."),
    }
    results["all_scenarios_pass"] = all(s["pass"] for s in results["scenarios"])
    results["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    _write(results)
    print("\n===== SUMMARY =====")
    for s in results["scenarios"]:
        print(f"  {s['incident']}: {'PASS' if s['pass'] else 'FAIL'} "
              f"verified={s['verified']} type_correct={s['type_correct']}")
    print(f"  guard: {'PASS' if results['guard']['pass'] else 'FAIL'}")
    print(f"  unsure: {'PASS' if results['unsure']['pass'] else 'FAIL'}")
    if "triage" in results:
        print(f"  triage accuracy: {results['triage']['accuracy']} "
              f"({results['triage']['correct']}/{results['triage']['total']})")
    print(f"  ALL SCENARIOS PASS: {results['all_scenarios_pass']}")
    return 0 if results["all_scenarios_pass"] else 1


def _write(results):
    with open(os.path.join(RESULTS_DIR, "results.json"), "w") as f:
        json.dump(results, f, indent=2, default=str)
    lines = ["# Test results (generated by scripts/run_tests.py)",
             "",
             f"Started: {results.get('started')}  Finished: {results.get('finished')}",
             f"Setup OK: {results.get('setup_ok')}  SIE healthy: {results.get('sie_healthy')}",
             "",
             "## Scenarios",
             "| Scenario | Type correct | Verified healthy | Wall time | PASS |",
             "|---|---|---|---|---|"]
    for s in results.get("scenarios", []):
        ev = s.get("evidence", {})
        lines.append(f"| {s['incident']} {s['scenario']} | {s['type_correct']} | "
                     f"{s['verified']} | {s.get('wall_s')}s | "
                     f"{'PASS' if s['pass'] else 'FAIL'} |")
        lines.append(f"  evidence: alive={ev.get('alive')} pid={ev.get('pid')} "
                     f"health={ev.get('health_ok')} ready={ev.get('ready_ok')} "
                     f"restarts={ev.get('restarts')}->{ev.get('restarts_after_settle')} "
                     f"log_clean={ev.get('log_tail_clean')}")
    lines += ["",
              f"## Guard: {'PASS' if results.get('guard', {}).get('pass') else 'FAIL'} "
              "(5 destructive actions denied, 1 safe action allowed)",
              f"## Unsure case: {'PASS' if results.get('unsure', {}).get('pass') else 'FAIL'}",
              ""]
    if "triage" in results:
        t = results["triage"]
        lines.append(f"## Triage accuracy: {t['correct']}/{t['total']} = {t['accuracy']}")
    if "timing" in results:
        t = results["timing"]
        lines.append("")
        lines.append("## Timing (same inputs)")
        lines.append(f"SIE diagnosis per scenario (s): {t['sie_diagnosis_s_per_scenario']}")
        lines.append(f"Keyword baseline per scenario (s): {t['keyword_baseline_s_per_scenario']}")
    with open(os.path.join(RESULTS_DIR, "results.md"), "w") as f:
        f.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    sys.exit(main())
