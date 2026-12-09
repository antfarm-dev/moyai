"""The bounded test deployment must be generated only with immutable images."""
import hashlib
import importlib.util
from pathlib import Path

import pytest


@pytest.fixture
def renderer():
    path = Path(__file__).resolve().parents[2] / 'integration/substrate_poc/render_gitops.py'
    assert path.exists(), 'GitOps renderer is missing'
    spec = importlib.util.spec_from_file_location('render_gitops', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_rejects_mutable_images(renderer):
    with pytest.raises(ValueError, match='digest'):
        renderer.render('registry/broker:latest', 'registry/guest:latest', 'moyai-poc-123456789abc', 'actor-a', 'actor-b', 'test-secrets')


def test_render_is_bounded_and_contains_no_secret_values(renderer):
    image = 'registry.example/test@sha256:' + 'a' * 64
    docs = renderer.render(image, image, 'moyai-poc-123456789abc', 'actor-a', 'actor-b', 'test-secrets')
    objects = {(x['kind'], x['metadata']['name']): x for x in docs}
    assert objects['Namespace', 'moyai-substrate-test']['metadata']['labels']['ate.dev/api-access'] == 'true'
    job = objects['Job', 'moyai-substrate-test-broker']
    pod = job['spec']['template']['spec']
    assert job['spec']['activeDeadlineSeconds'] <= 1800
    assert pod['automountServiceAccountToken'] is False
    assert pod['containers'][0]['image'] == image
    assert any(x.get('secret', {}).get('secretName') == 'test-secrets' for x in pod['volumes'])
    assert not any(x['kind'] == 'Secret' for x in docs)
    assert ('NetworkPolicy', 'default-deny') in objects


def test_driver_egress_is_limited_to_broker(renderer):
    image = 'registry.example/test@sha256:' + 'a' * 64
    docs = renderer.render(image, image, 'moyai-poc-123456789abc', 'actor-a', 'actor-b', 'test-secrets')
    policies = {x['metadata']['name']: x for x in docs if x['kind'] == 'NetworkPolicy'}
    policy = policies['driver-egress']['spec']
    assert policy['podSelector']['matchLabels']['app'] == 'moyai-substrate-test-driver'
    assert any(rule.get('to', [{}])[0].get('podSelector', {}).get('matchLabels', {}).get('app') == 'moyai-substrate-test-broker' for rule in policy['egress'])


def test_broker_uses_preprovisioned_atespace_identity(renderer):
    image = 'registry.example/test@sha256:' + 'a' * 64
    docs = renderer.render(image, image, 'moyai-poc-123456789abc', 'actor-a', 'actor-b',
                           'test-secrets', existing_space_uid='11111111-2222-4333-8444-555555555555')
    job = next(x for x in docs if x['kind'] == 'Job' and x['metadata']['name'] == 'moyai-substrate-test-broker')
    env = {e['name']: e['value'] for e in job['spec']['template']['spec']['containers'][0]['env']}
    assert env['POC_EXISTING_ATESPACE_UID'] == '11111111-2222-4333-8444-555555555555'


def test_driver_job_has_separate_digest_and_only_session_credentials(renderer):
    broker = 'registry.example/broker@sha256:' + 'a' * 64
    guest = 'registry.example/guest@sha256:' + 'b' * 64
    driver = 'registry.example/driver@sha256:' + 'c' * 64
    actors = ['actor-' + hashlib.sha256(key.encode()).hexdigest()[:24] for key in ('session-a', 'session-b')]
    docs = renderer.render(broker, guest, 'moyai-poc-123456789abc', *actors, 'test-secrets', driver_image=driver)
    job = next(x for x in docs if x['kind'] == 'Job' and x['metadata']['name'] == 'moyai-substrate-test-driver')
    pod = job['spec']['template']['spec']
    assert pod['containers'][0]['image'] == driver
    assert pod['containers'][0]['args'][pod['containers'][0]['args'].index('--actor-prefix') + 1] == 'actor'
    assert '--token-map-file' in pod['containers'][0]['args']
    secret = next(v['secret'] for v in pod['volumes'] if 'secret' in v)
    assert {x['key'] for x in secret['items']} == {'session-a-token', 'session-b-token', 'tls.crt'}
    assert pod['automountServiceAccountToken'] is False


def test_driver_rejects_actors_inconsistent_with_provider_binding(renderer):
    image = 'registry.example/test@sha256:' + 'a' * 64
    with pytest.raises(ValueError, match='session'):
        renderer.render(image, image, 'moyai-poc-123456789abc', 'actor-a', 'actor-b', 'test-secrets', driver_image=image)


def test_cleanup_job_is_separate_and_receives_only_cleanup_credentials(renderer):
    image = 'registry.example/driver@sha256:' + 'a' * 64
    job = renderer.render_cleanup(image, 'test-secrets')
    pod = job['spec']['template']['spec']
    assert job['kind'] == 'Job'
    assert pod['automountServiceAccountToken'] is False
    assert pod['containers'][0]['command'] == ['python', '/opt/driver/cleanup.py']
    secret = pod['volumes'][0]['secret']
    assert {x['key'] for x in secret['items']} == {'session-a-token', 'session-b-token', 'operator-token', 'tls.crt'}
