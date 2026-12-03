# OOMKilled

## Symptoms
- Pod status `OOMKilled` in `kubectl describe pod` (`Last State: Terminated`,
  `Reason: OOMKilled`, `Exit Code: 137`).
- Container restarts after handling a burst of traffic, a large upload, or a
  batch job; memory graph (if present) climbs to the limit and is cut off.
- Application logs stop abruptly mid-request with no error line (the kernel
  killed the process, the app never got to log anything).
- `kubectl top pod` (if metrics-server is present) shows usage at/near the limit.

## Common causes
- Memory `resources.limits.memory` set too low for the workload's real peak.
- Memory leak: unbounded in-memory cache, unclosed connections, growing list.
- Sudden legitimate spike: large file upload, big query result, cache warm-up.
- No `requests` set, so the scheduler packs the pod onto a node that is already
  nearly full (node-pressure eviction looks similar — check `kubectl describe node`).

## Diagnosis steps
1. `kubectl describe pod <pod>` — confirm `Reason: OOMKilled`, `Exit Code: 137`.
2. Read the limit: `kubectl get pod <pod> -o jsonpath='{.spec.containers[0].resources.limits.memory}'`.
3. Check the container's memory behaviour: does it grow steadily (leak) or spike
   once (peak too high for the limit)?
4. Check node memory pressure: `kubectl describe node <node>` — `MemoryPressure`.
5. Check for a recent change that raised memory use (bigger batch size, new cache).

## Fix
- Short-term (safe): raise `resources.limits.memory` (and `requests.memory` to
  match the steady state) and re-apply.
- Long-term: fix the leak or cap the cache / batch size if usage grows without bound.
- Verify: pod stays `Running` for several minutes under load, no new restarts,
  `kubectl describe pod` shows no OOMKilled in `Last State`, health endpoint 200.

## Keywords
oomkilled, oom killed, out of memory, exit code 137, memory limit, killed,
memory exceeded, container killed, cgroup
