# ImagePullBackOff

## Symptoms
- Pod status `ImagePullBackOff` (or `ErrImagePull`); container never starts.
- `kubectl describe pod` events: `Failed to pull image "…": rpc error: code =
  Unknown desc = failed to pull and unpack image …: not found` or
  `unauthorized: authentication required`.
- No application logs at all — the container image never arrived.

## Common causes
- Typo in the image name or tag (`:latest` moved, tag deleted, `:v1.2.3` never pushed).
- Private registry and the pod has no (or a wrong/expired) `imagePullSecrets`.
- Registry unreachable from the node (network policy, proxy, DNS).
- Rate limit on the registry (Docker Hub anonymous pulls).

## Diagnosis steps
1. `kubectl describe pod <pod>` — read the exact pull error (not found vs
   unauthorized vs network).
2. Verify the tag exists in the registry (registry UI / `docker pull` from a
   machine with access).
3. Check `imagePullSecrets` on the pod and that the referenced Secret exists
   and is of type `kubernetes.io/dockerconfigjson`.

## Fix
- Correct the image tag, or push the missing tag.
- Create/fix the pull secret: `kubectl create secret docker-registry …` and
  reference it in the Deployment.
- Verify: pod leaves ImagePullBackOff, reaches `Running` + `1/1 Ready`.

## Keywords
imagepullbackoff, errimagepull, failed to pull image, image not found,
unauthorized, authentication required, registry
