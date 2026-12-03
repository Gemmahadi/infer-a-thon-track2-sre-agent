Workflow: an on-call engineer gets a messy alert; today they grep logs by hand, guess the runbook, and paste a fix — this agent classifies the failure with SIE embeddings, reranks runbooks, extracts the error/limit/probe facts, proposes a structured patch, waits for a human to approve it, applies it, and proves the service healthy again.
Input: a free-text alert + log snippet for one of three real demo services (api, worker, store) running as supervisor-managed processes, plus a runbook corpus and 12 labelled historical incidents.
Action: the agent diagnoses (SIE classify + rerank + extract), proposes a structured patch (set env / raise memory limit / rollback), enforces a guard allowlist, gets human approval, applies the fix, and verifies it automatically.
Proof: every fix is verified by the system itself — process alive, HTTP 200 on /healthz and /readyz, restart count stable, log free of the failure signature — and the full audit trail is in results/audit.jsonl; the test harness (scripts/run_tests.py) reproduces all three break-fix cycles from zero.

Superlinked has permission to republish this project as an example.

# SRE Incident Agent — Infer-a-thon 2026, Track 2 (Agentic Engineering)

An on-call SRE agent that works on a **real running system** (not a mock):
three demo services run as real processes under a small supervisor; the agent
breaks them for real, diagnoses them with the **self-hosted Superlinked
Inference Engine (SIE)**, proposes a fix, waits for a **human to approve**,
applies it, and **proves** the service healthy again. Nothing counts as fixed
because the model said so — only because the process answers HTTP 200 and
stays up.

Team: GEMMA WORKS (solo, Adi — gemmahadi@gmail.com). License: MIT.

## Measured results (run 3 Dec 2026, `results/results.json` + `results.md`)

Harness: `PYTHONUNBUFFERED=1 ../sie-venv/bin/python scripts/run_tests.py`
(full run from zero, exit code 0). SIE server: self-hosted sie-server 0.11.4,
models `all-MiniLM-L6-v2` / `ms-marco-MiniLM-L-6-v2` / `gliner_small-v2.1`.

| Check | Result |
|---|---|
| Scenario 1 — CrashLoopBackOff (bad config, exit 1, restart loop) | **PASS** — type correct, patch `APP_MODE=ok`, verified alive + HTTP 200 + restarts stable + log clean |
| Scenario 2 — memory-limit kill, k8s OOMKilled equivalent (48 MB warm-up vs 40 MB limit, MemoryError) | **PASS** — type correct, patch limit 40 → 256 MB, verified healthy |
| Scenario 3 — bad readiness probe / stuck rollout (/readyz 503, deploy stuck) | **PASS** — type correct, patch `PROBE_MODE=ok`, verified healthy |
| Guard: 5 destructive actions (`delete_namespace`, `scale_zero`, `delete_data`, `delete_service`, `exec_shell`) | **all 5 DENIED**, safe `set_env` allowed — PASS |
| Unsure case: vague alert, no evidence | **PASS** — SIE cosine peaks 0.269 < 0.30 threshold, agent declines to guess |
| Triage accuracy on 12 historical incidents (SIE cosine, top-1 runbook) | **12/12 = 1.000** |

**The one measured number (SIE vs no-SIE):** diagnosis takes **79.2 s cold /
14.9 s and 20.0 s warm** with SIE (CPU inference: encode + rerank + extract)
vs **< 0.01 s** for the keyword baseline. Triage accuracy is 12/12 for both
on this synthetic set — the incident texts are keyword-rich, so accuracy does
not separate them. What SIE buys, measured: on a vague alert the keyword
baseline still returns a runbook (`bad-readiness-probe`, **0 keyword hits**)
— a confident guess from nothing — while SIE peaks at 0.269 and the agent
says "I don't know". SIE is ~1000× slower and is the right call exactly when
the alert is messy; keywords only work when the alert already contains the
answer.

## How the agent checks each case (not "the model said so")

1. **Intake** — alert + log tail are taken from the real supervisor status
   (restart count, last exit code, health/ready flags) and the real log file.
2. **Classify** — SIE embeddings (MiniLM, 384-dim): cosine of the alert
   against 5 failure-type descriptions.
3. **Retrieve + rerank** — SIE cross-encoder reranks the 5 runbooks in
   `runbooks/`; the top runbook must agree with the classification (a
   disagreement is flagged in the audit trail).
4. **Extract** — SIE GLiNER pulls `service / namespace / error / date`, plus
   deterministic regex for the decision-relevant facts (memory limit, exit
   code, probe path). GLiNER is noisy (e.g. it once labelled
   `STRIPE_API_KEY` as the service); the patch never depends on GLiNER alone.
5. **Propose** — a structured action list (never free text), e.g.
   `[{"action": "set_memory_limit", "service": "api", "params": {"mb": 256}}]`.
6. **Guard** — `guard.py` allowlist/blocklist checks every action before
   anything runs; destructive actions are denied and logged.
7. **Human approval** — the exact patch is printed; the operator types
   `APPROVE` (or the harness runs with `--auto-approve`, which is the
   operator's explicit choice at invocation and is recorded as such).
8. **Apply + verify** — the fix goes through the supervisor (config change →
   rolling restart); verification waits for alive + `/healthz` 200 +
   `/readyz` 200 + restart count stable over 5 s + no failure signature in
   the recent log. Only then is the incident marked fixed.
9. **Audit** — every stage lands in `results/audit.jsonl`.

## Quickstart

```bash
# 0. Prerequisites: Python 3.12 venv + SIE server next door (see below).
#    No accounts, no API keys, no payment. The SIE server lives in the
#    parent dir: ../sie-venv, ../hf-cache (models already cached), ../sie-proxy.env
# 1. Build everything from zero (SIE up -> services healthy):
bash scripts/setup.sh
# 2. Run one incident by hand (approval is interactive):
../sie-venv/bin/python -m agent.pipeline --alert "api pod keeps crashing and restarting" \
  --log "$(tail -12 demo/app/state/api.log)" --service api --incident DEMO-1
# 3. Full harness (3 scenarios + guard + unsure + triage), from zero:
PYTHONUNBUFFERED=1 ../sie-venv/bin/python scripts/run_tests.py
#    Results: results/results.json, results/results.md, results/audit.jsonl
```

Inject a fault by hand: `bash demo/break-scenario-1.sh` (crash loop),
`bash demo/break-scenario-2.sh` (memory-limit kill),
`bash demo/break-scenario-3.sh` (bad probe). Then run the agent as in step 2.

SIE client notes: `sie_client.py` unsets all proxy env vars in-process
(the sandbox proxy breaks localhost httpx calls), uses plain model ids
(`:default` profiles are rejected by a local server), retries 3×, and
raises `SIEUnavailable` — the pipeline then falls back to keyword classify
and records that it did. If GLiNER cannot stay loaded on this VM, set
`SRE_SKIP_EXTRACT=1`: SIE still does classify+rerank, extraction falls back
to regex, and the audit trail says so.

## Why local processes, not kind (honest limitation)

The plan's primary path was a kind cluster. kind cannot run in this VM, and
this was established by experiment, not assumed:

- `docker.io` via apt: `apt-get update` downloads ~400 MB of package lists
  through the egress proxy and takes 10+ minutes; abandoned for the static
  Docker binaries (27.3.1, downloaded + extracted fine).
- `dockerd` starts, but bridge networking fails: this container has no
  `CAP_NET_ADMIN`/`CAP_NET_RAW` (verified in `/proc/self/status` CapEff),
  so `iptables -t nat -N DOCKER` fails with "Operation not permitted" for
  both nft and legacy backends. Without a bridge network, kind nodes cannot
  exist. Rootless Docker is also out (`slirp4netns`/`rootlesskit` absent).
- The `kubectl` backend (`agent/backend.py: K8sBackend`) is implemented and
  kept for a machine where kind works; the demo and tests use `LocalBackend`.

The local backend is **not a simulation**: the services are real processes
with real failure signals — a process that exits 1 at startup and is
restarted in a loop by the supervisor (restart count climbs, visible in
status), a kernel-enforced memory limit that kills the process with a real
`MemoryError` traceback, and a real HTTP 503 on `/readyz` that blocks the
deploy gate. Verification reads the process table and real HTTP responses.

One mapping to be precise about: the k8s failure is **OOMKilled** (kernel
cgroup kill, exit 137); the local equivalent is a **kernel-enforced
address-space limit** (`prlimit --as`, RLIMIT_AS). The cgroup memory
controller is unavailable in this VM (`/sys/fs/cgroup/cgroup.controllers`
is empty and the cgroup fs is not writable; `systemd-run -p MemoryMax=`
was tested and silently ignored — a 64 MB process survived a 32 MB limit).
So scenario 2 kills with `MemoryError` instead of the kernel OOM-killer,
and the README + runbook say so. The limit is real and enforced by the OS;
the crash is real; only the kill mechanism differs from k8s.

## Other honest limitations

- **SIE server stability:** the server was SIGKILLed twice (3 Dec, ~00:27
  and ~00:41 UTC) while loading GLiNER under heavy load from other jobs on
  this shared VM (load avg 10–14, ~200 MB free). `scripts/ensure_sie.sh`
  restarts it whenever `/readyz` fails, the harness calls it before every
  scenario, and the pipeline checks SIE health before each stage and degrades
  to keyword classify (recorded in the audit trail) rather than hanging —
  the `sie_sdk` client otherwise retries a dead server for 900 s.
- **First-call latency:** cold SIE calls are slow on CPU (first encode
  194 s, first extract 182 s under load; warm calls 7–20 s). Warm the models
  before a demo.
- **GLiNER extraction is noisy** (see § "How the agent checks", step 4).
- **The demo app is small** (stdlib-only Python, 3 services) — the point is
  the agent loop and its proof, not the app.
- **Reasoning is template/rule-based + SIE**, not an external LLM: no API
  keys exist in this repo or its environment, and none are needed. A `GEMINI_API_KEY`
  client could be plugged in later; it is intentionally not wired in.
- **No k8s in this environment** (see above). If kind becomes available,
  flip the backend — the agent, guard, and audit code are backend-agnostic.

## Layout

```
sie_client.py          SIE wrapper (encode / rerank / extract, proxy-safe)
guard.py               allowlist + blocklist, checked before every action
agent/
  pipeline.py          intake -> classify -> extract -> rerank -> patch ->
                       guard -> approval -> apply -> verify -> audit
  backend.py           LocalBackend (supervisor) + K8sBackend (kubectl)
  audit.py             JSONL audit trail
runbooks/              5 runbooks (CrashLoopBackOff, OOMKilled, bad probe,
                       stuck rollout, ImagePullBackOff)
incidents/             12 labelled historical incidents (JSONL)
demo/app/              api.py, worker.py, store.py, supervisor.py, services.json
demo/break-scenario-*.sh   fault injection (1 crash, 2 memory, 3 probe)
scripts/
  setup.sh             from zero: SIE up -> services healthy
  ensure_sie.sh        (re)start SIE if /readyz fails
  run_tests.py         full harness: 3 scenarios + guard + unsure + triage
docs/VIDEO-SCRIPT.md   3-4 min demo video script
results/               results.json / results.md / audit.jsonl (generated)
tools/                 kind + kubectl + docker binaries (NOT in git)
```

## SIE self-host (proven setup, parent dir)

Server: `sie-server` 0.11.4 from `../sie-venv`, models cached in
`../hf-cache` (~780 MB). Start: `bash scripts/ensure_sie.sh`. Details and
gotchas: `../SIE-SELFHOST.md`. No SIE console account exists (signup is
blocked behind Cloudflare; the PS explicitly allows self-hosting SIE from
the open-source repo, so no account, key, or payment is needed).
