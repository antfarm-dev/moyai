import jwt
import pytest
from pydantic_ai.workspaces import WorkspaceUnavailableError


def token(sub):
    return jwt.encode({'sub': sub}, 'x' * 32, algorithm='HS256')


@pytest.mark.asyncio
async def test_exclusive_api_requires_one_worker_editor_and_matching_token():
    from moyai.substrate_exclusive_api import ExclusiveSubstrateAPI
    class API:
        def __init__(self):
            self.policy = {'bindings': [{'role': 'editor', 'members': ['user:system:serviceaccount:moyai:worker']}]}
            self.subject = 'system:serviceaccount:moyai:worker'
            self.calls = []
            self.space_uid = "space-uid"
        def token(self): return token(self.subject)
        async def call(self, method, request):
            self.calls.append(method)
            if method == "GetAtespace":
                return {"metadata": {"name": "space", "uid": self.space_uid}}
            return self.policy if method == 'GetAtespaceAccessPolicy' else {'ok': True}
    raw = API()
    api = ExclusiveSubstrateAPI(raw, 'space', 'user:system:serviceaccount:moyai:worker', atespace_uid='space-uid')
    assert await api.call('GetActor', {}) == {'ok': True}
    assert raw.calls == ['GetAtespace', 'GetAtespaceAccessPolicy', 'GetActor']
    raw.space_uid = 'reused-name-new-uid'
    with pytest.raises(WorkspaceUnavailableError, match='identity'):
        await api.call('GetActor', {})
    assert raw.calls[-1] == 'GetAtespace'
    raw.space_uid = 'space-uid'
    raw.policy = {'bindings': [{'role': 'editor', 'members': ['user:system:serviceaccount:moyai:worker', 'user:other']}]}
    with pytest.raises(WorkspaceUnavailableError, match='(?i)exclusive'):
        await api.call('GetActor', {})
    raw.subject = 'system:serviceaccount:other:owner'
    with pytest.raises(WorkspaceUnavailableError, match='(?i)identity'):
        await api.call('GetActor', {})
