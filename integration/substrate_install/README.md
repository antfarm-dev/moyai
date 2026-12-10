# Moyai on Antfarm k3s / Agent Substrate

Target: **https://litellm.antfarm.dev/moyai/**. The existing LiteLLM `/`, `/ui`,
`/v1` and `/responses` routes remain unchanged. Gateway API's longer `/moyai`
prefix routes to a separate trusted application pod in namespace `moyai`.

Status: implementation and offline render tests, **not a qualified installation**.
Do not expose it until the operator prerequisites and live gates below pass.
Cluster mutation and Argo registration/sync are operator-run.

## Architecture and boundaries

- The existing single-pod Helm topology runs API, coordinator, broker, worker,
  activation and reverse proxy as separate non-root processes/containers.
- Private installation state is on a Longhorn PVC. The initial local deployment
  uses the chart's separate PostgreSQL and Temporal services and PVC. Do not scale
  the application pod; it has shared exclusive installation state.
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
Pin digests from those artifacts, not mutable tags. If packages are private,
provision a read-only GHCR pull Secret in `moyai`; separately establish the
Substrate worker's ability to pull the guest (or mirror that exact digest into
its already configured registry). Never assume a pod imagePullSecret configures
the Substrate worker's guest pull path.

## 2. Operator-managed secrets and storage

Create these 1Password items in vault `antfarm.dev`. Their field names become
Secret data keys. No values belong in Git, generated artifacts or terminal output.
The cluster's existing Connect operator performs synchronization; a locally
signed-in `op` CLI is not required. `OnePasswordItem` references are deployment
resources, not manually maintained Secrets.

For dependency-by-dependency setup, the fleet's `bootstrap-application.yaml`
registers the same `moyai` Argo Application against `apps/moyai/prerequisites`.
That manual-sync stage manages only the namespace and signing-item reference.
It renders from the shared `apps/moyai/secrets` base and excludes the not-yet-ready
runtime/database items. It deploys no workloads, HTTPRoute or NetworkPolicy and
does not change the platform router. After the other vault items and Substrate
are ready, replace the same Argo Application with the rendered full definition;
`apps/moyai/resources` includes that same secrets base. Do not register a second
Application owning the references, and do not manually apply individual items.

| Item / Secret | Required keys |
| --- | --- |
| `moyai-runtime` | `LITELLM_API_KEY`, `OBJECT_STORAGE_BUCKET`, `OBJECT_STORAGE_ACCESS_KEY_ID`, `OBJECT_STORAGE_SECRET_ACCESS_KEY`, `WORKSPACE_PASSWORD` |
| `moyai-database` | `POSTGRES_PASSWORD`, `MOYAI_DB_PASSWORD`, `TEMPORAL_PASSWORD`, `MOYAI_DATABASE_URL` |
| `moyai-substrate-signing` | `signing-key.pem`: Ed25519 PKCS8 private key |

The chart's `postgres-init.sh` uses `MOYAI_DB_PASSWORD` for the `moyai` role.
`MOYAI_DATABASE_URL` must use **that same password**, URL-escaped, and point to
`postgresql://moyai:<escaped-password>@moyai-moyai-postgres:5432/moyai`.
Check the chart bootstrap script before supplying credentials. It creates the
Temporal and application databases. PostgreSQL passwords are initial-install
inputs; changing a Secret does not rotate existing database role passwords.

Use a dedicated bucket and least-privilege MinIO identity with access to
`moyai/product/*`, `moyai/native/*`, and `moyai/substrate/*`. Verify conditional
`PutObject` with `If-None-Match: *` on receipt objects; pending and confirmed
receipts must not be overwritten or expired by a lifecycle policy. Existing
preflight also verifies a private object round-trip. Back up the bucket/PVC/DB
and private signing key; an actor alone is not a database or application backup.

Use a dedicated scoped LiteLLM key, not the master key, authorized for the chosen
Responses-capable model. `gpt-6.1-sol` is present in fleet config, but key access,
streaming and tool calls must be verified; model listing alone is insufficient.
The generated network policy allows only local services, DNS, Substrate, LiteLLM
and MinIO, plus the Istio gateway namespace and exactly `192.168.2.245/32:443`
for the public broker-origin activation probe. That LAN address matched local DNS
on 2026-12-10; recheck pod DNS and gateway routing, and override
`--broker-egress-ip` if it changes. No general LAN/public egress is granted. Add reviewed explicit egress if enabling other integrations later.

## 3. Provision Substrate separately (operator only)

Generate the Ed25519 private key through the secret-management workflow. Extract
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

Do not replace the allowlist with a wildcard. User syncs that platform change.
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

Optionally pass `--pull-secret <existing-secret-name>`. Review and commit
`application.yaml`, `resources/`, and `secrets/` under **`apps/moyai` in cosmo-fleet**. The Argo
application references that exact path and a full Moyai source commit, and has
**no automated sync**. Its route preserves `/moyai` (no rewrite); the chart's
proxy and generated installation base path handle it. It does not modify the
existing LiteLLM application. Services/namespace names were checked against the
fleet on 2026-12-10; recheck before sync.

Before user registration/sync, render Helm with those exact values and verify:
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
