"""Fixed actor template generation for one disposable gVisor test."""
import asyncio
import re

from grpclib.const import Status
from grpclib.exceptions import GRPCError


class TestResources:
    """Track only resources whose create responses prove ownership."""
    def __init__(self, rpc, atespace, template, definition):
        self.rpc, self.atespace, self.template, self.definition = rpc, atespace, template, definition
        self.space_uid = None
        self.template_uid = None

    async def create(self):
        response = await self.rpc("CreateAtespace", {"atespace": {"metadata": {"name": self.atespace}}})
        metadata = response.get("metadata", {})
        if metadata.get("name") != self.atespace or not metadata.get("uid"):
            raise ValueError("unexpected atespace identity")
        self.space_uid = metadata["uid"]
        response = await self.rpc("CreateActorTemplate", {"actor_template": self.definition})
        metadata = response.get("metadata", {})
        if (metadata.get("atespace") != self.atespace or metadata.get("name") != self.template
                or not metadata.get("uid")):
            raise ValueError("unexpected template identity")
        self.template_uid = metadata["uid"]

    async def delete(self):
        if self.template_uid:
            request = {"actor_template": {"atespace": self.atespace, "name": self.template},
                       "options": {"uid": self.template_uid}}
            for attempt in range(10):
                try:
                    await self.rpc("DeleteActorTemplate", request)
                    break
                except GRPCError as exc:
                    if exc.status != Status.ABORTED or attempt == 9:
                        raise
                    await asyncio.sleep(1)
            self.template_uid = None
        if self.space_uid:
            await self.rpc("DeleteAtespace", {"atespace": {"name": self.atespace}, "options": {"uid": self.space_uid}})
            self.space_uid = None


def actor_template(atespace, name, image, public_key, storage, worker_label, worker_value):
    if not re.fullmatch(r"[^\s]+@sha256:[0-9a-f]{64}", image):
        raise ValueError("guest image must be digest-pinned")
    if not storage.startswith("s3://") or not storage.endswith("/"):
        raise ValueError("a dedicated S3 snapshot prefix is required")
    return {
        "metadata": {"atespace": atespace, "name": name},
        "worker_selector": {"match_labels": {worker_label: worker_value}},
        "containers": [{"name": "workspace", "image": image,
                        "env": [{"name": "MOYAI_GUEST_PUBLIC_KEY", "value": public_key}],
                        "volume_mounts": [{"name": "identity", "mount_path": "/run/moyai"}],
                        "wakeup_probe": {"http_get": {"path": "/health", "port": 80}}}],
        "volumes": [{"name": "identity", "system_info": {"data_sources": [{"actor_metadata": {
            "items": [{"field": "ACTOR_METADATA_FIELD_UID", "path": "uid"}]}}]}}],
        "resources": {"limits": [{"name": "cpu", "quantity": "1"}, {"name": "memory", "quantity": "2Gi"}]},
        "snapshot_config": {"storage_location": storage, "on_pause": "SNAPSHOT_CONTENT_SCOPE_FULL",
                            "on_commit": "SNAPSHOT_CONTENT_SCOPE_FULL"},
        "sandbox_config": {"sandbox_class": "SANDBOX_CLASS_GVISOR", "config_name": "gvisor-default"},
    }
