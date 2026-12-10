"""Exercise the operator script against a deterministic fake mc, never MinIO."""
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'integration/substrate_install/provision_minio.sh'
FAKE_MC = r'''
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if args[0:1] == ['--json']: args = args[1:]
condition = False
if args[0:1] == ['--custom-header']:
    assert args[1] == 'If-None-Match: *'
    condition = True
    args = args[2:]
statefile = Path(os.environ['FAKE_STATE'])
state = json.loads(statefile.read_text()) if statefile.exists() else {'calls': [], 'objects': {}}
state['calls'].append(args)
statefile.write_text(json.dumps(state))
def done(value=None, code=0):
    statefile.write_text(json.dumps(state))
    if value is not None: print(json.dumps(value))
    sys.exit(code)
def error(code): done({'status':'error','error':{'cause':{'error':{'Code':code}}}}, 1)
if args[:2] == ['alias', 'list']:
    done({'URL':os.getenv('FAKE_ENDPOINT', 'https://s3.antfarm.dev'), 'accessKey':'admin', 'secretKey':'SYNTHETIC_ADMIN_NEVER_LOG'})
if args == ['ls', 'admin']:
    if os.getenv('FAKE_LIST_FAIL'): error('AccessDenied')
    done({'key':'moyai/'}) if os.getenv('FAKE_BUCKET_EXISTS') else done()
if args == ['admin', 'user', 'list', 'admin']:
    done({'accessKey':'moyai-app'}) if os.getenv('FAKE_USER_EXISTS') else done()
if args == ['admin', 'policy', 'list', 'admin']:
    done({'policy':'moyai-app-storage'}) if os.getenv('FAKE_POLICY_EXISTS') else done()
if args[:3] == ['admin', 'policy', 'create']:
    state['policy'] = json.loads(Path(args[5]).read_text()); done({'status':'success'})
if args[:3] == ['admin', 'user', 'add']:
    assert args == ['admin','user','add','admin'], 'secret must not enter argv'
    user, password = sys.stdin.read().splitlines()
    state['access'] = user
    state['secret'] = password
    done({'status':'success'})
if args[:2] in (['admin','policy'], ['mb','admin/moyai'], ['anonymous','set'], ['version','enable']):
    done({'status':'success'})
if args[0] == 'pipe':
    if '--enc-s3' in args:
        assert args[args.index('--enc-s3') + 1] == 'moyaiverify/moyai'
        if os.getenv('FAKE_NO_KMS'): error('KMSNotConfigured')
    target = args[-1]
    data = sys.stdin.read()
    uri = os.environ['MC_HOST_moyaiverify']
    assert state['access'] in uri and state['secret'] in uri
    if '/outside-moyai-' in target:
        if os.getenv('FAKE_ALLOW_OUTSIDE'): done({'status':'success'})
        error('AccessDenied')
    if condition and target in state['objects']:
        if os.getenv('FAKE_IGNORE_CONDITION'):
            state['objects'][target] = data; done({'status':'success'})
        if os.getenv('FAKE_CONDITIONAL_NETWORK_FAIL'): error('RequestTimeout')
        error('PreconditionFailed')
    state['objects'][target] = data; done({'status':'success'})
if args[0] == 'cat':
    print(state['objects'][args[1]], end=''); done()
if args[0] == 'rm':
    if os.getenv('FAKE_ALLOW_DELETE'):
        state['objects'].pop(args[1], None); done({'status':'success'})
    error('AccessDenied')
raise AssertionError(args)
'''


@pytest.fixture
def invoke(tmp_path):
    binpath = tmp_path / 'bin'
    binpath.mkdir()
    mc = binpath / 'mc'
    mc.write_text(f'#!{sys.executable}\n' + FAKE_MC)
    mc.chmod(0o700)
    output = tmp_path / 'private'
    state = tmp_path / 'state.json'
    def run(**options):
        env = {k: v for k, v in os.environ.items() if k not in {
            'ADMIN_ALIAS', 'MINIO_ENDPOINT', 'BUCKET', 'ACCESS_KEY', 'POLICY_NAME'}}
        env.update(PATH=str(binpath) + os.pathsep + env['PATH'], FAKE_STATE=str(state), **options)
        result = subprocess.run(['bash', str(SCRIPT), str(output)], env=env, capture_output=True, text=True, timeout=20, check=False)
        data = json.loads(state.read_text()) if state.exists() else {}
        return result, output, data
    return run


def test_creates_least_privilege_policy_and_private_credentials_without_secret_output(invoke):
    result, output, data = invoke()
    assert result.returncode == 0, result.stderr
    assert 'PASS:' in result.stdout
    credentials = json.loads((output / 'credentials.json').read_text())
    assert credentials['endpoint'] == 'https://s3.antfarm.dev'
    assert credentials['accessKey'] == 'moyai-app'
    assert len(credentials['secretKey']) == 32
    assert data['secret'] == credentials['secretKey']
    assert stat.S_IMODE(output.stat().st_mode) == 0o700
    assert stat.S_IMODE((output / 'credentials.json').stat().st_mode) == 0o600
    assert credentials['secretKey'] not in result.stdout + result.stderr
    assert 'SYNTHETIC_ADMIN_NEVER_LOG' not in ''.join(p.read_text() for p in output.iterdir())
    statement = data['policy']['Statement']
    allow = next(s for s in statement if s['Sid'] == 'ApplicationObjects')
    assert allow['Action'] == ['s3:GetObject', 's3:PutObject']
    assert set(allow['Resource']) == {f'arn:aws:s3:::moyai/moyai/{p}/*' for p in ('native','product','substrate')}
    assert 'pg-backups' not in json.dumps(data['policy'])
    assert all(data['secret'] not in json.dumps(args) for args in data['calls'])
    assert ['version', 'enable', 'admin/moyai'] in data['calls']
    assert not any(args[:1] == ['ilm'] for args in data['calls'])


@pytest.mark.parametrize('option', ['FAKE_BUCKET_EXISTS', 'FAKE_USER_EXISTS', 'FAKE_POLICY_EXISTS', 'FAKE_LIST_FAIL'])
def test_refuses_existing_resources_or_ambiguous_access_without_mutation(invoke, option):
    result, output, data = invoke(**{option: '1'})
    assert result.returncode != 0
    assert not (output / 'credentials.json').exists()
    assert not any(args[:1] == ['mb'] or args[:3] in (['admin','user','add'], ['admin','policy','create']) for args in data['calls'])


def test_refuses_endpoint_mismatch_before_any_admin_mutation(invoke):
    result, _, data = invoke(FAKE_ENDPOINT='https://another.example')
    assert result.returncode != 0
    assert data['calls'] == [['alias','list','admin']]


@pytest.mark.parametrize('option', ['FAKE_NO_KMS', 'FAKE_IGNORE_CONDITION', 'FAKE_CONDITIONAL_NETWORK_FAIL', 'FAKE_ALLOW_OUTSIDE', 'FAKE_ALLOW_DELETE'])
def test_storage_guarantees_fail_closed_and_preserve_generated_credentials(invoke, option):
    result, output, _ = invoke(**{option: '1'})
    assert result.returncode != 0
    assert 'PASS:' not in result.stdout
    assert (output / 'credentials.json').exists()
    if option == 'FAKE_NO_KMS':
        assert 'SSE-S3 check FAILED' in result.stderr
        assert 'KMSNotConfigured' in (output / 'sse-check.json').read_text()


def test_rerun_cannot_overwrite_generated_credentials(invoke):
    first, output, _ = invoke()
    assert first.returncode == 0
    original = (output / 'credentials.json').read_bytes()
    second, _, _ = invoke()
    assert second.returncode != 0
    assert (output / 'credentials.json').read_bytes() == original
