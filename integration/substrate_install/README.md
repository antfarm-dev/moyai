# Moyai on Antfarm k3s / Agent Substrate

Target: **https://litellm.antfarm.dev/moyai/**. The existing LiteLLM `/`, `/ui`,
`/v1` and `/responses` routes remain unchanged. Gateway API's longer `/moyai`
prefix routes to a separate trusted application pod in namespace `moyai`.

Status: implementation and offline render tests, **not a qualified installation**.
Do not expose it until the operator prerequisites and live gates below pass.
Routine deployment is automatically reconciled from Git by Argo CD. Root-controller
bootstrap and privileged Substrate provisioning remain explicitly reviewed actions.

## Architecture and boundaries

- The existing single-pod Helm topology runs API, coordinator, broker, worker,
  activation and reverse proxy as separate non-root processes/containers.
- Private installation state is on a Longhorn PVC. PostgreSQL is a dedicated
  CNPG `Cluster/pg` in namespace `moyai`; the chart's bundled PostgreSQL is disabled.
  The chart still runs Temporal against that cluster using its own role/databases.
  Do not scale the application pod; it has shared exclusive installation state.
- The worker talks directly to Substrate v1 via a projected, rotating audience
  token and verified service TLS, and to the router via projected pod mTLS.
  Only worker and installation initialization mount these credentials and the
  guest signing key. Kubernetes API automount remains disabled; no cluster RBAC
  or elevated Substrate provisioner credential is shipped in the application.
- The worker identity is `user:system:serviceaccount:moyai:moyai-worker`.
  An independently provisioned atespace has exactly that explicit editor binding.
  Every control call verifies its pinned atespace UID, token subject, and policy.
  **Global administrators and system identities retain inherited access.** The
  accepted name/UID race in `ResumeActor` is not an atomic identity fence.
- Actors are bound to both authorized workspace scope and session ID. Saved
  references are checked before preparation, product file operations and keepalive.
  Missing actors and uncertain allocation fail closed; they do not become empty
  replacement workspaces. Immutable S3 receipts survive worker restarts.
- Guests get a public signing key only and read their actor UID from the
  Substrate system-info volume at `/run/moyai/uid`. They do not receive the model
  credential, object-storage credential, worker token, or private signing key.
  The template uses the existing `gvisor-large` pool and grants **no actor egress
  policy** in this initial synthetic-shell rollout. Network-dependent repository
  cloning/package installation is not enabled yet. Substrate uses hostname egress
  policies, not Kubernetes CIDR rules; any later reviewed allowlist and actual
  private/metadata denial must be validated live.
- Full snapshots, migration/restore, browser/desktop tooling, per-user resource
  quotas and automated actor garbage collection are **not qualified** by this
  rollout. Preserve S3 allocation receipts and signing/template generations; do
  not delete old actors or keys without inventory and explicit UID reconciliation.

## 1. Build the exact source

The fork's `Antfarm Substrate installation images` workflow builds linux/amd64:

- `ghcr.io/antfarm-dev/moyai-substrate:sha-<full-source-sha>`
- `ghcr.io/antfarm-dev/moyai-substrate-guest:sha-<full-source-sha>`

It runs the existing application image smoke check and a real signed-guest
container smoke check **before** pushing each image, and uploads immutable image
references in `image.json`. A successful build is not a real model/Substrate test.
Pin digests from those artifacts, not mutable tags. Keep GHCR packages private.
The existing **antfarm/ghcr-pull-secret** can read both private Moyai repositories
(authenticated manifest reads returned200 with matching digests). The GitOps
private-registry base reuses it; no new GitHub key or public-package change.
See the private registry section below. Never assume pod `imagePullSecrets`
configures Substrate: its current atelet path is anonymous and the guest is
instead mirrored by digest to the existing network-private internal registry.

## 2. Operator-managed secrets and storage

Create these 1Password items in vault `antfarm.dev`. Their field names become
Secret data keys. No values belong in Git, generated artifacts or terminal output.
The cluster's existing Connect operator performs synchronization; a locally
signed-in `op` CLI is not required. `OnePasswordItem` references are deployment
resources, not manually maintained Secrets.

The canonical fleet definition is **apps/moyai/moyai-app.yaml**, discovered by
`vector-gitops`. It has automatic sync, self-healing and pruning with persistent
state protection. No individual item applies or repeated Argo UI syncs are needed.
Its initial Git source is `apps/moyai/infrastructure`; this combines database
and private-image dependencies without enabling a web route or incomplete workload.
A later reviewed Git commit replaces the spec in that same file with the full
rendered Helm/resources definition once all inputs exist. No second Argo owner.

The existing parent currently discovers only LiteLLM and is itself not Git-owned.
The companion fleet patch adds an explicit allowlist for LiteLLM, Moyai and the
parent's own manifest (not a broad scan of all apps). **After that patch is merged,
the existing parent configuration needs one bootstrap update** to see the new
filter. It cannot discover a filter change in a file outside its current filter.
Afterward both root configuration and the Moyai lifecycle reconcile from Git.
Do not patch a live parent to the new filter before the new main manifests exist.

| Item / Secret | Required keys |
| --- | --- |
| `moyai-runtime` | `LITELLM_API_KEY`, `WORKSPACE_PASSWORD` |
| `moyai-s3` | `accessKey`, `secretKey` from the dedicated MinIO account |
| `moyai-temporal` | `username` = `temporal`, `password` = a dedicated random password |
| `moyai-substrate-signing` | `signing-key.pem`: Ed25519 PKCS8 private key |
| `moyai-pg-backups` | Syncs the fleet's existing `langfuse-pg-backups` item (`accessKeyId`, `secretAccessKey`); no new manual backup item |

**The earlier four-field `moyai-database` item is obsolete for this CNPG path.**
Do not generate an administrator password or hand-build `MOYAI_DATABASE_URL`.
CNPG creates and owns `pg-app` (including its correctly encoded `uri`); the chart
maps that directly to `MOYAI_DATABASE_URL`. CNPG's bootstrap application owner is
`moyai`, while a managed, non-superuser role `temporal` owns only the separate
`temporal` and `temporal_visibility` Database CRs. No application superuser access
is enabled. The 1Password Temporal item needs exactly matching username/role.

### CNPG database dependencies (automatic GitOps reconciliation)

The canonical **moyai-app.yaml** currently targets
`apps/moyai/infrastructure`. The included database-only base
`apps/moyai/database-prerequisites` has nine objects: namespace, three item references
(signing/Temporal/existing backups), the CNPG Cluster, two Temporal Database CRs,
a ScheduledBackup and the database management NetworkPolicy. Another15 objects
manage private-image access and11 provide isolated Substrate bootstrap, for35
initial infrastructure objects total. This
source does **not** create Moyai/Temporal workloads, web route or runtime/S3 refs.
Remaining workload inputs are release gates in Git, not manual sync stages.
Namespace, credential references, Cluster/Databases, backup schedule and retained
DB policy have explicit prune/delete protection even though the app auto-prunes.

The Cluster follows current fleet conventions: PostgreSQL `18.6-system-trixie`,
Longhorn 20 GiB, **one instance (not HA)**, `max_connections=200`, WAL compression,
and MinIO in-tree Barman backups under **`s3://pg-backups/moyai`**, daily at
03:45 with three-day retention and an immediate first backup. Cluster and database
resources have `Prune=false,Delete=false`; database reclaim policy is `retain`.
This matches CNPG **1.30.1**. In-tree Barman is removed in 1.31; move to the Barman
plugin before that operator upgrade, not as part of this application rollout.

The renderer caps Moyai role pools at four connections and Temporal persistence
pools at five (two idle) per store/service. With the current single-pod role
layout this leaves headroom under the cluster's 200-connection limit for
maintenance and migrations; re-budget before enabling more roles/replicas.

Both Moyai PostgreSQL clients and Temporal verify the CNPG server certificate
and hostname. Only `pg-ca`'s **ca.crt** is projected into their pods, never ca.key.
Temporal's schema tool uses `SQL_TLS*` flags/environment; the pinned server's
configuration uses `SQL_TLS_ENABLED`, `SQL_CA`, `SQL_HOST_VERIFICATION` and
`SQL_HOST_NAME`. The CNPG pg_hba rules reject plaintext connections.

Its pod-scoped policy preserves operator access on 8000 and instance traffic,
DNS, MinIO and the exact observed API Service `10.43.0.1:443` / control-plane
endpoints `192.168.2.220–222:6443`. Recheck these addresses before sync; no API
permission or API-token mount is added to the Moyai application.

Before full rollout, verify Cluster Ready, generated pg-app, managed Temporal
role reconciliation, both Database CRs ready, verified-TLS SQL connections and
role separation, and a completed backup. Rehearse restore into a **new** CNPG
cluster before declaring recovery qualified; do not overwrite the source or
reuse its archive prefix for a new writer. No database/schema checks are claimed
from dry-run admission alone. A password rotation needs the documented
maintenance/restart procedure because running containers keep their old env;
changing a Secret is not a zero-downtime rotation guarantee.

Use a dedicated bucket and least-privilege MinIO identity with access to
`moyai/product/*`, `moyai/native/*`, and `moyai/substrate/*`. Verify conditional
`PutObject` with `If-None-Match: *` on receipt objects; pending and confirmed
receipts must not be overwritten or expired by a lifecycle policy. Existing
preflight also verifies a private object round-trip. Back up the bucket/PVC/DB
and private signing key; an actor alone is not a database or application backup.

Use a dedicated scoped LiteLLM key, not the master key, authorized for the chosen
Responses-capable model. `gpt-6.1-sol` is present in fleet config, but key access,
streaming and tool calls must be verified; model listing alone is insufficient.
The app uses `https://s3.antfarm.dev` and bucket `moyai` from nonsecret config.
Helm maps `moyai-s3/accessKey` and `secretKey` directly to the standard S3 credential
environment variables; never duplicate those credentials into `moyai-runtime`.
Legacy installations can still keep storage credentials in runtimeSecret when
`objectStorageSecret` is empty. The database-only Git source excludes both
runtime and app-storage item references until the full release.

The generated network policy allows only local services, DNS, Substrate, LiteLLM
and MinIO, plus the Istio gateway namespace and exactly `192.168.2.245/32:443`
for the public broker-origin activation probe. That LAN address matched local DNS
on 2026-12-10; recheck pod DNS and gateway routing, and override
`--broker-egress-ip` if it changes. No general LAN/public egress is granted. Add reviewed explicit egress if enabling other integrations later.

## 3. Isolated Substrate provisioning through GitOps

The **substrate-provisioning/** base in infrastructure/ is the default path.
It runs a one-shot Job in **ate-system** as the existing
**substrate-bootstrap-owner**, NEVER as moyai-worker. It uses a pinned, already
smoke-tested private runtime with reviewed ConfigMap modules; no network package
installation, binary download or global authorization-policy rewrite is needed.

It waits for the exact guest mirror Job to complete and for the signing item.
The bootstrap identity has new Kubernetes grants only to GET the named signing
Secret, GET the named mirror Job and GET/PATCH one public receipt ConfigMap.
No new cluster roles, broad Secret reads or worker privilege escalation.
Private signing material stays in memory; only its derived public key enters the
template. Both API transports verify TLS; projected tokens have their respective
Kubernetes/Substrate audiences, and the Substrate token subject is checked.

Before EACH creation RPC the Job CAS-patches a persistent public intent into
**ate-system/moyai-substrate-state**. Job retries are disabled. A lost acknowledgement
or interrupted attempt leaves phase=pending and blocks automatic retries/adoption.
Success records phase=complete with atespace/template UIDs. Reruns of a completed
generation only verify identity/definition, never recreate missing resources.
Signing-key/image changes fail as a different generation requiring explicit review.
Argo retains the receipt and ignores only its state.json data field, so self-heal
cannot reset the intent. A differing receipt UID/resourceVersion stops writes.

The created policy has ONLY **user:system:serviceaccount:moyai:moyai-worker** as
explicit editor. Global/system/bootstrap administrators retain inherited access
under the operator-approved exclusive-atespace model. Template uses the internal
verified guest digest, projected actor UID, signed guest/wakeup probe, gvisor-large,
1CPU/2GiB and no golden egress policy. No Actor creation/deletion is performed.
A completed receipt proves resource identities, not real guest or web readiness.

After operator-reviewed bootstrap delivery, inspect ONLY public state:

```sh
kubectl --context fleet -n ate-system get configmap moyai-substrate-state \
  -o jsonpath='{.data.state\.json}' | jq
```

Confirm phase=complete and save result.atespace_uid/template/template_uid for the
full release review. If pending, inspect the actual server identities before any
recovery. **Never erase/reset the receipt or delete/recreate the atespace.** The
pure renderer `substrate_bootstrap.resources(recovery_uid="<verified UID>")`
produces an explicit reviewed recovery Job with a new recipe name. It requires
the recorded plan/known UID to match and does not overwrite a differing policy.
If policy creation was interrupted and no policy exists, reconcile that exact
partial state separately; recovery is not an automatic repair loop.

### Manual plan/creation helper (operator escape hatch, not the normal flow)

Do not run it concurrently with the GitOps Job. Generate the Ed25519 private key through the secret-management workflow. Extract
its raw 32-byte public key as base64 without printing the private key. From an
approved environment with the pinned dependencies, render a nonsecret plan:

```sh
python -m integration.substrate_install.provision \
  --atespace moyai-local \
  --worker-identity user:system:serviceaccount:moyai:moyai-worker \
  --guest-image "$VERIFIED_GUEST_IMAGE_DIGEST" \
  --public-key "$PUBLIC_KEY_BASE64" > /tmp/moyai-substrate-plan.json
```

Review the worker selector, resource sizes and network policy. Adding `--apply`
and `--api-url`, `--ca-file`, `--token-file` performs create-only provisioning
using an operator-supplied elevated identity. Do not put this identity into an
application Secret. The tool refuses to adopt an existing atespace unless
`--expected-uid` is supplied, refuses policy/definition differences, and never
retries an uncertain mutation or deletes resources. On partial failure inspect
server identities and reconcile manually. Save the returned nonsecret atespace
UID and versioned template name. Different guest image/key means a new template.

The router currently permits only
`spiffe://cluster.local/ns/ax-system/sa/ax-server`. Propose a separate, reviewed
fleet patch to `infra-apps/ax-layer-v1/preview/kustomization.yaml` that preserves
existing entries and adds **only**:

`spiffe://cluster.local/ns/moyai/sa/moyai-worker`

Do not replace the allowlist with a wildcard. That platform change is delivered through its existing GitOps Application after review.
The generated namespace carries `ate.dev/api-access=true`, matching the API
NetworkPolicy. Verify pod-certificate signer admission for this service account.

## 4. Render and review the fleet application

```sh
python -m integration.substrate_install.render_fleet \
  --revision "$FULL_MOYAI_SOURCE_SHA" \
  --image "$VERIFIED_MOYAI_IMAGE_DIGEST" \
  --atespace moyai-local --atespace-uid "$CONFIRMED_ATESPACE_UID" \
  --template "$CONFIRMED_TEMPLATE_NAME" --model gpt-6.1-sol \
  --output /tmp/moyai-fleet
```

The default pod pull Secret is `ghcr-pull-secret`; use `--pull-secret` only to
select an independently established alternative. Review and commit
`moyai-app.yaml`, `resources/`, `secrets/`, `database/`, `registry-access/`, and
`substrate-provisioning/` under **`apps/moyai` in cosmo-fleet**. The Argo
application references that exact path and a full Moyai source commit, and uses
**automatic sync and self-healing** with protected persistent resources. Its route preserves `/moyai` (no rewrite); the chart's
proxy and generated installation base path handle it. It does not modify the
existing LiteLLM application. Services/namespace names were checked against the
fleet on 2026-12-10; recheck before sync.

Before committing the full rollout definition, render Helm with those exact values and verify:
image pull, available worker capacity, Longhorn capacity, secrets, DB/bootstrap
keys, MinIO endpoint/policy, service-account identity, API TLS, projected
certificates, router allowlist, gateway route precedence, and ingress auth.
The runtime keeps workspace password sign-in and CSRF; do not disable them.
Configure the existing private access controls/Cloudflare policy as appropriate
for this hostname; do not publish an unauthenticated installation.

## 5. Live acceptance (required before claiming available)

1. Observe the **exact desired digests**; all init checks and application role
   readiness pass; Temporal namespace and private object-store checks pass.
2. `/ui/` and existing LiteLLM API routes still work. `/moyai/` serves actual Moyai
   assets and signed-in API requests; anonymous protected requests are denied.
3. Two authenticated sessions run a synthetic model tool task. Verify different
   actor UIDs in the intended atespace and successful command/binary transfer.
4. Each session's follow-up sees its own marker; cross-session saved-reference
   substitution is denied before guest calls. Verify stale-UID denial, denied
   out-of-atespace access, cancellation and lost-ACK behavior with positive controls.
5. Restart the worker/application using the supported maintenance procedure:
   retained session/actor identity and marker still match; no new actor is created.
   Exercise actual projected token/certificate rotation, not only a test fixture.
6. Run a real LiteLLM Responses streaming + shell-tool task through the web UI.
7. Inventory and explicitly UID-delete only the synthetic actors; verify absence
   and record nonsecret versions/digests/evidence. Do not delete real session
   actors, old signing keys or receipts during a generic cleanup.

Rollback: remove/disable the **Moyai route only**, stop new Moyai admission, use
its maintenance procedure, preserve database/PVC/object store and actor identity
inventory, and revert the Moyai-only router entry when no traffic remains. Never
prune persistent state or perform a database downgrade as an image rollback.
Do not change the existing LiteLLM release as part of a Moyai rollback.

## One-time mc object-storage bootstrap (operator requested)

The operator script **provision_minio.sh** defaults to the existing administrative
alias **admin**, endpoint **https://s3.antfarm.dev**, a NEW bucket **moyai**, user
**moyai-app**, and policy **moyai-app-storage**. Requires mc, jq and Python3.
Run explicitly; it is not executed by editing Git or by the agent:

```sh
bash integration/substrate_install/provision_minio.sh \
  "$HOME/.local/share/moyai/minio-bootstrap"
```

The output directory must not exist, must stay outside Git, and is mode700.
Credentials/policy/log files are mode600. credentials.json contains accessKey,
secretKey, bucket and endpoint. Save only its accessKey/secretKey into vault item
**moyai-s3**; do not print/paste credentials. The operator's mc admin credentials
are piped through a JSON filter, never logged. App keys are piped to `mc admin
user add` and are not passed as process arguments or stored in mc's config.
The verification alias exists only in the script process environment.

It refuses existing buckets/users/policies and never intentionally rotates or
adopts them. Run once, serially: MinIO IAM create operations are upserts, so the
preflight checks are NOT an atomic fence against another administrator creating
the same names concurrently. No broad `s3:*` grant, other-bucket access, object
delete permission or lifecycle expiry is added. It makes the new bucket private,
enables versioning and grants Get/Put under moyai/product/, moyai/native/ and
moyai/substrate/, with prefix-limited listing and explicit receipt deletion denial.
Client conditional writes, not this policy, prevent overwriting current receipts;
this is not WORM/object-lock protection against a malicious trusted writer.

Checks use the new app identity: positive read/write control, failed conditional
overwrite, denied outside-prefix writes and object deletion, plus a real SSE-S3
request/round-trip matching the CURRENT Substrate receipt writer's AES256 request.
SSE-S3 requires MinIO KMS. If KMS is unavailable, bucket/user/policy may already
exist and credentials remain saved; the script exits nonzero and reports that
storage is **not deployment-ready**. It does not install KMS, disable encryption,
retry uncertain mutations, delete resources on failure or overwrite an output
file on rerun. Inspect the private logs and reconcile rather than blindly rerun.
Two small successful synthetic objects remain in the bucket for review.

This helper performs a one-time operator bootstrap, not ongoing reconciliation.
The generated non-admin credential needs to be consumed through the 1Password
operator; never put it or the admin alias credentials in Git. Object storage and
MinIO configuration still require the application's live acceptance checks.

## Private GHCR access without new credentials

The operator chose to retain private packages and reuse **antfarm/ghcr-pull-secret**
(the actual name, not github-pull-secret). Read-only authenticated GHCR requests
verified both approved app/guest manifests. This proves credential permission,
not Kubernetes or atelet runtime pulls.

The **registry-access/** GitOps base contains:

1. Empty **moyai/ghcr-pull-secret** and **ate-system/moyai-ghcr-pull** Docker-config placeholders (no credentials in
   Git), with prune/delete protection and an explicit source marker.
2. A small5-minute **moyai-registry-sync** CronJob. Its dedicated SA can GET only
   the named source in antfarm and GET/PATCH only the two named targets in moyai
   and ate-system. No
   create/list/watch, cluster roles, account resets or extra secret reads. It
   filters out other registry entries, handles rotation, patches with a resource
   version fence, rejects redirects, and logs no response bodies or secret values.
3. The SAME Moyai Application ignores only **/data/.dockerconfigjson** on that
   two exact target Secrets, with **RespectIgnoreDifferences=true**, so reconciliation
   cannot put the empty placeholder back over synchronized credentials.
4. A digest-versioned **antfarm/moyai-guest-mirror-...** Job, mounting the existing
   source Secret without a Kubernetes API token. Pinned public Skopeo copies the
   complete guest image, preserves digests, and independently hashes the target
   manifest. An existing differing transport tag or uncertain inspection fails
   closed. Tags are transport only; consumers use **GUEST_TARGET** in
   private_registry.py and the fleet images.lock.json.
5. Scoped API/DNS egress for the credential copier; registry/DNS/public HTTPS
   egress for only the mirror pod; an additive exact namespace+pod ingress rule
   on the existing internal registry. No global worker plugin, new public ingress
   or credentials in the guest template. No dormant ESO CRD/controller dependency.

The initial **infrastructure/** overlay includes database-prerequisites/, registry-access/ and substrate-provisioning/ (35 objects).
Full resources/ includes all shared bases once (39 objects). The sync helper starts on its next5-minute schedule; the empty
placeholder is NOT readiness evidence. Keep app activation gated until the
copied credential and mirror Job are verified. The default full renderer uses
imagePullSecrets=[ghcr-pull-secret]. The app namespace-wide network policy
explicitly excludes the credential-copy pod, so unioned policies do not broaden
its API-only egress.

The guest target is **10.43.95.1:5000/moyai/guest@sha256:...** in the existing
**internal-registry** service, NOT the older manually managed ax-registry. The
internal registry is HTTP with network access controls and no authentication;
it is not public, but it is readable by the registry's existing allowed node/
rehearsal/atelet clients. Do not broaden those clients or claim HTTP provides
cryptographic transport authentication. GHCR remains authenticated and TLS-verified.
The guest manifest digest is checked after copying and must be enforced by the
runtime; no content is substituted/rebuilt. Real atelet pull/runtime integrity
on that path remains an acceptance gate, not a claim from these offline tests.

The elevated provisioner must use the **internal guest digest** when constructing
the immutable ActorTemplate, not the private GHCR source reference. Only the
signing public key enters that template. The app continues to pull privately
from GHCR; no node registry configuration or atelet DaemonSet change is included.
Pinned helper images are additionally checked in credential-free, non-root,
read-only/no-network CI containers; that check does not validate live mirroring.
