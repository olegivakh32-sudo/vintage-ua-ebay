"""Measure the full zero-budget flow with real files and local provider boundaries."""
import argparse
from base64 import b64encode
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch
from zipfile import ZipFile

import lotnexo_managed_transport as transport
import lotnexo_signed_analysis as signed
from test_lotnexo_managed_transport import PROJECT, StorageFixture
from owner_photo_trial import verified_inputs


def replay(archive, grant, signature, public_key, revision, *, transport_only=False):
    project = PROJECT
    ref = 'refs/tags/' + transport.SIGNED_TAG
    envelope = None if transport_only else {
        'payload': b64encode(grant).decode(), 'signature': b64encode(signature).decode(), 'validation_only': True,
    }
    registry, times = {}, {}
    with TemporaryDirectory() as directory:
        root = Path(directory)
        remote = root / 'remote'
        remote.mkdir()
        fixture = StorageFixture(remote)

        def control(method, url, *, headers=None, body=None, allowed=(200,)):
            if '/functions/' in url:
                if headers['Authorization'] != 'Bearer local-oidc-fixture' or headers['X-LOTNEXO-Job'] != registry['id']:
                    raise AssertionError('CLAIM_MISMATCH')
                registry['run_id'] = '1'
                return registry['payload']
            if method == 'POST':
                registry.update(body, run_id=None)
            elif method == 'GET':
                return [registry] if registry else []
            elif method == 'PATCH':
                registry.update(body)

        with (patch.object(transport.storage.requests, 'request', fixture.request),
              patch.object(transport.storage.requests, 'get', lambda url, **kwargs: fixture.request('GET', url, **kwargs)),
              patch.object(transport, 'read_json', side_effect=control),
              patch.object(transport, 'oidc_token', return_value='local-oidc-fixture'),
              patch.object(signed, 'preflight', side_effect=AssertionError('NO_PROVIDER_CALL')),
              patch.object(signed, 'reserve_grant', side_effect=AssertionError('NO_RESERVATION')),
              patch.dict(os.environ, {'LOTNEXO_SUPABASE_KEY': 'test-signer-only'}),
              redirect_stdout(StringIO())):
            tick = perf_counter()
            sealed, _ = verified_inputs(archive)
            if not transport_only:
                signed.authorize(envelope, public_key, transport.checksum(archive), revision)
            operator = transport.Operator(project)
            transport.stage(operator, root / 'operator', archive, revision, grant=envelope)
            times['stage'] = perf_counter() - tick
            with patch.dict(os.environ, {'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_REF': ref,
                                         'GITHUB_SHA': revision, 'GITHUB_WORKFLOW_SHA': revision,
                                         'GITHUB_WORKFLOW_REF': f'{transport.REPO}/.github/workflows/{transport.SIGNED_WORKFLOW}@{ref}',
                                         'GITHUB_RUN_ID': '1', 'GITHUB_RUN_ATTEMPT': '1', 'GITHUB_REPOSITORY': transport.REPO,
                                         'LOTNEXO_JOB': registry['id'], 'LOTNEXO_VALIDATION_ONLY': 'true',
                                         'LOTNEXO_GRANT_PUBLIC_KEY': public_key.hex() if public_key else ''}):
                del os.environ['LOTNEXO_SUPABASE_KEY']
                tick = perf_counter()
                if transport_only:
                    transport.worker(project, root / 'worker')
                    restored, _ = verified_inputs(root / 'worker/input.zip')
                    if restored != sealed:
                        raise AssertionError('CROSS_LOT_OR_PHOTO_MISMATCH')
                else:
                    signed.worker(project, root / 'worker')
                times['worker'] = perf_counter() - tick
            tick = perf_counter()
            transport.collect(operator, root / 'operator', analysis=not transport_only)
            if transport_only:
                transport.collect(operator, root / 'operator')
                receipt = json.loads((root / 'operator/verified.json').read_bytes())
                if receipt['sha256'] != sealed['archive_sha256'] or receipt['job'] != registry['id']:
                    raise AssertionError('RECEIPT_SCOPE_MISMATCH')
            else:
                with ZipFile(root / 'operator/result/analysis-evidence.zip') as result:
                    receipt = json.loads(result.read('intake.json'))
                if receipt['paid_requests'] or receipt['budget_reserved']:
                    raise AssertionError('INVALID_ZERO_BUDGET_RECEIPT')
            if registry['payload'] or list(remote.iterdir()):
                raise AssertionError('INCOMPLETE_CLEANUP')
            times['collect'] = perf_counter() - tick
    return times | {'total': sum(times.values())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ('archive', 'grant', 'signature', 'public_key'):
        parser.add_argument(field, type=Path)
    parser.add_argument('--samples', type=int, default=5)
    args = parser.parse_args()
    if not 1 <= args.samples <= 100:
        parser.error('samples must be 1–100')
    grant = args.grant.read_bytes()
    transport.configure_storage()
    runs = [replay(args.archive, grant, args.signature.read_bytes(),
                   bytes.fromhex(args.public_key.read_text().strip()), json.loads(grant)['revision'])
            for _ in range(args.samples)]
    print(json.dumps({'scope': 'LOCAL_E2E_WITH_PROVIDER_BOUNDARIES_SIMULATED', 'runs': len(runs),
                      'median_seconds': {key: round(median(row[key] for row in runs), 4) for key in runs[0]},
                      'max_total_seconds': round(max(row['total'] for row in runs), 4),
                      'required_jobs_per_hour': round(100 / 24, 3), 'new_paid_requests': 0}, indent=2))


if __name__ == '__main__':
    main()
