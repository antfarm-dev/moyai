"""Single-use in-cluster broker. The privileged Substrate token stays here."""
import asyncio
import base64
import json
import os
import re
from pathlib import Path

import uvicorn
from bootstrap import TestResources, actor_template
from cryptography.hazmat.primitives import serialization
from guest_client import GuestClient
from policy import MultiActorPolicy
from service import create_multi_app
from upstream import ClientConfig


def load_key(path):
    key = serialization.load_pem_private_key(Path(path).read_bytes(), password=None)
    public = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return key, base64.b64encode(public).decode()


async def prepare():
    space = os.environ["POC_ATESPACE"]
    if not re.fullmatch(r"moyai-poc-[a-f0-9]{12}", space):
        raise ValueError("POC atespace must have a unique generated name")
    image = os.environ["POC_GUEST_IMAGE"]
    config = json.loads(Path(os.environ["POC_SESSION_CONFIG_FILE"]).read_text())
    if not isinstance(config, dict) or len(config) != 2:
        raise ValueError("Exactly two test principals are required")
    for principal, entry in config.items():
        if (not isinstance(principal, str) or not principal or not isinstance(entry, dict)
                or set(entry) != {"actor", "token_file"} or not isinstance(entry["actor"], str)
                or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", entry["actor"])
                or not isinstance(entry["token_file"], str) or not entry["token_file"]):
            raise ValueError("Invalid principal configuration")
    principals = {principal: entry["actor"] for principal, entry in config.items()}
    if len(set(principals.values())) != 2:
        raise ValueError("Actors must be distinct")
    def tokens():
        return {principal: Path(entry["token_file"]).read_text().strip() for principal, entry in config.items()}
    if any(not token for token in tokens().values()) or len(set(tokens().values())) != 2:
        raise ValueError("Test credentials must be distinct and nonempty")
    operator_file = os.environ["POC_OPERATOR_TOKEN_FILE"]
    operator_token = Path(operator_file).read_text().strip()
    if not operator_token or operator_token in tokens().values():
        raise ValueError("Operator credential must be distinct and nonempty")
    signing_key, public_key = load_key(os.environ["POC_GUEST_SIGNING_KEY_FILE"])
    upstream = ClientConfig(os.environ["POC_SUBSTRATE_API"], os.environ["POC_SUBSTRATE_CA_FILE"],
                            os.environ["POC_SUBSTRATE_TOKEN_FILE"])
    # Substrate 1.0 disables PerTemplateSnapshotLocation by default.
    use_cluster_snapshot = os.environ.get("POC_USE_CLUSTER_SNAPSHOT_LOCATION", "true")
    if use_cluster_snapshot not in {"true", "false"}:
        raise ValueError("POC_USE_CLUSTER_SNAPSHOT_LOCATION must be true or false")
    snapshot_location = None if use_cluster_snapshot == "true" else f"s3://ate-snapshots/{space}/"
    definition = actor_template(space, "guest", image, public_key, snapshot_location,
                                "app.kubernetes.io/part-of", "ax-layer")
    existing_space_uid = os.environ.get("POC_EXISTING_ATESPACE_UID")
    if not existing_space_uid:
        raise ValueError("A preprovisioned atespace UID is required")
    resources = TestResources(upstream.call, space, "guest", definition, existing_space_uid=existing_space_uid)
    await resources.create()
    async def guest(atespace, actor, uid, path, payload):
        return await GuestClient(os.environ["POC_ROUTER_URL"], f"{atespace}/{actor}", uid, signing_key,
                                 os.environ["POC_SUBSTRATE_CA_FILE"],
                                 client_cert=os.environ["POC_ROUTER_CLIENT_CERT_FILE"])(path, payload)

    async def cleanup():
        await resources.delete()
    return build_multi_app(space, "guest", principals, upstream.call, guest, tokens,
                           operator_token_loader=lambda: Path(operator_file).read_text().strip(), cleanup=cleanup)


def build_multi_app(space, template, principals, upstream, guest, token_loader, *, operator_token_loader=None, cleanup=None):
    """Assemble the session-aware broker; principals map to actor names."""
    return create_multi_app(MultiActorPolicy(space, template, principals, upstream), guest, token_loader,
                            operator_token_loader=operator_token_loader, cleanup=cleanup)


def main():
    app = asyncio.run(prepare())
    uvicorn.run(app, host="0.0.0.0", port=8443, access_log=False,
                ssl_certfile=os.environ["POC_TLS_CERT_FILE"], ssl_keyfile=os.environ["POC_TLS_KEY_FILE"])


if __name__ == "__main__":
    main()
