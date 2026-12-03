# Bad Readiness Probe / Stuck Rollout

## Symptoms
- New pods stay `0/1 Running` (not Ready) forever; `kubectl rollout status`
  hangs at "Waiting for deployment ... to complete" and eventually times out.
- Old ReplicaSet keeps serving; new ReplicaSet pods exist but never become Ready.
- `kubectl describe pod` shows `Readiness probe failed: HTTP probe failed with
  statuscode: 404` (or 500, or `connection refused`) repeating.
- Service has no endpoints for the new pods (`kubectl get endpoints` empty or
  only old pods) — traffic never shifts.

## Common causes
- Probe path wrong: `/health` vs `/healthz` vs `/readyz`, or the app changed its
  endpoint and the manifest was not updated.
- Probe port wrong (app listens on 8000, probe hits 8080).
- App startup slower than `initialDelaySeconds` / probe too aggressive
  (`periodSeconds` too small, `failureThreshold` too low).
- App binds to `127.0.0.1` only, or depends on a downstream service that is not
  up yet, so the endpoint returns 500 during startup.

## Diagnosis steps
1. `kubectl describe pod <pod>` — read the exact probe failure line
   (path, port, status code) in `Events`.
2. `kubectl exec <pod> -- curl -s -o /dev/null -w '%{http_code}' http://localhost:<port><path>`
   — reproduce the probe by hand from inside the pod.
3. Compare the probe definition (`kubectl get deploy <d> -o yaml`, `readinessProbe`)
   against the app's actual routes (code / `--help` / docs).
4. `kubectl rollout history deployment/<d>` — did the probe change in the last rollout?

## Fix
- Fix the probe path/port to match the app's real health endpoint, or fix the app
  so the endpoint answers 200.
- If startup is genuinely slow, raise `initialDelaySeconds` / `failureThreshold`.
- Apply, then `kubectl rollout status deployment/<d>` until it reports success.
- Last resort: `kubectl rollout undo deployment/<d>` to restore the previous
  working ReplicaSet.
- Verify: new pods `1/1 Ready`, rollout status `successfully rolled out`,
  service endpoints include the new pods, HTTP 200 on the health endpoint.

## Keywords
readiness probe failed, probe failed, not ready, 0/1, rollout stuck, waiting for
deployment, http probe failed, statuscode 404, endpoints, unready
