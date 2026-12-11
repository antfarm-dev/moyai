import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_cnpg_and_separate_storage_credentials_reach_initialize_and_roles():
    result = subprocess.run([
        'helm', 'template', 'test', str(ROOT / 'charts/moyai'),
        '-f', str(ROOT / 'charts/moyai/ci/bundled.yaml'),
        '--set', 'databaseSecret=pg-app', '--set', 'databaseSecretKey=fqdn-uri',
        '--set', 'databaseCASecret=pg-ca', '--set', 'objectStorageSecret=moyai-s3',
    ], capture_output=True, text=True, check=True)
    objects = list(yaml.safe_load_all(result.stdout))
    deployment = next(o for o in objects if o and o['kind'] == 'Deployment' and o['metadata']['name'] == 'test-moyai')
    pod = deployment['spec']['template']['spec']
    for container in pod['initContainers'][1:] + pod['containers']:
        if container['name'] == 'proxy':
            continue
        env = {v['name']: v for v in container['env']}
        assert env['MOYAI_DATABASE_URL']['valueFrom']['secretKeyRef'] == {'name': 'pg-app', 'key': 'fqdn-uri'}
        assert env['PGSSLMODE']['value'] == 'verify-full'
        assert env['PGSSLROOTCERT']['value'] == '/run/moyai-postgres-ca/ca.crt'
        assert env['OBJECT_STORAGE_ACCESS_KEY_ID']['valueFrom']['secretKeyRef']['name'] == 'moyai-s3'
        assert env['OBJECT_STORAGE_SECRET_ACCESS_KEY']['valueFrom']['secretKeyRef']['key'] == 'secretKey'
        assert any(m['name'] == 'database-ca' and m['readOnly'] for m in container['volumeMounts'])
    ca = next(v for v in pod['volumes'] if v['name'] == 'database-ca')
    assert ca['secret']['secretName'] == 'pg-ca'
    assert ca['secret']['items'] == [{'key': 'ca.crt', 'path': 'ca.crt'}]
