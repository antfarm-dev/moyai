# Disposable two-session broker test

This is a draft for a user-operated GitOps test, not a deployable approval to run it. The required live acceptance test is described in `specs/001-substrate-workspace-provider/quickstart.md` in the parent workspace. The generated resources have not been validated against the live cluster.

## Prerequisites and blocking checks

1. Verify that the Substrate API enforces a control identity restricted to this test's unique atespace, including a negative authorization check. The latest read-only inspection found no explicit authorization flag and could not inspect three external environment sources; the handoff reported authorization disabled. Do not deploy the broker until effective configuration and enforcement are verified.
2. Verify the live API and router Service selectors, target ports, network policy implementation, DNS routing, projected token audience and trust bundle. The renderer uses `api.ate-system.svc:443` and `atenet-router.ate-system.svc:443`, with egress to pod ports 443 and 8443. These are based on historical fleet manifests, not a live Service inspection.
3. Supply a dedicated snapshot prefix and confirm the test identity's access. The broker currently hard-codes `s3://ate-snapshots/<atespace>/` and selects workers labeled `app.kubernetes.io/part-of=ax-layer`; verify these against the deployment before use. The broker has a projected upstream credential, so network policy alone is not a substitute for scoped Substrate authorization.
4. Arrange an image builder and a user-operated Argo CD application and sync. The historical fleet configuration uses `registry.ax.local:5000` and a Kaniko build workflow; the prior POC also used registry service address `10.43.250.50:5000`. A read-only registry `/v2/` reachability check succeeded on 2026-12-04, but current registry availability and node pull configuration must be confirmed. No images have been built or pushed from this workspace. Confirm the guest worker can pull the guest digest.

An operator with read access to the API deployment and its referenced ConfigMaps and Secrets can run `python integration/substrate_poc/verify_api_authz.py`. It prints only `enabled`, `disabled`, or `unknown`, not configuration values. It checks the deployment's explicit command, arguments and environment sources; it cannot establish the running process state, external admission mutations, or authorization policy enforcement. The operator must still verify actual scoped access and denial independently. The agent does not need Secret read permission for the operator to run this check.

## Image build contexts

The broker and guest Dockerfiles use their own directories as build contexts. The driver Dockerfile uses the Moyai checkout root because it copies the actual provider. For example, from the checkout root, using a builder compatible with Dockerfile syntax and a registry selected by the operator:

```sh
docker build -t "$BROKER_IMAGE_TAG" integration/substrate_poc/broker
docker build -t "$GUEST_IMAGE_TAG" integration/substrate_poc/guest
docker build -f integration/substrate_poc/driver.Dockerfile -t "$DRIVER_IMAGE_TAG" .
```

Push each image using the operator's registry workflow, then obtain its immutable `name@sha256:…` digest from the registry. The renderer rejects mutable tags. Top-level Python dependencies are version-pinned, but transitive dependencies are not locked; a build is not yet reproducible or verified.

Alternatively, `python integration/substrate_poc/render_build.py --registry 10.43.250.50:5000 --tag test-<unique-hex> > build-resources.json` renders two draft Kaniko Jobs and their source ConfigMaps in the existing `ax-build` namespace. The input tag requires 6–32 lowercase hex digits after `test-`. Each resource is annotated with a SHA-256 of its canonical source-file map. An init container materializes projected source symlinks as regular files on an `emptyDir` before Kaniko starts. Review the included source, build permissions, network policies, capacity, and registry destination before a separate user-operated build sync. These Jobs push tags, so record and verify the registry's resulting immutable digests before rendering the test resources. The Jobs have not been validated in the cluster.

The handoff records the previously tested guest image `10.43.250.50:5000/moyai-poc/guest@sha256:161e9fb519f7f7b4198284d218990b450666a8d49ae46e3ae82895b1aec8c763`. On 2026-12-04 the registry returned its manifest and all four Python files in its application layer matched the current guest source byte-for-byte. This supports source correspondence, but is not independent proof of build provenance, dependency integrity or present worker pull access. The multi-principal broker and current driver require new builds.

## Credentials and identities

Provision the Secret through the existing secret workflow, not in Git or command output. It must contain `session-a-token`, `session-b-token`, `operator-token`, `guest-signing.pem`, `tls.crt`, and `tls.key`. The three bearer tokens must be nonempty and distinct. `guest-signing.pem` must be an Ed25519 private key accepted by the broker and guest. The broker's serving certificate must be trusted by the certificate provided to the driver and have a subject alternative name for `moyai-substrate-test-broker` (the URL used by the driver). The renderer currently uses `tls.crt` for both the served certificate and client CA: use a certificate chain arrangement that satisfies both, and verify it before deployment. No token or key values belong in evidence reports.

The driver uses workspace keys `session-a` and `session-b`; actor names must be `<prefix>-<first 24 hex characters of SHA-256(workspace key)>`. The lowercase Kubernetes-style prefix can be at most 38 characters. Choose a unique atespace in the format `moyai-poc-` plus 12 lowercase hexadecimal characters. The generated broker has a 30-minute deadline and retains ownership state only in memory; a restart, timeout, ambiguous create or ambiguous delete requires manual reconciliation. The driver has a 20-minute deadline and waits at most 120 seconds for an authenticated template check.

## Render and operate

After the blocking checks, render with immutable image digests and review the output before placing it in the user's fleet repository:

```sh
python integration/substrate_poc/render_gitops.py \
  --broker-image "$BROKER_IMAGE_DIGEST" --guest-image "$GUEST_IMAGE_DIGEST" \
  --driver-image "$DRIVER_IMAGE_DIGEST" --atespace "$ATESPACE" \
  --actor-a "$ACTOR_A" --actor-b "$ACTOR_B" --secret-name "$SECRET_NAME" > test-resources.json
python integration/substrate_poc/render_cleanup.py \
  --driver-image "$DRIVER_IMAGE_DIGEST" --secret-name "$SECRET_NAME" > cleanup-job.json
```

Keep `cleanup-job.json` out of the initial sync. The user registers and syncs the reviewed test resources, observes both jobs, and retains nonsecret output and image digests. Only while the same broker is alive, the user may separately sync the cleanup job: it requests UID-guarded deletion of each confirmed actor before requesting shared-resource deletion. It stops without retrying on any unconfirmed outcome. A failed or partial test, missing actor, broker restart or lost response may prevent cleanup; reconcile the actual resource identities and ownership manually rather than blindly resubmitting deletes. Confirm removal before user-operated GitOps teardown. The available read-only credential may not currently be able to observe all required resources.
