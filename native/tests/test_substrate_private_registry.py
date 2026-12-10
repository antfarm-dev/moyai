"""Private-image delivery contracts; all credentials are synthetic."""
import base64
import copy
import hashlib
import json
import os
import subprocess
import sys
from unittest.mock import Mock

import pytest
from integration.substrate_install import private_registry as registry
from integration.substrate_install import sync_registry_secret as sync


def secret(password='synthetic-test-password'):
    auth = base64.b64encode(f'package-reader:{password}'.encode()).decode()
    config = {'auths': {'ghcr.io': {'auth': auth}, 'other.example': {'auth': 'NEVER-COPY'}},
              'credsStore': 'NEVER-COPY'}
    return {'type': sync.SECRET_TYPE, 'data': {'.dockerconfigjson': base64.b64encode(json.dumps(config).encode()).decode()}}


def placeholder():
    return copy.deepcopy(next(o for o in registry.resources() if o['kind'] == 'Secret')) | {
        'metadata': {'resourceVersion': '42', 'annotations': {sync.SOURCE_ANNOTATION: sync.SOURCE_PATH}}}


def test_copy_only_ghcr_auth_with_version_fence_and_no_other_source_secrets():
    api = Mock(side_effect=[secret(), placeholder(), {}])
    assert sync.synchronize(api) is True
    assert api.call_args_list[0].args == ('GET', 'antfarm', 'ghcr-pull-secret')
    assert api.call_args_list[1].args == ('GET', 'moyai', 'ghcr-pull-secret')
    method, namespace, name, patch = api.call_args.args
    assert (method, namespace, name) == ('PATCH','moyai','ghcr-pull-secret')
    assert patch['metadata'] == {'resourceVersion':'42'}
    decoded = json.loads(base64.b64decode(patch['data']['.dockerconfigjson']))
    assert list(decoded['auths']) == ['ghcr.io']
    assert list(decoded) == ['auths']
    assert 'NEVER-COPY' not in json.dumps(decoded)


def test_no_op_and_source_rotation_do_not_recreate_or_reset_accounts():
    target = placeholder()
    target['data']['.dockerconfigjson'] = sync.ghcr_config(secret())
    api = Mock(side_effect=[secret(), target])
    assert sync.synchronize(api) is False and api.call_count == 2
    api = Mock(side_effect=[secret('changed'), target, {}])
    assert sync.synchronize(api) is True and api.call_count == 3
    assert api.call_args.args[3]['data']['.dockerconfigjson'] == sync.ghcr_config(secret('changed'))


@pytest.mark.parametrize('source', [
    {}, {'type': 'Opaque'}, {'type': sync.SECRET_TYPE, 'data': {'.dockerconfigjson':'bad-base64'}},
    {'type': sync.SECRET_TYPE, 'data': {'.dockerconfigjson':base64.b64encode(b'{"auths":{}}').decode()}},
])
def test_invalid_source_never_modifies_target(source):
    api = Mock(return_value=source)
    with pytest.raises(ValueError): sync.synchronize(api)
    assert api.call_count == 1


@pytest.mark.parametrize('change', [
    {'type':'Opaque'}, {'metadata': {'resourceVersion':'42'}},
    {'metadata': {'annotations': {sync.SOURCE_ANNOTATION: sync.SOURCE_PATH}}},
])
def test_never_adopts_unmarked_or_unfenced_target(change):
    api = Mock(side_effect=[secret(), placeholder() | change])
    with pytest.raises(ValueError): sync.synchronize(api)
    assert api.call_count == 2


def test_conflicting_patch_is_not_retried_and_no_secret_is_logged(monkeypatch, capsys):
    api = Mock(side_effect=[secret(), placeholder(), RuntimeError('SYNTHETIC-DO-NOT-LOG')])
    monkeypatch.setattr(sync, 'KubernetesAPI', lambda: api)
    with pytest.raises(SystemExit) as error: sync.main()
    assert 'SYNTHETIC-DO-NOT-LOG' not in str(error.value) + capsys.readouterr().out
    assert api.call_count == 3


def test_kubernetes_redirect_never_forwards_service_account_authorization():
    with pytest.raises(RuntimeError, match='redirect'):
        sync.NoRedirect().redirect_request(None, None, 302, '', {}, 'https://outside.example')


def test_rbac_is_namespace_and_name_scoped_without_create_list_or_cluster_roles():
    objects = registry.resources()
    assert not any(o['kind'].startswith('Cluster') for o in objects)
    roles = [o for o in objects if o['kind'] == 'Role']
    assert len(roles) == 3
    for role in roles:
        rule, = role['rules']
        assert rule['apiGroups'] == [''] and rule['resources'] == ['secrets']
        assert rule['resourceNames'] == (['moyai-ghcr-pull'] if role['metadata']['namespace']=='ate-system' else ['ghcr-pull-secret'])
        assert rule['verbs'] == (['get'] if role['metadata']['namespace'] == 'antfarm' else ['get', 'patch'])
    for binding in (o for o in objects if o['kind'] == 'RoleBinding'):
        assert binding['subjects'] == [{'kind':'ServiceAccount','name':'moyai-registry-sync','namespace':'moyai'}]
    blanks = [o for o in objects if o['kind'] == 'Secret']
    assert len(blanks) == 2
    blank = next(o for o in blanks if o['metadata']['namespace']=='moyai')
    assert json.loads(base64.b64decode(blank['data']['.dockerconfigjson'])) == {'auths':{}}
    assert blank['metadata']['annotations']['argocd.argoproj.io/sync-options'] == 'Prune=false,Delete=false'


def test_background_sync_and_mirror_have_no_automatic_account_or_registry_exposure():
    objects = registry.resources()
    cron, = [o for o in objects if o['kind'] == 'CronJob']
    assert cron['spec']['schedule'] == '*/5 * * * *'
    assert cron['spec']['concurrencyPolicy'] == 'Forbid'
    job, = [o for o in objects if o['kind'] == 'Job']
    pod = job['spec']['template']['spec']
    assert job['metadata']['namespace'] == 'antfarm'
    assert pod['automountServiceAccountToken'] is False
    assert 'serviceAccountName' not in pod
    assert pod['volumes'][0]['secret']['secretName'] == 'ghcr-pull-secret'
    assert pod['containers'][0]['image'] == registry.SKOPEO
    assert all('/var/run/kube' != m['mountPath'] for m in pod['containers'][0]['volumeMounts'])
    assert not any(o['kind'] in {'HTTPRoute','Ingress','DaemonSet'} for o in objects)
    ingress = next(o for o in objects if o['metadata']['namespace'] == 'internal-registry')
    peer, = ingress['spec']['ingress'][0]['from']
    assert peer == {'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name':'antfarm'}},
                    'podSelector': {'matchLabels': {'app':'moyai-guest-mirror'}}}
    body = registry.mirror_script()
    assert '--preserve-digests' in body and '--src-authfile /run/ghcr/.dockerconfigjson' in body
    assert '--src-tls-verify=true --dest-tls-verify=false' in body
    assert registry.GUEST_SOURCE in body and registry.GUEST_TARGET in body
    assert 'sha256sum /work/manifest.json' in body
    assert '/data/.dockerconfigjson' in str(registry.application_options())


FAKE_SKOPEO = r'''
import json,os,sys
from pathlib import Path
args=sys.argv[1:]
p=Path(os.environ['FAKE_STATE'])
x=json.loads(p.read_text()) if p.exists() else {'copied':False,'calls':[]}
x['calls'].append(args);p.write_text(json.dumps(x))
if args[0]=='inspect':
    if not x['copied']:
        print(os.getenv('FAKE_ERROR','manifest unknown: manifest unknown'),file=sys.stderr);sys.exit(1)
    sys.stdout.buffer.write(b'test-manifest');sys.exit(0)
if args[0]=='copy':
    assert '--preserve-digests' in args and '--src-authfile' in args
    x['copied']=True;p.write_text(json.dumps(x));sys.exit(0)
raise AssertionError(args)
'''


@pytest.mark.parametrize('error', ['', 'connection refused', 'unauthorized'])
def test_mirror_verifies_bytes_and_does_not_copy_on_uncertain_reads(tmp_path, monkeypatch, error):
    binpath = tmp_path / 'bin'
    binpath.mkdir()
    tool = binpath / 'skopeo'
    tool.write_text(f'#!{sys.executable}\n' + FAKE_SKOPEO)
    tool.chmod(0o700)
    work = tmp_path / 'work'
    work.mkdir()
    state = tmp_path / 'state.json'
    digest = 'sha256:' + hashlib.sha256(b'test-manifest').hexdigest()
    monkeypatch.setattr(registry, 'GUEST_DIGEST', digest)
    script = registry.mirror_script().replace('/work', str(work))
    env = dict(os.environ, PATH=str(binpath) + os.pathsep + os.environ['PATH'], FAKE_STATE=str(state))
    if error: env['FAKE_ERROR'] = error
    result = subprocess.run(['/bin/sh', '-ec', script], capture_output=True, text=True, env=env, check=False)
    calls = json.loads(state.read_text())
    assert (result.returncode == 0) is (not error)
    assert calls['copied'] is (not error)
    if not error:
        assert 'VERIFIED guest mirror' in result.stdout
        # Rerun is read-only when the transport tag already has the intended bytes.
        assert subprocess.run(['/bin/sh','-ec',script], env=env, capture_output=True, check=False).returncode == 0
        assert sum(args[0]=='copy' for args in json.loads(state.read_text())['calls']) == 1



def test_full_application_reuses_pull_secret_and_never_broadens_the_sync_pod_network():
    from integration.substrate_install.render_fleet import render
    app, objects = render(revision='a' * 40, image='ghcr.io/antfarm-dev/moyai-substrate@sha256:' + 'a' * 64,
                          atespace='moyai-local', atespace_uid='space-uid', template='guest-v1', model='gpt-6.1-sol')
    assert app['spec']['sources'][0]['helm']['valuesObject']['imagePullSecrets'] == [{'name':'ghcr-pull-secret'}]
    assert app['spec']['ignoreDifferences'][:2] == registry.application_options()['ignoreDifferences']
    assert 'RespectIgnoreDifferences=true' in app['spec']['syncPolicy']['syncOptions']
    policy = next(o for o in objects if o['kind'] == 'NetworkPolicy' and o['metadata']['name'] == 'moyai')
    assert policy['spec']['podSelector'] == {'matchExpressions': [{'key':'app','operator':'NotIn','values':['moyai-registry-sync']}]}



def test_bootstrap_pull_credential_has_a_separate_named_namespace_destination():
    from integration.substrate_install.sync_registry_secret import TARGETS
    assert TARGETS == {'moyai':'ghcr-pull-secret','ate-system':'moyai-ghcr-pull'}
    api = Mock(side_effect=[secret(),placeholder(),{}])
    assert sync.synchronize(api,target_namespace='ate-system') is True
    assert api.call_args.args[:3] == ('PATCH','ate-system','moyai-ghcr-pull')
    api.reset_mock()
    with pytest.raises(ValueError): sync.synchronize(api,target_namespace='unapproved')
    assert api.call_count == 0
