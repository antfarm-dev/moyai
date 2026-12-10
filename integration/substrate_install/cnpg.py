"""Dedicated Moyai CNPG resources, matching the existing Antfarm fleet pattern.

Pure rendering only. A single instance is not HA. The in-tree Barman integration
matches operator 1.30.1 and must migrate before any operator 1.31 upgrade.
"""

API_SERVICE = '10.43.0.1'
API_ENDPOINTS = ('192.168.2.220', '192.168.2.221', '192.168.2.222')


def resources():
    def metadata(name, *, retained=False):
        result = {'name': name, 'namespace': 'moyai'}
        if retained:
            result['annotations'] = {'argocd.argoproj.io/sync-options': 'Prune=false,Delete=false'}
        return result

    cluster = {'apiVersion': 'postgresql.cnpg.io/v1', 'kind': 'Cluster',
        'metadata': metadata('pg', retained=True), 'spec': {
            'instances': 1, 'imageName': 'ghcr.io/cloudnative-pg/postgresql:18.6-system-trixie',
            'enableSuperuserAccess': False,
            'storage': {'size': '20Gi', 'storageClass': 'longhorn'},
            'resources': {'requests': {'cpu': '250m', 'memory': '512Mi'},
                          'limits': {'cpu': '2', 'memory': '2Gi'}},
            'bootstrap': {'initdb': {'database': 'moyai', 'owner': 'moyai',
                'postInitApplicationSQL': ['REVOKE CREATE ON SCHEMA public FROM PUBLIC']}},
            # Omit bootstrap.initdb.secret: CNPG owns pg-app and its encoded URI.
            'managed': {'roles': [{'name': 'temporal', 'ensure': 'present', 'login': True,
                'superuser': False, 'createdb': False, 'createrole': False, 'replication': False,
                'passwordSecret': {'name': 'moyai-temporal'}}]},
            'postgresql': {'parameters': {'max_connections': '200', 'wal_compression': 'zstd'},
                           'pg_hba': ['hostnossl all all all reject']},
            'backup': {'barmanObjectStore': {
                'destinationPath': 's3://pg-backups/moyai',
                'endpointURL': 'http://minio.minio.svc.cluster.local:9000',
                's3Credentials': {'accessKeyId': {'name': 'moyai-pg-backups', 'key': 'accessKeyId'},
                                  'secretAccessKey': {'name': 'moyai-pg-backups', 'key': 'secretAccessKey'}}},
                'retentionPolicy': '3d'},
            'monitoring': {'enablePodMonitor': False},
        }}
    databases = [{'apiVersion': 'postgresql.cnpg.io/v1', 'kind': 'Database',
        'metadata': metadata(name.replace('_', '-'), retained=True),
        'spec': {'cluster': {'name': 'pg'}, 'name': name, 'owner': 'temporal',
                 'ensure': 'present', 'databaseReclaimPolicy': 'retain'}}
        for name in ('temporal', 'temporal_visibility')]
    backup = {'apiVersion': 'postgresql.cnpg.io/v1', 'kind': 'ScheduledBackup',
        'metadata': metadata('pg-daily-backup', retained=True), 'spec': {
            'schedule': '0 45 3 * * *', 'backupOwnerReference': 'self',
            'cluster': {'name': 'pg'}, 'method': 'barmanObjectStore', 'immediate': True}}
    network = {'apiVersion': 'networking.k8s.io/v1', 'kind': 'NetworkPolicy',
        'metadata': metadata('moyai-postgres-management', retained=True), 'spec': {
            'podSelector': {'matchLabels': {'cnpg.io/cluster': 'pg'}},
            'policyTypes': ['Ingress', 'Egress'],
            'ingress': [
                {'from': [{'podSelector': {}}],
                 'ports': [{'protocol': 'TCP', 'port': 5432}, {'protocol': 'TCP', 'port': 8000}]},
                {'from': [{'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'cnpg-system'}}}],
                 'ports': [{'protocol': 'TCP', 'port': 8000}]}],
            'egress': [
                {'to': [{'podSelector': {'matchLabels': {'cnpg.io/cluster': 'pg'}}}],
                 'ports': [{'protocol': 'TCP', 'port': 5432}, {'protocol': 'TCP', 'port': 8000}]},
                {'to': [{'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'kube-system'}},
                         'podSelector': {'matchLabels': {'k8s-app': 'kube-dns'}}}],
                 'ports': [{'protocol': p, 'port': 53} for p in ('UDP', 'TCP')]},
                {'to': [{'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'minio'}}}],
                 'ports': [{'protocol': 'TCP', 'port': 9000}]},
                {'to': [{'ipBlock': {'cidr': API_SERVICE + '/32'}}],
                 'ports': [{'protocol': 'TCP', 'port': 443}]},
                {'to': [{'ipBlock': {'cidr': ip + '/32'}} for ip in API_ENDPOINTS],
                 'ports': [{'protocol': 'TCP', 'port': 6443}]},
            ],
        }}
    return [cluster, *databases, backup, network]
