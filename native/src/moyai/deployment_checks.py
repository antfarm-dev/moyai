"""Bounded connection checks for Docker installations."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from pathlib import Path
from typing import cast

import httpx
import psycopg
from app.kubernetes_sandbox_config import kubernetes_environment
from botocore.exceptions import BotoCoreError, ClientError
from cryptography.fernet import InvalidToken
from grpclib import GRPCError
from modal import Client as ModalClient
from modal.exception import Error as ModalError
from pydantic import SecretStr
from pydantic_settings import BaseSettings
from temporalio.api.workflowservice.v1 import DescribeNamespaceRequest
from temporalio.client import Client
from temporalio.service import RPCError

from .deployment_config import InstallationError
from .product_config import ProductConfigurationError, load_product_config
from .security import Security
from .settings import Settings
from .storage import ObjectStore


def settings(values: Mapping[str, str]) -> Settings:
    return cast(Settings, cast(type[BaseSettings], Settings)(
        _env_file=None,
        product_mode=values["MOYAI_PRODUCT_MODE"],
        data_dir=values["DATA_DIR"],
        database_url=values["MOYAI_DATABASE_URL"],
        database_schema=values["MOYAI_NATIVE_DATABASE_SCHEMA"],
        native_schema_mode="verify",
        encryption_key=SecretStr(
            values["MOYAI_NATIVE_ENCRYPTION_KEY"] if values["MOYAI_PRODUCT_MODE"] == "existing"
            else values["ENCRYPTION_KEY"]
        ),
        workspace_password=SecretStr(values["WORKSPACE_PASSWORD"]),
        gateway_url=values["LITELLM_API_BASE"],
        gateway_key=SecretStr(values["LITELLM_API_KEY"]),
        default_model=values["AGENT_MODEL"],
        temporal_address=values["TEMPORAL_ADDRESS"],
        temporal_namespace=values["TEMPORAL_NAMESPACE"],
        temporal_queue=values["MOYAI_NATIVE_TASK_QUEUE"],
        temporal_tls=values.get("TEMPORAL_TLS", "true").lower() == "true",
        temporal_api_key=SecretStr(values.get("TEMPORAL_API_KEY", "")),
        artifact_bucket=values["OBJECT_STORAGE_BUCKET"],
        artifact_endpoint=values.get("OBJECT_STORAGE_ENDPOINT", ""),
        artifact_region=values.get("OBJECT_STORAGE_REGION", "us-east-1"),
        artifact_prefix=values["MOYAI_NATIVE_OBJECT_PREFIX"],
        artifact_access_key_id=SecretStr(values.get("OBJECT_STORAGE_ACCESS_KEY_ID", "")),
        artifact_secret_access_key=SecretStr(values.get("OBJECT_STORAGE_SECRET_ACCESS_KEY", "")),
        artifact_session_token=SecretStr(values.get("OBJECT_STORAGE_SESSION_TOKEN", "")),
        sandbox_provider=values.get("SANDBOX_PROVIDER", "modal"),
        substrate_atespace_uid=values.get("SUBSTRATE_ATESPACE_UID", ""),
        substrate_worker_identity=values.get("SUBSTRATE_WORKER_IDENTITY", ""),
        substrate_transport=values.get("SUBSTRATE_TRANSPORT", "broker"),
        substrate_api_url=values.get("SUBSTRATE_API_URL", ""),
        substrate_router_url=values.get("SUBSTRATE_ROUTER_URL", ""),
        substrate_router_cert_file=values.get("SUBSTRATE_ROUTER_CERT_FILE", ""),
        substrate_signing_key_file=values.get("SUBSTRATE_SIGNING_KEY_FILE", ""),
        substrate_receipt_prefix=values.get("SUBSTRATE_RECEIPT_PREFIX", "moyai"),
        substrate_broker_url=values.get("SUBSTRATE_BROKER_URL", ""),
        substrate_token_file=values.get("SUBSTRATE_TOKEN_FILE", ""),
        substrate_session_tokens_file=values.get("SUBSTRATE_SESSION_TOKENS_FILE", ""),
        substrate_ca_file=values.get("SUBSTRATE_CA_FILE", ""),
        substrate_atespace=values.get("SUBSTRATE_ATESPACE", ""),
        substrate_template=values.get("SUBSTRATE_TEMPLATE", ""),
        substrate_actor=values.get("SUBSTRATE_ACTOR", ""),

        **kubernetes_environment(values),
        modal_runtime=values.get("MOYAI_MODAL_RUNTIME", "vm"),
        lambda_region=values.get("LAMBDA_REGION", "us-east-1"),
        lambda_profile=values.get("LAMBDA_PROFILE", ""),
        lambda_image=values.get("LAMBDA_IMAGE", ""),
        lambda_image_version=values.get("LAMBDA_IMAGE_VERSION", ""),
        lambda_checkpoint_bucket=values.get("LAMBDA_CHECKPOINT_BUCKET", ""),
        lambda_checkpoint_prefix=values.get("LAMBDA_CHECKPOINT_PREFIX", "moyai-native-lambda"),
        lambda_execution_role_arn=values.get("LAMBDA_EXECUTION_ROLE_ARN", ""),
        lambda_egress_connector=values.get("LAMBDA_EGRESS_CONNECTOR", ""),
        lambda_checkpoint_timeout=values.get("SNAPSHOT_TIMEOUT_SECONDS", "900"),
    ))


async def check_substrate(configured: Settings) -> None:
    if getattr(configured, "substrate_transport", "broker") == "direct":
        import base64

        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        from .substrate_api import SubstrateAPI
        from .substrate_exclusive_api import ExclusiveSubstrateAPI
        raw = SubstrateAPI(configured.substrate_api_url, configured.substrate_ca_file, configured.substrate_token_file,
                           expected_subject=configured.substrate_worker_identity.removeprefix("user:"))
        api = ExclusiveSubstrateAPI(raw, configured.substrate_atespace, configured.substrate_worker_identity,
                                    atespace_uid=configured.substrate_atespace_uid)
        result = await api.call("GetActorTemplate", {"actor_template": {"atespace": configured.substrate_atespace, "name": configured.substrate_template}})
        metadata = result.get("metadata", {})
        if (metadata.get("atespace") != configured.substrate_atespace or metadata.get("name") != configured.substrate_template
                or not isinstance(metadata.get("uid"), str) or not metadata["uid"]):
            raise InstallationError("Substrate template identity is invalid.")
        key = serialization.load_pem_private_key(Path(configured.substrate_signing_key_file).read_bytes(), password=None)
        if not isinstance(key, Ed25519PrivateKey):
            raise InstallationError("Substrate signing key must be Ed25519.")
        public = base64.b64encode(key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
        containers = [c for c in result.get("containers", []) if c.get("name") == "workspace"]
        keys = [e.get("value") for c in containers for e in c.get("env", []) if e.get("name") == "MOYAI_GUEST_PUBLIC_KEY"]
        if len(containers) != 1 or keys != [public]:
            raise InstallationError("Substrate template signing key does not match the worker.")
        return
    from .substrate_control import SubstrateControl
    actor = configured.substrate_actor
    token_path = configured.substrate_token_file
    if configured.substrate_session_tokens_file:
        try:
            mapping = json.loads(Path(configured.substrate_session_tokens_file).read_text())
            if not isinstance(mapping, dict) or not mapping:
                raise ValueError
            actor, token_path = next(iter(mapping.items()))
            if not isinstance(actor, str) or not isinstance(token_path, str) or not actor or not token_path:
                raise ValueError
        except (OSError, ValueError, TypeError):
            raise InstallationError("Substrate session credentials are unavailable.") from None
    await SubstrateControl(configured.substrate_broker_url, lambda: Path(token_path).read_text().strip(),
        configured.substrate_atespace, configured.substrate_template, actor,
        verify=configured.substrate_ca_file).check()


async def temporal(values: Mapping[str, str]) -> Client:
    client = await Client.connect(
        values["TEMPORAL_ADDRESS"], namespace=values["TEMPORAL_NAMESPACE"],
        tls=values.get("TEMPORAL_TLS", "true").lower() == "true",
        api_key=values.get("TEMPORAL_API_KEY") or None,
    )
    await client.workflow_service.describe_namespace(DescribeNamespaceRequest(
        namespace=values["TEMPORAL_NAMESPACE"],
    ))
    return client


def validate(values: Mapping[str, str]) -> Settings:
    """Validate configuration without opening service connections."""
    try:
        load_product_config(values)
    except ProductConfigurationError as error:
        raise InstallationError(str(error)) from None
    configured = settings(values)
    configured.validate_worker()
    return configured


async def check(values: Mapping[str, str], *, providers: bool = True) -> dict[str, str]:
    report = {}
    configured = validate(values)
    component = "postgres"
    try:
        async with asyncio.timeout(90):
            async with await psycopg.AsyncConnection.connect(
                values["MOYAI_DATABASE_URL"], connect_timeout=5,
            ) as connection:
                await connection.execute("SELECT 1")
            report[component] = "connected"
            component = "object_storage"
            objects = ObjectStore(configured, Security(configured.master_key))
            marker = b"Moyai Docker installation storage check v1"
            reference = await objects.put(marker)
            if await objects.get(reference) != marker:
                raise InstallationError("The storage round trip returned different bytes.")
            report[component] = "verified"
            component = "temporal"
            await temporal(values)
            report[component] = "namespace_verified"
            if providers:
                component = "gateway"
                async with httpx.AsyncClient(timeout=15) as client:
                    response = await client.get(
                        configured.gateway_url.rstrip("/") + "/models",
                        headers={"Authorization": "Bearer " + values["LITELLM_API_KEY"]},
                    )
                    response.raise_for_status()
                    catalog = response.json()
                    if not isinstance(catalog, dict) or not isinstance(catalog.get("data"), list):
                        raise InstallationError("The gateway did not return an OpenAI-compatible model catalog.")
                    if not any(
                        isinstance(item, dict) and item.get("id") == values["AGENT_MODEL"] for item in catalog["data"]
                    ):
                        raise InstallationError("The selected model is not available to the supplied key.")
                report[component] = "model_listed"
                if configured.sandbox_provider == "substrate":
                    component = "substrate"
                    await check_substrate(configured)
                    report[component] = ("direct_template_verified" if configured.substrate_transport == "direct"
                                         else "broker_template_verified")
                elif configured.sandbox_provider == "kubernetes":
                    from .kubernetes_control import KubernetesControl
                    component = "kubernetes"
                    await KubernetesControl(configured).check()
                    report[component] = "runtime_and_bucket_verified"
                elif configured.sandbox_provider == "lambda":
                    from .lambda_control import LambdaControl
                    component = "lambda"
                    control = LambdaControl(configured)
                    image = await control.aws(
                        "lambda-microvms", "get_microvm_image_version",
                        imageIdentifier=configured.lambda_image, imageVersion=configured.lambda_image_version,
                    )
                    if image.get("state") != "SUCCESSFUL":
                        raise InstallationError("The pinned Lambda image version is not ready.")
                    await control.aws("s3", "head_bucket", Bucket=configured.lambda_checkpoint_bucket)
                    report[component] = "image_and_bucket_verified"
                else:
                    component = "modal"
                    modal_client = await ModalClient.from_credentials.aio(values["MODAL_TOKEN_ID"], values["MODAL_TOKEN_SECRET"])
                    await modal_client.hello.aio()
                    report[component] = "authenticated"
        return report
    except InstallationError:
        raise
    except (
        OSError, ValueError, RuntimeError, KeyError, psycopg.Error, BotoCoreError, ClientError,
        InvalidToken, httpx.HTTPError, RPCError, GRPCError, ModalError,
    ):
        raise InstallationError(
            f"The {component} check failed; verify its endpoint, credentials, permissions, and network access."
        ) from None
