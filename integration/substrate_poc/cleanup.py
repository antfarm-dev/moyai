"""Separately invoked cleanup for a live test; uncertain results require reconciliation."""
import argparse
import asyncio
import json
from pathlib import Path
from urllib.parse import urlsplit

import httpx


async def cleanup(url, session_tokens, operator_token, *, verify, transport=None):
    origin = urlsplit(url)
    if (origin.scheme != 'https' or not origin.hostname or origin.username or origin.password
            or origin.path not in ('', '/') or origin.query or origin.fragment or verify is False):
        raise ValueError('Cleanup requires a verified HTTPS origin')
    if len(session_tokens) != 2 or not all(session_tokens) or not operator_token or len({*session_tokens, operator_token}) != 3:
        raise ValueError('Three distinct credentials are required')
    async with httpx.AsyncClient(verify=verify, transport=transport, timeout=30, follow_redirects=False) as client:
        for path, token in [('/cleanup', token) for token in session_tokens] + [('/admin/cleanup', operator_token)]:
            try:
                response = await client.post(url.rstrip('/') + path, headers={'Authorization': 'Bearer ' + token}, json={})
                if response.status_code != 200 or response.json() != {'deleted': True}:
                    raise ValueError('unexpected cleanup result')
            except (httpx.HTTPError, ValueError):
                raise RuntimeError('Cleanup requires reconciliation; do not retry blindly') from None
    return {'actors_deleted': 2, 'shared_deleted': True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('broker', 'ca-file', 'token-a-file', 'token-b-file', 'operator-token-file'):
        parser.add_argument('--' + name, required=True)
    args = parser.parse_args()
    tokens = [Path(args.token_a_file).read_text().strip(), Path(args.token_b_file).read_text().strip()]
    operator = Path(args.operator_token_file).read_text().strip()
    print(json.dumps(asyncio.run(cleanup(args.broker, tokens, operator, verify=args.ca_file)), sort_keys=True))


if __name__ == '__main__':
    main()
