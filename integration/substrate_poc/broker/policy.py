"""Test-only fixed-resource Substrate policy; no network service is exposed."""


class Denied(ValueError):
    pass


class ActorPolicy:
    def __init__(self, atespace, template, actor, send, *, uid=None):
        self.atespace, self.template, self.actor, self.send, self.uid = atespace, template, actor, send, uid
        self.create_attempted = uid is not None
        self.create_uncertain = False

    def require_known_creation(self):
        if self.create_uncertain:
            raise Denied("Actor creation outcome is unknown; manual reconciliation is required")

    async def invoke(self, method, request):
        actor = {"atespace": self.atespace, "name": self.actor}
        template = {"atespace": self.atespace, "name": self.template}
        expected = {
            "GetActor": {"actor": actor},
            "ResumeActor": {"actor": actor},
            "GetActorTemplate": {"actor_template": template},
            "CreateActor": {"actor": {"metadata": actor, "actor_template": template}},
        }
        if self.uid:
            expected["DeleteActor"] = {"actor": actor, "any_state": True, "options": {"uid": self.uid}}
        if method not in expected or request != expected[method]:
            raise Denied("Operation outside fixed POC scope")
        if method == "CreateActor":
            if self.create_attempted:
                raise Denied("Actor creation already attempted")
            # Set before the first await: neither concurrency nor a lost response can replay a mutation.
            self.create_attempted = True
            self.create_uncertain = True
        result = await self.send(method, request)
        if method == "CreateActor":
            metadata = result.get("metadata", {})
            if (metadata.get("atespace") != self.atespace or metadata.get("name") != self.actor
                    or not isinstance(metadata.get("uid"), str) or not metadata["uid"]):
                raise Denied("Unexpected actor identity")
            if self.uid is not None and self.uid != metadata["uid"]:
                raise Denied("Actor identity changed")
            self.uid = metadata["uid"]
            self.create_uncertain = False
        return result


class MultiActorPolicy:
    """Bounded test policy: a distinct authenticated principal owns each actor.

    Bindings are in-memory and must never be restored by guessing after restart.
    The service must authenticate the principal before calling this object.
    """
    def __init__(self, atespace, template, principals, send):
        if not principals or len(set(principals.values())) != len(principals):
            raise ValueError('Distinct principals require distinct actors')
        self.policies = {
            principal: ActorPolicy(atespace, template, actor, send)
            for principal, actor in principals.items()
        }

    async def invoke(self, principal, method, request):
        policy = self.policies.get(principal)
        if policy is None:
            raise Denied('Unknown principal')
        if method in ('GetActor', 'ResumeActor', 'DeleteActor'):
            policy.require_known_creation()
            if not policy.uid:
                raise Denied('Actor ownership is unknown')
        if method == 'DeleteActor':
            # A lost response or cancellation may have deleted the actor.
            policy.create_uncertain = True
        result = await policy.invoke(method, request)
        if method == 'DeleteActor':
            policy.create_uncertain = False
        if method in ('GetActor', 'ResumeActor'):
            metadata = (result.get('actor', {}) if method == 'ResumeActor' else result).get('metadata', {})
            if (metadata.get('atespace') != policy.atespace or metadata.get('name') != policy.actor
                    or metadata.get('uid') != policy.uid):
                policy.create_uncertain = True
                raise Denied('Actor identity changed; manual reconciliation is required')
        if method == 'DeleteActor':
            policy.uid = None
        return result
