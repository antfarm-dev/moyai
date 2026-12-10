#!/usr/bin/env bash
# One-time operator bootstrap. Never execute with shell tracing around secrets.
set +x
set -euo pipefail
umask 077

if [[ ${1:-} == --help ]]; then
  cat <<'HELP'
Usage: bash provision_minio.sh [NEW_PRIVATE_OUTPUT_DIRECTORY]
Defaults: admin alias "admin", endpoint https://s3.antfarm.dev,
          new bucket "moyai", new IAM user "moyai-app".
Overrides: ADMIN_ALIAS, MINIO_ENDPOINT, BUCKET, ACCESS_KEY, POLICY_NAME.
Requires: mc, jq, python3; an already configured administrative mc alias.
Refuses existing bucket/user/policy. Saves credentials locally, never prints them.
Creates private versioned storage and a restricted policy, then tests app access,
conditional creation, denied outside-prefix access/deletion, and receipt SSE-S3.
SSE-S3 requires working MinIO KMS; no KMS is installed by this script.
No automatic rollback/retry or credential rotation after a partial failure.
HELP
  exit 0
fi
[[ $# -le 1 ]] || { printf 'Expected at most one output directory argument.\n' >&2; exit 2; }
for tool in mc jq python3; do
  command -v "$tool" >/dev/null || { printf 'Missing required tool: %s\n' "$tool" >&2; exit 2; }
done
# Do not inherit diagnostic/TLS/encryption overrides into this bootstrap.
unset MC_DEBUG MC_INSECURE MC_CUSTOM_HEADER MC_ENC_S3 MC_ENC_KMS MC_ENC_C
ADMIN_ALIAS=${ADMIN_ALIAS:-admin}
MINIO_ENDPOINT=${MINIO_ENDPOINT:-https://s3.antfarm.dev}
BUCKET=${BUCKET:-moyai}
ACCESS_KEY=${ACCESS_KEY:-moyai-app}
POLICY_NAME=${POLICY_NAME:-moyai-app-storage}
[[ $ADMIN_ALIAS =~ ^[A-Za-z][A-Za-z0-9_]*$ ]] || { echo 'Invalid admin alias' >&2; exit 2; }
[[ $BUCKET =~ ^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$ && $BUCKET != pg-backups ]] || { echo 'Choose a dedicated DNS-style bucket name' >&2; exit 2; }
[[ $ACCESS_KEY =~ ^[A-Za-z0-9_-]{3,20}$ ]] || { echo 'Access key must have 3–20 letters/digits/underscores/hyphens' >&2; exit 2; }
[[ $POLICY_NAME =~ ^[A-Za-z0-9_-]{1,64}$ ]] || { echo 'Invalid policy name' >&2; exit 2; }
MINIO_ENDPOINT=${MINIO_ENDPOINT%/}
python3 - "$MINIO_ENDPOINT" <<'PY'
import sys
from urllib.parse import urlsplit
u = urlsplit(sys.argv[1])
if u.scheme != 'https' or not u.hostname or u.username or u.password or u.path or u.query or u.fragment:
    raise SystemExit('Use an HTTPS endpoint without credentials, path, query or fragment')
PY

OUT_DIR=${1:-"$HOME/.local/share/moyai/minio-$(date -u +%Y%m%dT%H%M%SZ)"}
[[ ! -e $OUT_DIR && ! -L $OUT_DIR ]] || { echo 'Output directory already exists; refusing to overwrite saved credentials' >&2; exit 2; }
mkdir -p "$(dirname "$OUT_DIR")"
mkdir -m 700 "$OUT_DIR"
OUT_DIR=$(cd "$OUT_DIR" && pwd -P)
WORK=$(mktemp -d "${TMPDIR:-/tmp}/moyai-minio.XXXXXX")
cleanup() {
  local result=$?
  if [[ $result -ne 0 ]]; then
    for name in conditional denied delete sse; do
      if [[ -f "$WORK/$name.json" ]]; then
        cat "$WORK/$name.json" >> "$OUT_DIR/operations.log"
      fi
    done
  fi
  rm -rf "$WORK"
  unset MC_HOST_moyaiverify SECRET_KEY
}
trap cleanup EXIT
trap 'printf "Stopped. Inspect %s/operations.log; resources may already exist. Saved credentials, if generated, remain in %s/credentials.json. Do not blindly rerun or rotate.\n" "$OUT_DIR" "$OUT_DIR" >&2' ERR
LOG="$OUT_DIR/operations.log"

# Alias JSON contains admin credentials: consume through a pipe, never log it.
ALIAS_ENDPOINT=$(mc --json alias list "$ADMIN_ALIAS" | jq -s -er '[.[] | (.URL // .url // empty)] | if length == 1 then .[0] else error("Alias not found or ambiguous") end')
[[ ${ALIAS_ENDPOINT%/} == "$MINIO_ENDPOINT" ]] || { echo 'Admin alias points to a different endpoint; nothing changed.' >&2; exit 2; }

# Successful admin listings distinguish absence from permission/network errors.
# IAM creates are upserts: serialize administrators; these preflights are not atomic.
mc --json ls "$ADMIN_ALIAS" > "$WORK/buckets.json" 2>> "$LOG" || { cat "$WORK/buckets.json" >> "$LOG"; false; }
mc --json admin user list "$ADMIN_ALIAS" > "$WORK/users.json" 2>> "$LOG" || { cat "$WORK/users.json" >> "$LOG"; false; }
mc --json admin policy list "$ADMIN_ALIAS" > "$WORK/policies.json" 2>> "$LOG" || { cat "$WORK/policies.json" >> "$LOG"; false; }
exists() { jq -s -e --arg name "$2" '[.. | strings | select(. == $name or . == ($name + "/"))] | length > 0' "$1" >/dev/null; }
if exists "$WORK/buckets.json" "$BUCKET"; then echo 'Bucket already exists; refusing adoption.' >&2; exit 2; fi
if exists "$WORK/users.json" "$ACCESS_KEY"; then echo 'IAM user already exists; refusing password replacement.' >&2; exit 2; fi
if exists "$WORK/policies.json" "$POLICY_NAME"; then echo 'IAM policy already exists; refusing policy replacement.' >&2; exit 2; fi

python3 - "$OUT_DIR" "$MINIO_ENDPOINT" "$BUCKET" "$ACCESS_KEY" "$POLICY_NAME" <<'PY'
import json, secrets, sys
from pathlib import Path
out, endpoint, bucket, access, name = sys.argv[1:]
prefixes = ['moyai/product', 'moyai/native', 'moyai/substrate']
policy = {'Version': '2012-10-17', 'Statement': [
    {'Sid': 'BucketRegion', 'Effect': 'Allow', 'Action': ['s3:GetBucketLocation'], 'Resource': [f'arn:aws:s3:::{bucket}']},
    {'Sid': 'ListOnlyApplicationPrefixes', 'Effect': 'Allow', 'Action': ['s3:ListBucket'],
     'Resource': [f'arn:aws:s3:::{bucket}'],
     'Condition': {'StringLike': {'s3:prefix': [p for prefix in prefixes for p in (prefix, prefix + '/*')]}}},
    {'Sid': 'ApplicationObjects', 'Effect': 'Allow', 'Action': ['s3:GetObject', 's3:PutObject'],
     'Resource': [f'arn:aws:s3:::{bucket}/{prefix}/*' for prefix in prefixes]},
    {'Sid': 'NeverDeleteAllocationReceipts', 'Effect': 'Deny',
     'Action': ['s3:DeleteObject', 's3:DeleteObjectVersion'],
     'Resource': [f'arn:aws:s3:::{bucket}/moyai/substrate/*']},
]}
credentials = {'endpoint': endpoint, 'bucket': bucket, 'accessKey': access,
               'secretKey': secrets.token_urlsafe(24), 'policy': name}
for filename, value in [('credentials.json', credentials), ('policy.json', policy)]:
    with (Path(out) / filename).open('x') as stream:
        json.dump(value, stream, indent=2)
        stream.write('\n')
PY
SECRET_KEY=$(jq -er '.secretKey' "$OUT_DIR/credentials.json")
printf 'Creating private bucket %s and restricted user %s on %s.\n' "$BUCKET" "$ACCESS_KEY" "$MINIO_ENDPOINT"
mc --json mb "$ADMIN_ALIAS/$BUCKET" >> "$LOG" 2>&1
mc --json anonymous set none "$ADMIN_ALIAS/$BUCKET" >> "$LOG" 2>&1
mc --json version enable "$ADMIN_ALIAS/$BUCKET" >> "$LOG" 2>&1
mc --json admin policy create "$ADMIN_ALIAS" "$POLICY_NAME" "$OUT_DIR/policy.json" >> "$LOG" 2>&1
# mc supports piped keys. Do not put a password in argv or shell history.
printf '%s\n%s\n' "$ACCESS_KEY" "$SECRET_KEY" | mc --json admin user add "$ADMIN_ALIAS" >> "$LOG" 2>&1
mc --json admin policy attach "$ADMIN_ALIAS" "$POLICY_NAME" --user "$ACCESS_KEY" >> "$LOG" 2>&1

# Temporary app alias lives only in the environment, not mc's persistent config.
export MC_HOST_moyaiverify="https://$ACCESS_KEY:$SECRET_KEY@${MINIO_ENDPOINT#https://}"
ID=$(python3 -c 'import secrets; print(secrets.token_hex(12))')
KEY="moyaiverify/$BUCKET/moyai/native/bootstrap-check-$ID"
printf 'moyai-bootstrap-first' | mc --json --custom-header 'If-None-Match: *' pipe "$KEY" >> "$LOG" 2>&1
if printf 'must-not-overwrite' | mc --json --custom-header 'If-None-Match: *' pipe "$KEY" > "$WORK/conditional.json" 2>&1; then
  echo 'FAIL: server allowed conditional object overwrite; do not deploy.' >&2; exit 1
fi
jq -s -e '[.. | strings | select(. == "PreconditionFailed" or . == "ConditionalRequestConflict")] | length > 0' "$WORK/conditional.json" >/dev/null
[[ $(mc cat "$KEY" 2>> "$LOG") == moyai-bootstrap-first ]] || { echo 'FAIL: conditional object contents changed' >&2; exit 1; }
if printf 'must-be-denied' | mc --json pipe "moyaiverify/$BUCKET/outside-moyai-$ID" > "$WORK/denied.json" 2>&1; then
  echo 'FAIL: app wrote outside its prefixes; do not deploy.' >&2; exit 1
fi
jq -s -e '[.. | strings | select(. == "AccessDenied")] | length > 0' "$WORK/denied.json" >/dev/null
if mc --json rm "$KEY" > "$WORK/delete.json" 2>&1; then
  echo 'FAIL: app deleted an object despite read/write-only policy; do not deploy.' >&2; exit 1
fi
jq -s -e '[.. | strings | select(. == "AccessDenied")] | length > 0' "$WORK/delete.json" >/dev/null
[[ $(mc cat "$KEY" 2>> "$LOG") == moyai-bootstrap-first ]] || { echo 'FAIL: positive read control failed' >&2; exit 1; }

# Match the CURRENT receipt writer's ServerSideEncryption=AES256 request.
if ! printf '{"synthetic":true}' | mc --json pipe --enc-s3 "moyaiverify/$BUCKET" \
    "moyaiverify/$BUCKET/moyai/substrate/bootstrap-check-$ID.json" > "$WORK/sse.json" 2>&1; then
  cp "$WORK/sse.json" "$OUT_DIR/sse-check.json"
  printf 'Bucket/user/policy created, but receipt SSE-S3 check FAILED. MinIO needs working KMS (or a reviewed application change). Do not deploy yet.\nCredentials: %s/credentials.json\n' "$OUT_DIR" >&2
  exit 1
fi
[[ $(mc cat "moyaiverify/$BUCKET/moyai/substrate/bootstrap-check-$ID.json" 2>> "$LOG") == '{"synthetic":true}' ]] || {
  echo 'FAIL: SSE-S3 receipt round-trip failed; do not deploy.' >&2; exit 1;
}
printf 'PASS: scoped write/read, conditional overwrite denial, outside-prefix denial, deletion denial and SSE-S3.\n'
printf 'Bucket versioning enabled; no lifecycle/expiration rule installed. Synthetic check objects were retained.\n'
printf 'Credentials (mode 600): %s/credentials.json\nPolicy: %s/policy.json\n' "$OUT_DIR" "$OUT_DIR"
printf 'Save accessKey and secretKey in antfarm.dev/moyai-s3. Never paste secretKey into chat.\n'
