"""Reviewable in-cluster build jobs must use only explicit source files."""
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.fixture
def renderer():
    path = Path(__file__).resolve().parents[2] / 'integration/substrate_poc/render_build.py'
    spec = importlib.util.spec_from_file_location('render_build', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_build_jobs_are_bounded_and_have_no_cluster_credentials(renderer):
    items = renderer.render('10.43.250.50:5000', 'test-123456')
    jobs = [x for x in items if x['kind'] == 'Job']
    assert len(jobs) == 3
    for job in jobs:
        pod = job['spec']['template']['spec']
        assert pod['nodeSelector']['kubernetes.io/arch'] == 'amd64'
        assert '--context=dir:///build-context' in pod['containers'][0]['args']
        assert pod['automountServiceAccountToken'] is False
        assert job['spec']['backoffLimit'] == 0
        assert job['spec']['activeDeadlineSeconds'] <= 1800
        assert pod['initContainers'][0]['name'] == 'materialize-context'
        assert 'follow_symlinks=True' in pod['initContainers'][0]['args'][0]
        assert any(v['name'] == 'context' and 'emptyDir' in v for v in pod['volumes'])
        assert pod['containers'][0]['image'].endswith('@sha256:2fa20b0a4b40c7db72b479d57e55c2cf79f2178533b2d3bcbd129d6bd3c087ed')
    assert not any(x['kind'] == 'Secret' for x in items)


def test_build_rejects_arbitrary_registry_or_tag(renderer):
    with pytest.raises(ValueError):
        renderer.render('evil.example/registry', 'latest')


def test_projected_context_contains_exact_current_build_inputs(renderer):
    items = renderer.render('10.43.250.50:5000', 'test-123456')
    configs = {x['metadata']['name']: x for x in items if x['kind'] == 'ConfigMap'}
    for job in (x for x in items if x['kind'] == 'Job'):
        projected = next(v['configMap'] for v in job['spec']['template']['spec']['volumes'] if 'configMap' in v)
        config = configs[projected['name']]
        files = {item['path']: config['data'][item['key']] for item in projected['items']}
        assert files['Dockerfile']
        for line in files['Dockerfile'].splitlines():
            if line.startswith('COPY '):
                for source in line.split()[1:-1]:
                    assert source in files, f'{job["metadata"]["name"]}: missing {source}'
        assert all('PRIVATE KEY' not in content for content in files.values())


def test_materialization_copies_projected_symlinks_as_regular_files(renderer, tmp_path):
    items = renderer.render('10.43.250.50:5000', 'test-123456')
    config = next(x for x in items if x['kind'] == 'ConfigMap')
    job = next(x for x in items if x['kind'] == 'Job')
    projected = tmp_path / 'projected'
    workspace = tmp_path / 'workspace'
    projected.mkdir()
    data = projected / '..data'
    data.mkdir()
    for entry in job['spec']['template']['spec']['volumes'][0]['configMap']['items']:
        source = data / entry['key']
        source.write_text(config['data'][entry['key']])
        dest = projected / entry['path']
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.symlink_to(source)
    script = job['spec']['template']['spec']['initContainers'][0]['args'][0]
    script = script.replace('/projected', str(projected)).replace('/build-context', str(workspace))
    subprocess.run([sys.executable, '-c', script], check=True)
    assert (workspace / 'Dockerfile').read_text() == config['data']['f0']
    assert not (workspace / 'Dockerfile').is_symlink()


def test_broker_and_guest_builds_install_hash_locked_dependencies(renderer):
    items = renderer.render('10.43.250.50:5000', 'test-123456')
    for component in ('broker', 'guest'):
        job = next(x for x in items if x['kind'] == 'Job' and x['metadata']['name'].startswith(f'moyai-{component}-'))
        projected = next(v['configMap'] for v in job['spec']['template']['spec']['volumes'] if 'configMap' in v)
        config = next(x for x in items if x['kind'] == 'ConfigMap' and x['metadata']['name'] == projected['name'])
        files = {item['path']: config['data'][item['key']] for item in projected['items']}
        assert '--require-hashes' in files['Dockerfile']
        assert '--hash=sha256:' in files['requirements.lock']
