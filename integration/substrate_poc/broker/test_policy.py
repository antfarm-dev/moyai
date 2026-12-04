import asyncio
import unittest

from policy import ActorPolicy, Denied


class BrokerPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_creates_issue_only_one_upstream_request(self):
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []
        async def send(method, request):
            calls.append(method)
            entered.set()
            await release.wait()
            return {"metadata": {"atespace": "moyai-poc", "name": "actor", "uid": "uid-1"}}
        policy = ActorPolicy("moyai-poc", "guest", "actor", send)
        request = {"actor": {"metadata": {"atespace": "moyai-poc", "name": "actor"},
                             "actor_template": {"atespace": "moyai-poc", "name": "guest"}}}
        first = asyncio.create_task(policy.invoke("CreateActor", request))
        await entered.wait()
        second = asyncio.create_task(policy.invoke("CreateActor", request))
        await asyncio.sleep(0)
        release.set()
        results = await asyncio.gather(first, second, return_exceptions=True)
        self.assertEqual(calls, ["CreateActor"])
        self.assertEqual(sum(isinstance(result, Denied) for result in results), 1)

    async def test_uncertain_create_cannot_be_resubmitted(self):
        calls = []
        async def send(method, request):
            calls.append(method)
            raise TimeoutError("outcome unknown")
        policy = ActorPolicy("moyai-poc", "guest", "actor", send)
        request = {"actor": {"metadata": {"atespace": "moyai-poc", "name": "actor"},
                             "actor_template": {"atespace": "moyai-poc", "name": "guest"}}}
        with self.assertRaises(TimeoutError):
            await policy.invoke("CreateActor", request)
        with self.assertRaises(Denied):
            policy.require_known_creation()
        with self.assertRaises(Denied):
            await policy.invoke("CreateActor", request)
        self.assertEqual(calls, ["CreateActor"])

    async def test_rejects_other_actor_before_upstream(self):
        calls = []
        async def send(method, request):
            calls.append((method, request))
        policy = ActorPolicy("moyai-poc", "guest", "actor", send)
        with self.assertRaises(Denied):
            await policy.invoke("GetActor", {"actor": {"atespace": "other", "name": "actor"}})
        self.assertEqual(calls, [])

    async def test_rejects_unlisted_methods_and_extra_fields(self):
        async def send(method, request):
            self.fail("upstream must not be called")
        policy = ActorPolicy("moyai-poc", "guest", "actor", send)
        for method, request in [("ListActors", {}), ("GetActor", {"actor": {"atespace": "moyai-poc", "name": "actor"}, "extra": 1})]:
            with self.assertRaises(Denied):
                await policy.invoke(method, request)

    async def test_allows_only_fixed_identity(self):
        async def send(method, request):
            return (method, request)
        policy = ActorPolicy("moyai-poc", "guest", "actor", send)
        request = {"actor": {"atespace": "moyai-poc", "name": "actor"}}
        self.assertEqual(await policy.invoke("GetActor", request), ("GetActor", request))

    async def test_deletion_requires_expected_uid(self):
        async def send(method, request):
            return True
        policy = ActorPolicy("moyai-poc", "guest", "actor", send, uid="uid-1")
        with self.assertRaises(Denied):
            await policy.invoke("DeleteActor", {"actor": {"atespace": "moyai-poc", "name": "actor"}, "any_state": True, "options": {"uid": "other"}})

    async def test_create_binds_uid_for_later_deletion(self):
        async def send(method, request):
            return {"metadata": {"atespace": "moyai-poc", "name": "actor", "uid": "uid-1"}}
        policy = ActorPolicy("moyai-poc", "guest", "actor", send)
        actor = {"atespace": "moyai-poc", "name": "actor"}
        await policy.invoke("CreateActor", {"actor": {"metadata": actor, "actor_template": {"atespace": "moyai-poc", "name": "guest"}}})
        self.assertEqual(policy.uid, "uid-1")
        policy.require_known_creation()
        await policy.invoke("DeleteActor", {"actor": actor, "any_state": True, "options": {"uid": "uid-1"}})

    async def test_create_result_wrong_identity_is_not_bound(self):
        async def send(method, request):
            return {"metadata": {"atespace": "different", "name": "actor", "uid": "uid-1"}}
        policy = ActorPolicy("moyai-poc", "guest", "actor", send)
        with self.assertRaises(Denied):
            await policy.invoke("CreateActor", {"actor": {"metadata": {"atespace": "moyai-poc", "name": "actor"}, "actor_template": {"atespace": "moyai-poc", "name": "guest"}}})
        self.assertIsNone(policy.uid)


if __name__ == "__main__":
    unittest.main()
