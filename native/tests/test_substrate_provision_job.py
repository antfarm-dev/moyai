"""Lost-ACK, restart, ownership and privilege boundaries for GitOps provisioning."""
import base64
import copy
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from grpclib.const import Status
from grpclib.exceptions import GRPCError
from integration.substrate_install import substrate_bootstrap as manifests
from integration.substrate_install.private_registry import GUEST_TARGET, MIRROR_NAME
from integration.substrate_install.provision import plan, provision
from integration.substrate_install.provision_job import Receipt, public_key, reconcile, wait_inputs
from integration.substrate_install.sync_registry_secret import KubernetesHTTPError


def desired():
    return plan('moyai-local', 'user:system:serviceaccount:moyai:moyai-worker', GUEST_TARGET,
                base64.b64encode(b'p' * 32).decode())


def space(uid='space-uid'):
    return {'metadata': {'name': 'moyai-local', 'uid': uid}}


def template():
    value = copy.deepcopy(desired()['template'])
    value['metadata']['uid'] = 'template-uid'
    return value


class Kube:
    def __init__(self):
        self.value = {'metadata': {'uid': 'receipt-uid', 'resourceVersion': '1',
            'annotations': {'moyai.dev/provisioning-state': 'v1'}},
            'data': {'state.json': json.dumps({'version':1,'phase':'empty'})}}
        self.writes = []

    def __call__(self, method, namespace, name, body=None, *, resource='configmaps'):
        assert (namespace, name, resource) == ('ate-system', 'moyai-substrate-state', 'configmaps')
        if method == 'PATCH':
            if body['metadata']['resourceVersion'] != self.value['metadata']['resourceVersion']:
                raise KubernetesHTTPError(409)
            self.value['data'].update(body['data'])
            self.value['metadata']['resourceVersion'] = str(int(self.value['metadata']['resourceVersion']) + 1)
            self.writes.append(json.loads(body['data']['state.json']))
        return copy.deepcopy(self.value)


def new_api():
    return AsyncMock(call=AsyncMock(side_effect=[GRPCError(Status.NOT_FOUND), space(), desired()['policy'],
                                               GRPCError(Status.NOT_FOUND), template()]))


async def test_create_fences_each_mutation_and_records_only_public_confirmed_identities():
    kube, api = Kube(), new_api()
    result = await reconcile(api, desired(), Receipt(kube))
    assert result == {'atespace':'moyai-local','atespace_uid':'space-uid',
                      'template':template()['metadata']['name'],'template_uid':'template-uid'}
    assert [r.get('operation') for r in kube.writes] == ['CreateAtespace','CreateAtespaceAccessPolicy','CreateActorTemplate',None]
    assert [r['phase'] for r in kube.writes] == ['pending','pending','pending','complete']
    assert kube.writes[-1]['result'] == result
    assert 'PRIVATE KEY' not in json.dumps(kube.value)
    assert not any(c.args[0].startswith(('Delete','Update','Resume','CreateActor')) and c.args[0] != 'CreateActorTemplate'
                   for c in api.call.await_args_list)


@pytest.mark.parametrize('operation_index', [1,2,4])
async def test_lost_creation_ack_survives_restart_without_repeating_any_mutation(operation_index):
    kube, api = Kube(), new_api()
    responses = [GRPCError(Status.NOT_FOUND),space(),desired()['policy'],GRPCError(Status.NOT_FOUND),template()]
    responses[operation_index] = TimeoutError('lost ack')
    api.call.side_effect = responses
    with pytest.raises(TimeoutError): await reconcile(api, desired(), Receipt(kube))
    receipt = Receipt(kube)
    assert receipt.state['phase'] == 'pending'
    fresh_api = AsyncMock()
    with pytest.raises(ValueError, match='uncertain'):
        await reconcile(fresh_api, desired(), receipt)
    assert fresh_api.call.await_count == 0


async def test_concurrent_stale_receipt_cannot_create_after_a_conflicting_claim():
    kube = Kube()
    first, stale = Receipt(kube), Receipt(kube)
    api = AsyncMock(call=AsyncMock(side_effect=[GRPCError(Status.NOT_FOUND),TimeoutError()]))
    with pytest.raises(TimeoutError): await reconcile(api, desired(), first)
    competing = AsyncMock(call=AsyncMock(side_effect=[GRPCError(Status.NOT_FOUND)]))
    with pytest.raises(KubernetesHTTPError) as error:
        await reconcile(competing, desired(), stale)
    assert error.value.status == 409
    assert [c.args[0] for c in competing.call.await_args_list] == ['GetAtespace']


async def test_complete_generation_verifies_without_writes_or_recreation():
    kube = Kube()
    await reconcile(new_api(), desired(), Receipt(kube))
    writes = len(kube.writes)
    api = AsyncMock(call=AsyncMock(side_effect=[space(),desired()['policy'],template()]))
    result = await reconcile(api, desired(), Receipt(kube))
    assert result['atespace_uid'] == 'space-uid'
    assert len(kube.writes) == writes
    assert [c.args[0] for c in api.call.await_args_list] == ['GetAtespace','GetAtespaceAccessPolicy','GetActorTemplate']
    missing = AsyncMock(call=AsyncMock(side_effect=[space(),desired()['policy'],GRPCError(Status.NOT_FOUND)]))
    with pytest.raises(ValueError, match='refusing recreation'):
        await reconcile(missing, desired(), Receipt(kube))
    assert missing.call.await_count == 3


async def test_key_or_image_rotation_and_replaced_uid_never_silently_adopt_resources():
    kube = Kube()
    await reconcile(new_api(), desired(), Receipt(kube))
    changed = desired()
    changed['template']['containers'][0]['image'] += '-changed'
    api = AsyncMock()
    with pytest.raises(ValueError, match='generation changed'):
        await reconcile(api, changed, Receipt(kube))
    assert api.call.await_count == 0
    api.call.side_effect = [space('different-space-uid')]
    with pytest.raises(ValueError, match='identity'):
        await reconcile(api, desired(), Receipt(kube))
    assert api.call.await_count == 1
    changed_template = template()
    changed_template['metadata']['uid'] = 'new-template-uid'
    api.call.side_effect = [space(),desired()['policy'],changed_template]
    with pytest.raises(ValueError, match='identity changed'):
        await reconcile(api, desired(), Receipt(kube))


async def test_explicit_reviewed_recovery_verifies_uid_policy_and_existing_template():
    kube, api = Kube(), new_api()
    api.call.side_effect = [GRPCError(Status.NOT_FOUND),TimeoutError()]
    with pytest.raises(TimeoutError): await reconcile(api, desired(), Receipt(kube))
    api.call.side_effect = [space(),desired()['policy'],template()]
    await reconcile(api, desired(), Receipt(kube), recovery_uid='space-uid')
    assert Receipt(kube).state['phase'] == 'complete'
    assert [c.args[0] for c in api.call.await_args_list][-3:] == ['GetAtespace','GetAtespaceAccessPolicy','GetActorTemplate']


async def test_unexpected_egress_in_existing_template_is_rejected():
    value = template()
    value['golden_egress_policy'] = {'rules':[{}]}
    api = AsyncMock(call=AsyncMock(side_effect=[space(),desired()['policy'],value]))
    with pytest.raises(ValueError, match='egress'):
        await provision(api, desired(), expected_uid='space-uid', verify_only=True)


def signing_secret():
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption())
    return {'data': {'signing-key.pem':base64.b64encode(pem).decode()}}, key


async def test_waits_for_verified_mirror_and_derives_only_public_signing_key():
    secret, key = signing_secret()
    kube = Mock(side_effect=[{'status': {'conditions': [{'type':'Complete','status':'True'}]}},secret])
    public = await wait_inputs(kube, MIRROR_NAME, timeout=0)
    assert base64.b64decode(public) == key.public_key().public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw)
    assert public_key(secret) == public
    assert kube.call_args_list[0].args == ('GET','antfarm',MIRROR_NAME)
    assert kube.call_args_list[1].args == ('GET','moyai','moyai-substrate-signing')


@pytest.mark.parametrize('result', [
    {'status': {'conditions': [{'type':'Failed','status':'True'}]}}, {}, KubernetesHTTPError(403),
])
async def test_failed_or_incomplete_dependencies_cannot_reach_the_privileged_api(result):
    kube = Mock(side_effect=[result])
    with pytest.raises((ValueError,KubernetesHTTPError)):
        await wait_inputs(kube, MIRROR_NAME, timeout=0)
    assert kube.call_count == 1


def test_bootstrap_authority_never_enters_worker_identity_or_untrusted_guest():
    objects = manifests.resources()
    job, = [o for o in objects if o['kind']=='Job']
    pod = job['spec']['template']['spec']
    assert job['metadata']['namespace'] == 'ate-system'
    assert pod['serviceAccountName'] == 'substrate-bootstrap-owner'
    assert pod['automountServiceAccountToken'] is False
    assert pod['imagePullSecrets'] == [{'name':'moyai-ghcr-pull'}]
    assert job['spec']['backoffLimit'] == 0
    assert '--recovery-uid' not in pod['containers'][0]['args']
    assert GUEST_TARGET in pod['containers'][0]['args']
    assert not any(o['kind'].startswith('Cluster') for o in objects)
    for binding in (o for o in objects if o['kind']=='RoleBinding'):
        assert binding['subjects'] == [{'kind':'ServiceAccount','name':'substrate-bootstrap-owner','namespace':'ate-system'}]
    roles = [o for o in objects if o['kind']=='Role']
    assert len(roles)==3
    assert all(len(o['rules'])==1 and len(o['rules'][0]['resourceNames'])==1 for o in roles)
    assert not any('create' in o['rules'][0]['verbs'] or 'list' in o['rules'][0]['verbs'] for o in roles)
    assert manifests.application_options()['jsonPointers'] == ['/data/state.json']
    denied = next(o for o in objects if o['kind']=='NetworkPolicy' and o['metadata']['name']=='moyai-substrate-provision')
    assert '0.0.0.0/0' not in json.dumps(denied)


def test_mounted_module_tree_imports_without_downloads_or_cluster_side_effects(tmp_path):
    objects = manifests.resources()
    config = next(o for o in objects if o['kind']=='ConfigMap' and 'provision_job.py' in o.get('data',{}))
    job = next(o for o in objects if o['kind']=='Job')
    volume = next(v for v in job['spec']['template']['spec']['volumes'] if v['name']=='config')
    for item in volume['configMap']['items']:
        dest = tmp_path/item['path']
        dest.parent.mkdir(parents=True,exist_ok=True)
        dest.write_text(config['data'][item['key']])
    root = Path(__file__).resolve().parents[2]
    env = dict(os.environ,PYTHONPATH=str(tmp_path)+os.pathsep+str(root/'native/src'))
    result = subprocess.run([sys.executable,'-B','-m','integration.substrate_install.provision_job','--help'],
                            cwd=tmp_path,env=env,capture_output=True,text=True,check=False)
    assert result.returncode==0, result.stderr
    assert '--recovery-uid' in result.stdout
    normal = next(o for o in objects if o['kind']=='Job')['metadata']['name']
    recovery = next(o for o in manifests.resources(recovery_uid='space-uid') if o['kind']=='Job')['metadata']['name']
    assert normal!=recovery
