"""Offline fleet rendering and create-only operator provisioning contracts."""
import base64
import copy
import json
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from grpclib.const import Status
from grpclib.exceptions import GRPCError
from integration.substrate_install.provision import plan, provision
from integration.substrate_install.render_fleet import render

IMAGE = 'ghcr.io/antfarm-dev/moyai-substrate@sha256:' + 'a' * 64
KEY = base64.b64encode(b'p' * 32).decode()


def test_fleet_has_longest_prefix_route_automatic_sync_and_no_global_credentials():
    app, resources = render(revision='a' * 40, image=IMAGE, atespace='moyai-local',
                            atespace_uid='space-uid', template='guest-v1', model='gpt-6.1-sol')
    assert app['spec']['syncPolicy']['automated'] == {'prune': True, 'selfHeal': True}
    assert app['spec']['sources'][0]['targetRevision'] == 'a' * 40
    values = app['spec']['sources'][0]['helm']['valuesObject']
    assert values['publicUrl'] == 'https://litellm.antfarm.dev/moyai'
    assert values['serviceAccount']['name'] == 'moyai-worker'
    assert 'LITELLM_API_KEY' not in values['config']
    route = next(r for r in resources if r['kind'] == 'HTTPRoute')
    assert route['spec']['rules'][0]['matches'][0]['path']['value'] == '/moyai'
    assert route['spec']['rules'][0]['backendRefs'][0] == {'name': 'moyai-moyai', 'port': 8080}
    assert resources[0]['metadata']['labels']['ate.dev/api-access'] == 'true'
    network = next(r for r in resources if r['kind'] == 'NetworkPolicy' and r['metadata']['name'] == 'moyai')
    assert network['spec']['egress'][-1] == {'to': [{'ipBlock': {'cidr': '192.168.2.245/32'}}],
        'ports': [{'port': 443, 'protocol': 'TCP'}]}


def test_rendered_values_pass_helm_and_match_worker_identity(tmp_path):
    app, _ = render(revision='a' * 40, image=IMAGE, atespace='moyai-local',
                     atespace_uid='space-uid', template='guest-v1', model='gpt-6.1-sol')
    values = tmp_path / 'values.json'
    values.write_text(json.dumps(app['spec']['sources'][0]['helm']['valuesObject']))
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(['helm', 'template', 'moyai', str(root / 'charts/moyai'),
                             '--namespace', 'moyai', '--kube-version', '1.36.0', '-f', str(values)],
                            check=True, capture_output=True, text=True)
    assert 'user:system:serviceaccount:moyai:moyai-worker' in result.stdout
    assert 'SUBSTRATE_ATESPACE_UID: "space-uid"' in result.stdout


@pytest.mark.parametrize('override', [{'revision': 'main'}, {'image': IMAGE.split('@')[0] + ':latest'},
    {'atespace_uid': ''}, {'template': '../unsafe'}, {'pull_secret': 'invalid/secret'}, {'broker_egress_ip': '192.168.2.0/24'}])
def test_fleet_renderer_rejects_unpinned_or_invalid_inputs(override):
    args = {'revision': 'a' * 40, 'image': IMAGE, 'atespace': 'moyai-local',
            'atespace_uid': 'space-uid', 'template': 'guest-v1', 'model': 'gpt-6.1-sol'}
    with pytest.raises(ValueError):
        render(**(args | override))


def test_template_is_versioned_by_signing_key_and_image_without_private_credentials():
    a = plan('moyai-local', 'user:system:serviceaccount:moyai:moyai-worker', IMAGE, KEY)
    b = plan('moyai-local', 'user:system:serviceaccount:moyai:moyai-worker', IMAGE.replace('a' * 64, 'b' * 64), KEY)
    c = plan('moyai-local', 'user:system:serviceaccount:moyai:moyai-worker', IMAGE, base64.b64encode(b'q' * 32).decode())
    assert len({x['template']['metadata']['name'] for x in (a, b, c)}) == 3
    assert a['policy']['bindings'] == [{'role': 'editor', 'members': ['user:system:serviceaccount:moyai:moyai-worker']}]
    assert a['template']['containers'][0]['env'] == [{'name': 'MOYAI_GUEST_PUBLIC_KEY', 'value': KEY}]
    from google.protobuf.json_format import MessageToDict, ParseDict

    from moyai import substrate_ateapi_pb2 as pb
    assert MessageToDict(ParseDict(a['template'], pb.ActorTemplate()), preserving_proto_field_name=True) == a['template']
    container = a['template']['containers'][0]
    assert container['volume_mounts'] == [{'name': 'identity', 'mount_path': '/run/moyai'}]
    assert container['wakeup_probe']['http_get'] == {'path': '/health', 'port': 80}
    assert a['template']['volumes'][0]['system_info']['data_sources'][0]['actor_metadata']['items'][0] == {
        'field': 'ACTOR_METADATA_FIELD_UID', 'path': 'uid'}
    assert 'golden_egress_policy' not in a['template']


def desired():
    return plan('moyai-local', 'user:system:serviceaccount:moyai:moyai-worker', IMAGE, KEY)


async def test_provision_refuses_adoption_of_existing_space_without_uid():
    api = AsyncMock()
    api.call.return_value = {'metadata': {'name': 'moyai-local', 'uid': 'space-uid'}}
    with pytest.raises(ValueError, match='refusing adoption'):
        await provision(api, desired())
    assert api.call.await_count == 1


async def test_provision_verifies_existing_policy_and_template_without_mutations():
    plan = desired()
    template = copy.deepcopy(plan['template'])
    template['metadata']['uid'] = 'template-uid'
    api = AsyncMock()
    api.call.side_effect = [{'metadata': {'name': 'moyai-local', 'uid': 'space-uid'}}, plan['policy'], template]
    result = await provision(api, plan, expected_uid='space-uid')
    assert result['atespace_uid'] == 'space-uid'
    assert all(call.args[0].startswith('Get') for call in api.call.await_args_list)


async def test_provision_does_not_retry_lost_create_ack_or_delete_resources():
    api = AsyncMock()
    api.call.side_effect = [GRPCError(Status.NOT_FOUND), TimeoutError()]
    with pytest.raises(TimeoutError):
        await provision(api, desired())
    assert [c.args[0] for c in api.call.await_args_list] == ['GetAtespace', 'CreateAtespace']


async def test_provision_refuses_policy_changes_and_atespace_replacement():
    api = AsyncMock()
    api.call.side_effect = [{'metadata': {'name': 'moyai-local', 'uid': 'space-uid'}}, {'bindings': []}]
    with pytest.raises(ValueError, match='policy differs'):
        await provision(api, desired(), expected_uid='space-uid')
    api.call.reset_mock()
    api.call.side_effect = [{'metadata': {'name': 'moyai-local', 'uid': 'new-uid'}}]
    with pytest.raises(ValueError, match='identity'):
        await provision(api, desired(), expected_uid='space-uid')
    assert api.call.await_count == 1



def test_written_resources_include_shared_gitops_secret_references_once(tmp_path):
    import yaml
    from integration.substrate_install.render_fleet import write_resources
    _, resources = render(revision='a' * 40, image=IMAGE, atespace='moyai-local',
                          atespace_uid='space-uid', template='guest-v1', model='gpt-6.1-sol')
    write_resources(tmp_path, resources)
    shared = list(yaml.safe_load_all(subprocess.check_output(
        ['kubectl', 'kustomize', str(tmp_path / 'secrets')], text=True)))
    assert len(shared) == 6
    assert {obj['kind'] for obj in shared} == {'Namespace', 'OnePasswordItem'}
    full = list(yaml.safe_load_all(subprocess.check_output(
        ['kubectl', 'kustomize', str(tmp_path / 'resources')], text=True)))
    assert len(full) == 25
    keys = [(obj['kind'], obj['metadata'].get('namespace'), obj['metadata']['name']) for obj in full]
    assert len(keys) == len(set(keys))
    write_resources(tmp_path, resources)
    assert list(yaml.safe_load_all(subprocess.check_output(
        ['kubectl', 'kustomize', str(tmp_path / 'resources')], text=True))) == full



def test_cnpg_owns_app_credentials_and_reconciles_separate_temporal_databases():
    app, objects = render(revision='a' * 40, image=IMAGE, atespace='moyai-local',
                          atespace_uid='space-uid', template='guest-v1', model='gpt-6.1-sol')
    cluster = next(o for o in objects if o['kind'] == 'Cluster')
    spec = cluster['spec']
    assert spec['instances'] == 1 and spec['storage']['storageClass'] == 'longhorn'
    assert spec['imageName'] == 'ghcr.io/cloudnative-pg/postgresql:18.6-system-trixie'
    assert spec['enableSuperuserAccess'] is False
    assert spec['bootstrap']['initdb']['owner'] == 'moyai'
    assert 'secret' not in spec['bootstrap']['initdb']
    assert spec['managed']['roles'][0]['passwordSecret'] == {'name': 'moyai-temporal'}
    role = spec['managed']['roles'][0]
    assert role['name'] == 'temporal' and not role['superuser'] and not role['createdb'] and not role['createrole']
    databases = [o for o in objects if o['kind'] == 'Database']
    assert {d['spec']['name'] for d in databases} == {'temporal', 'temporal_visibility'}
    assert all(d['spec']['owner'] == 'temporal' and d['spec']['databaseReclaimPolicy'] == 'retain' for d in databases)
    assert all('Prune=false,Delete=false' == o['metadata']['annotations']['argocd.argoproj.io/sync-options'] for o in [cluster, *databases])
    names = {o['metadata']['name'] for o in objects if o['kind'] == 'OnePasswordItem'}
    assert names == {'moyai-runtime', 'moyai-s3', 'moyai-substrate-signing', 'moyai-temporal', 'moyai-pg-backups'}
    values = app['spec']['sources'][0]['helm']['valuesObject']
    assert values['objectStorageSecret'] == 'moyai-s3'
    assert values['config']['OBJECT_STORAGE_BUCKET'] == 'moyai'
    assert values['config']['OBJECT_STORAGE_ENDPOINT'] == 'https://s3.antfarm.dev'
    assert values['postgresql']['enabled'] is False
    assert (values['databaseSecret'], values['databaseSecretKey'], values['databaseCASecret']) == ('pg-app', 'uri', 'pg-ca')
    assert values['temporal']['database']['existingSecret'] == 'moyai-temporal'


def test_cnpg_backups_and_management_access_are_explicit_and_scoped():
    from integration.substrate_install.cnpg import API_ENDPOINTS, API_SERVICE
    _, objects = render(revision='a' * 40, image=IMAGE, atespace='moyai-local',
                        atespace_uid='space-uid', template='guest-v1', model='gpt-6.1-sol')
    cluster = next(o for o in objects if o['kind'] == 'Cluster')
    assert cluster['spec']['backup']['barmanObjectStore']['destinationPath'] == 's3://pg-backups/moyai'
    assert cluster['spec']['backup']['retentionPolicy'] == '3d'
    backup = next(o for o in objects if o['kind'] == 'ScheduledBackup')
    assert backup['spec']['immediate'] is True
    assert backup['spec']['cluster'] == {'name': 'pg'}
    policy = next(o for o in objects if o['metadata']['name'] == 'moyai-postgres-management')
    assert policy['spec']['podSelector'] == {'matchLabels': {'cnpg.io/cluster': 'pg'}}
    addresses = {peer['ipBlock']['cidr'] for rule in policy['spec']['egress'] for peer in rule['to'] if 'ipBlock' in peer}
    assert addresses == {ip + '/32' for ip in (*API_ENDPOINTS, API_SERVICE)}
    management = policy['spec']['ingress'][1]
    assert management['from'][0]['namespaceSelector']['matchLabels']['kubernetes.io/metadata.name'] == 'cnpg-system'
    assert management['ports'] == [{'protocol': 'TCP', 'port': 8000}]



def test_automatic_pruning_preserves_database_namespace_credentials_and_backup_dependencies():
    _, objects = render(revision='a' * 40, image=IMAGE, atespace='moyai-local',
                        atespace_uid='space-uid', template='guest-v1', model='gpt-6.1-sol')
    protected = [o for o in objects if o['kind'] in {'Namespace', 'OnePasswordItem', 'Cluster', 'Database', 'ScheduledBackup'}
                 or o['metadata']['name'] == 'moyai-postgres-management']
    assert len(protected) == 11
    assert all(o['metadata']['annotations']['argocd.argoproj.io/sync-options'] == 'Prune=false,Delete=false' for o in protected)


def test_cli_writes_one_canonical_automated_application(tmp_path, monkeypatch):
    import sys

    import yaml
    from integration.substrate_install.render_fleet import main
    monkeypatch.setattr(sys, 'argv', ['render_fleet', '--revision', 'a' * 40, '--image', IMAGE,
        '--atespace', 'moyai-local', '--atespace-uid', 'space-uid', '--template', 'guest-v1',
        '--model', 'gpt-6.1-sol', '--output', str(tmp_path)])
    main()
    app = yaml.safe_load((tmp_path / 'moyai-app.yaml').read_text())
    assert app['metadata']['name'] == 'moyai'
    assert app['spec']['syncPolicy']['automated'] == {'prune': True, 'selfHeal': True}
    assert not (tmp_path / 'application.yaml').exists()
