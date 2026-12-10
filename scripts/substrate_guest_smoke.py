"""Exercise the built coding guest with synthetic signing material only.

This is a local container check, not evidence of Substrate isolation or durability.
"""
import argparse
import json
import subprocess
import tempfile
import time
from pathlib import Path
from uuid import uuid4

GENERATE = '''
import base64, json
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
key = Ed25519PrivateKey.generate()
print(json.dumps({
 'public': base64.b64encode(key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode(),
 'private': base64.b64encode(key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())).decode(),
}))
'''
VERIFY = '''
import base64, hashlib, json, os, time, urllib.request, urllib.error
from uuid import uuid4
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
assert os.getuid() == 10001
assert next(line for line in Path('/proc/1/status').read_text().splitlines() if line.startswith('Uid:')).split()[1:] == ['10001'] * 4
key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(os.environ['SYNTHETIC_PRIVATE_KEY']))
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
def request(path, payload, actor='synthetic-actor'):
 body = json.dumps(payload, separators=(',', ':')).encode()
 stamp, nonce = str(int(time.time())), uuid4().hex
 canonical = '\\n'.join((actor, stamp, nonce, 'POST', path, hashlib.sha256(body).hexdigest())).encode()
 headers = {'X-Actor': actor, 'X-Time': stamp, 'X-Nonce': nonce, 'X-Signature': base64.b64encode(key.sign(canonical)).decode()}
 req = urllib.request.Request('http://127.0.0.1:80' + path, data=body, headers=headers)
 with opener.open(req, timeout=10) as response: return json.load(response)
try:
 request('/file/read', {'path': 'marker'}, actor='wrong-actor')
except urllib.error.HTTPError as error:
 assert error.code == 401
else:
 raise AssertionError('Wrong actor accepted')
data = bytes(range(256)) * 512
assert request('/file/write', {'path':'marker', 'data':base64.b64encode(data).decode()})['written']
assert base64.b64decode(request('/file/read', {'path':'marker'})['data']) == data
command = uuid4().hex
request('/command/start', {'id':command, 'argv':['bash','-lc','git --version && rg --version && printf SUBSTRATE_GUEST_OK'], 'env':{}, 'timeout':30})
for _ in range(150):
 result = request('/command/read', {'id':command})
 if result['state'] == 'done': break
 time.sleep(.2)
assert result['state'] == 'done' and result['exit_code'] == 0
assert b'SUBSTRATE_GUEST_OK' in base64.b64decode(result['out'])
print(json.dumps({'uid':10001, 'wrong_actor_status':401, 'binary_round_trip':len(data), 'command':'passed'}))
'''


def run(image, output):
    def docker(*args):
        return subprocess.run(['docker', *args], check=True, capture_output=True, text=True, timeout=180).stdout
    key = json.loads(docker('run', '--rm', '--entrypoint', 'python', image, '-c', GENERATE))
    container = 'moyai-substrate-guest-smoke-' + uuid4().hex[:12]
    identity = tempfile.TemporaryDirectory(prefix='moyai-synthetic-identity-')
    root = Path(identity.name)
    root.chmod(0o755)
    (root / 'uid').write_text('synthetic-actor')
    (root / 'uid').chmod(0o444)
    try:
        docker('run', '--detach', '--name', container, '--env', 'MOYAI_GUEST_PUBLIC_KEY=' + key['public'],
               '--mount', f'type=bind,src={root},dst=/run/moyai,readonly', image)
        for _ in range(60):
            health = subprocess.run(['docker', 'exec', container, 'python', '-c',
                "import urllib.request; urllib.request.urlopen('http://127.0.0.1:80/health',timeout=1)"],
                capture_output=True, timeout=5, check=False)
            if health.returncode == 0:
                break
            time.sleep(.5)
        else:
            logs = subprocess.run(['docker', 'logs', container], capture_output=True, text=True, timeout=10, check=False)
            raise RuntimeError('Coding guest did not become ready: ' + logs.stderr[-2000:])
        evidence = json.loads(docker('exec', '--env', 'SYNTHETIC_PRIVATE_KEY=' + key['private'],
                                     container, 'python', '-c', VERIFY))
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps({'image': image, **evidence}, indent=2) + '\n')
    finally:
        subprocess.run(['docker', 'rm', '--force', container], capture_output=True, timeout=30, check=False)
        identity.cleanup()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('image')
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    run(args.image, args.output)
