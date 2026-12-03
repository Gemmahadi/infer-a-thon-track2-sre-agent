# Infer-a-thon 2026 — Track 2: SRE Incident Agent (~3–4 min video)

## Shot list / script

**0:00–0:20 — Hook + what it is**
- Show terminal: `bash scripts/setup.sh` → "all services healthy" (api/worker/store).
- Voiceover: "This is an on-call SRE agent. It watches a real running system,
  reads messy alerts, finds the failure with Superlinked Inference Engine,
  proposes a fix, waits for a human to approve, applies it, and then proves
  the service is healthy again — it never takes the model's word for it."

**0:20–1:00 — Case 1: CrashLoopBackOff**
- Run `demo/break-scenario-1.sh` → api restarts climbing, exit code 1.
- Run the agent: alert in → on screen show classification scores
  (CrashLoopBackOff top), GLiNER extraction (service=api, error=KeyError),
  reranked runbook #1 = CrashLoopBackOff.
- Show the structured patch (set APP_MODE=ok), type APPROVE, apply.
- Show verify: `alive + /healthz 200 + /readyz 200 + restarts stable`.

**1:00–1:40 — Case 2: memory-limit kill (OOMKilled)**
- Run `demo/break-scenario-2.sh` → api dies with MemoryError, restart loop.
- Agent: OOMKilled top, extraction finds "40Mi limit", runbook OOMKilled.
- Approve patch (raise limit 40 → 256 MB), apply, verify healthy + stable.

**1:40–2:10 — Case 3: bad readiness probe / stuck rollout**
- Run `demo/break-scenario-3.sh` → api alive but /readyz 503, deploy stuck.
- Agent: BadReadinessProbe top, runbook bad-readiness-probe.
- Approve patch (PROBE_MODE=ok), apply, rollout completes, verify 200.

**2:10–2:40 — The guard: unsafe action blocked**
- Show a proposed `delete_namespace` / `delete store data` action.
- Guard prints DENY + reason; nothing is applied; the denial is in audit.jsonl.
- "The agent can only propose allowlisted, reversible fixes."

**2:40–3:10 — The unsure case + the measured numbers**
- Vague alert ("something feels wrong") → agent: "I don't know" instead of guessing.
- Numbers on screen (from results/results.md — measured 3 Dec 2026):
  - triage accuracy on 12 historical incidents: **12/12 = 1.000**
  - SIE diagnosis time vs keyword baseline per scenario: **79.2s cold /
    14.9s and 20.0s warm vs <0.01s** (SIE ~1000x slower, buys a calibrated
    "I don't know" — keywords guess on a vague alert, SIE declines)
- "SIE is slower, but it ranks the right runbook where keywords miss."

**3:10–3:30 — How the agent checks its own work + close**
- Show `results/audit.jsonl` (every stage logged) and `results/results.md`.
- "Every fix is verified by the system itself: process alive, HTTP 200,
  restart count stable, log clean. No fix counts without that proof."
- Repo link + "Superlinked has permission to republish this project as an example."

## Recording notes
- Record in one terminal with a large font; keep the SIE server already warm
  (run one diagnosis first) so model loads don't eat video time.
- The harness run (`python3 scripts/run_tests.py`) reproduces all three cases
  unattended; for the video, run the break scripts + agent CLI by hand so the
  approval typing is visible.
- Do NOT record the SIE server log or any proxy env file contents.
