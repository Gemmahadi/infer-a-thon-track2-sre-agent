# Stuck Rollout (other causes)

## Symptoms
- `kubectl rollout status` never completes; new pods are Pending, or the
  deployment shows `ProgressDeadlineExceeded`.
- `kubectl get pods` shows new pods stuck in `Pending` or `ContainerCreating`.
- `kubectl describe deployment` shows `ReplicaSet ... has timed out progressing`.

## Common causes
- Image pull failure: wrong tag, private registry without `imagePullSecrets`,
  registry unreachable (`ImagePullBackOff` / `ErrImagePull`).
- Unschedulable: `0/3 nodes are available: insufficient cpu/memory`, node
  selectors / taints / affinity that match no node.
- `maxUnavailable: 0` + `maxSurge: 0` with a PodDisruptionBudget blocking eviction.
- Quota exceeded in the namespace.

## Diagnosis steps
1. `kubectl describe pod <new-pod>` — `Events` names the blocker (FailedScheduling,
   Failed to pull image, FailedMount).
2. `kubectl get events --sort-by=.lastTimestamp` for the namespace.
3. `kubectl describe rs <replicaset>` — the ReplicaSet's own events.
4. Check the image exists: `kubectl get pod -o jsonpath='{.spec.containers[0].image}'`
   and try pulling it from a machine with registry access.

## Fix
- Fix the image tag / pull secret / node selector / resource request that blocks
  scheduling, or scale the cluster / raise the quota.
- Apply, watch `kubectl rollout status`; if the change itself was wrong,
  `kubectl rollout undo`.
- Verify: rollout completes, all pods `1/1 Ready`, old ReplicaSet scaled to 0.

## Keywords
rollout stuck, progressdeadlineexceeded, imagepullbackoff, errimagepull,
unschedulable, insufficient cpu, insufficient memory, pending, containercreating,
failedscheduling
