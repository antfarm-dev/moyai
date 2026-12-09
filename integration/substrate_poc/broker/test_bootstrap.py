import unittest
from unittest.mock import AsyncMock, patch

import ateapi_pb2 as pb
from bootstrap import TestResources, actor_template
from grpclib.const import Status
from grpclib.exceptions import GRPCError


class BootstrapTests(unittest.TestCase):
    def test_template_uses_fixed_runtime_identity_and_image(self):
        image = "registry.example/guest@sha256:" + "a" * 64
        data = actor_template("poc", "guest", image, "public-key", "s3://ate-snapshots/moyai-poc/", "app.kubernetes.io/part-of", "ax-layer")
        request = pb.CreateActorTemplateRequest(actor_template=data)
        self.assertEqual(request.actor_template.metadata.atespace, "poc")
        self.assertEqual(request.actor_template.containers[0].image, image)
        self.assertEqual(pb.DESCRIPTOR.package, "substrate.ateapi.v1")
        self.assertEqual(request.actor_template.resources.limits.cpu_millicores, 1000)
        self.assertEqual(request.actor_template.resources.limits.memory_bytes, 2 * 1024**3)
        self.assertEqual(request.actor_template.volumes[0].system_info.data_sources[0].actor_metadata.items[0].path, "uid")

    def test_mutable_image_is_rejected(self):
        with self.assertRaises(ValueError):
            actor_template("poc", "guest", "registry/guest:latest", "key", "s3://bucket/poc/", "workload", "poc")

    def test_cluster_snapshot_location_does_not_set_template_override(self):
        data = actor_template("poc", "guest", "registry/guest@sha256:" + "a" * 64,
                              "key", None, "workload", "poc")
        self.assertNotIn("storage_location", data["snapshot_config"])


class ResourceLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_preprovisioned_space_is_verified_and_never_deleted(self):
        rpc = AsyncMock(side_effect=[
            {"metadata": {"name": "poc", "uid": "space-uid"}},
            {"metadata": {"atespace": "poc", "name": "guest", "uid": "template-uid"}},
            {},
        ])
        resources = TestResources(rpc, "poc", "guest", {}, existing_space_uid="space-uid")
        await resources.create()
        await resources.delete()
        self.assertEqual([c.args[0] for c in rpc.await_args_list],
                         ["GetAtespace", "CreateActorTemplate", "DeleteActorTemplate"])
        self.assertEqual(rpc.await_args_list[-1].args[1]["options"]["uid"], "template-uid")

    async def test_replaced_preprovisioned_space_fails_closed(self):
        rpc = AsyncMock(return_value={"metadata": {"name": "poc", "uid": "replacement"}})
        resources = TestResources(rpc, "poc", "guest", {}, existing_space_uid="space-uid")
        with self.assertRaises(ValueError):
            await resources.create()
        await resources.delete()
        self.assertEqual([c.args[0] for c in rpc.await_args_list], ["GetAtespace"])

    async def test_retries_definite_template_lock_with_same_uid_then_deletes_space(self):
        rpc = AsyncMock(side_effect=[GRPCError(Status.ABORTED, "locked"), {}, {}])
        resources = TestResources(rpc, "poc", "guest", {})
        resources.template_uid, resources.space_uid = "template-uid", "space-uid"
        with patch("asyncio.sleep", new_callable=AsyncMock):
            await resources.delete()
        self.assertEqual([call.args[0] for call in rpc.await_args_list],
                         ["DeleteActorTemplate", "DeleteActorTemplate", "DeleteAtespace"])
        self.assertEqual(rpc.await_args_list[1].args[1]["options"]["uid"], "template-uid")

    async def test_creates_then_deletes_only_owned_resources_using_uid_preconditions(self):
        calls = []
        async def rpc(method, request):
            calls.append((method, request))
            if method == "CreateAtespace":
                return {"metadata": {"name": "poc", "uid": "space-uid"}}
            if method == "CreateActorTemplate":
                return {"metadata": {"atespace": "poc", "name": "guest", "uid": "template-uid"}}
            return {}
        resources = TestResources(rpc, "poc", "guest", {})
        await resources.create()
        await resources.delete()
        self.assertEqual([name for name, _ in calls], ["CreateAtespace", "CreateActorTemplate", "DeleteActorTemplate", "DeleteAtespace"])
        self.assertEqual(calls[2][1]["options"]["uid"], "template-uid")
        self.assertEqual(calls[3][1]["options"]["uid"], "space-uid")

    async def test_wrong_creation_identity_is_not_owned_or_deleted(self):
        calls = []
        async def rpc(method, request):
            calls.append(method)
            return {"metadata": {"name": "somebody-else", "uid": "other"}}
        resources = TestResources(rpc, "poc", "guest", {})
        with self.assertRaises(ValueError):
            await resources.create()
        await resources.delete()
        self.assertEqual(calls, ["CreateAtespace"])

    async def test_template_creation_failure_can_clean_owned_atespace(self):
        calls = []
        async def rpc(method, request):
            calls.append(method)
            if method == "CreateAtespace":
                return {"metadata": {"name": "poc", "uid": "space-uid"}}
            if method == "CreateActorTemplate":
                raise RuntimeError("unavailable")
            return {}
        resources = TestResources(rpc, "poc", "guest", {})
        with self.assertRaises(RuntimeError):
            await resources.create()
        await resources.delete()
        self.assertEqual(calls, ["CreateAtespace", "CreateActorTemplate", "DeleteAtespace"])
