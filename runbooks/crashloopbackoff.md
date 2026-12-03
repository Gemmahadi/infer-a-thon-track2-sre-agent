# CrashLoopBackOff

## Symptoms
- Pod status `CrashLoopBackOff` (or `Error` / `Completed` with restarts climbing).
- `kubectl get pods` shows `RESTARTS` increasing; pod age resets every few minutes.
- `kubectl logs <pod>` shows a panic, traceback, `ModuleNotFoundError`, or
  `exit code 1` / `exit code 2` within seconds of start.
- Liveness probe may also fail because the process never stays up long enough.

## Common causes
- Bad config: missing/wrong env var, missing ConfigMap key, wrong config file path.
- Bad image tag or broken entrypoint/command (`exec: "foo": executable file not found`).
- Application bug: unhandled exception at startup (DB unreachable, port already in use,
  missing secret mount, bad TLS cert).
- Resource limit so low the process is killed at startup (see also OOMKilled runbook).

## Diagnosis steps
1. `kubectl describe pod <pod>` — read `Last State: Terminated`, `Reason`,
   `Exit Code`, and the `Events` section (Failed, BackOff).
2. `kubectl logs <pod> --previous` — the previous container's stdout/stderr is
   where the startup error lives; the current container may have no logs yet.
3. `kubectl get events --sort-by=.lastTimestamp` — correlate the first failure
   with the last change (`kubectl rollout history`, recent `kubectl apply`).
4. Check the image actually exists and the tag is right:
   `kubectl get pod <pod> -o jsonpath='{.spec.containers[0].image}'`.
5. Check env/ConfigMap/Secret referenced by the container are present and complete.

## Fix
- Fix the config value / entrypoint / image tag that the log points at.
- Apply with `kubectl apply -f <manifest>` or `kubectl set env` / `kubectl set image`.
- If the failure started right after a deploy, `kubectl rollout undo` is the
  fastest safe recovery; then fix forward.
- Verify: pod reaches `Running` + `1/1 Ready`, restart count stops climbing,
  HTTP health endpoint returns 200, logs show normal startup lines.

## Keywords
crashloop, crash loop, restarts, exit code 1, panic, traceback, backoff,
container terminated, start failed, imagepullbackoff
