"""Replay signed intake locally to benchmark the operator/worker validation boundary."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from lotnexo_managed_transport import checksum
from lotnexo_signed_analysis import authorize
from owner_photo_trial import verified_inputs
from test_p098_acceptance import REVISION, TEST_KEY, grant_for


def sample(path, envelope, public):
    started = perf_counter()
    digest = checksum(path)
    lot, _, _, _ = authorize(envelope, public, digest, REVISION)
    with TemporaryDirectory(prefix='lotnexo-capacity-') as work:
        seal, _ = verified_inputs(path, Path(work))
    if seal['lot'] != lot or seal['archive_sha256'] != digest:
        raise ValueError('CAPACITY_ARCHIVE_MISMATCH')
    return perf_counter() - started


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('--jobs', type=int, default=100)
    parser.add_argument('--workers', type=int, default=4)
    args = parser.parse_args()
    if not 1 <= args.jobs <= 1000 or not 1 <= args.workers <= 16:
        parser.error('invalid workload limits')
    envelope = grant_for(checksum(args.archive), lot=verified_inputs(args.archive)[0]['lot'])
    public = TEST_KEY.public_key().public_bytes_raw()
    started = perf_counter()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        elapsed = sorted(pool.map(lambda _: sample(args.archive, envelope, public), range(args.jobs)))
    total = perf_counter() - started
    print(json.dumps({'scope': 'LOCAL_SIGNED_ARCHIVE_VALIDATION_ONLY', 'completed': len(elapsed),
                      'workers': args.workers, 'seconds': round(total, 3),
                      'median_seconds': round(median(elapsed), 3),
                      'p95_seconds': round(elapsed[(95 * len(elapsed) + 99) // 100 - 1], 3),
                      'required_average_jobs_per_hour': round(100 / 24, 3),
                      'isolated_jobs_per_hour': round(len(elapsed) / total * 3600, 1),
                      'provider_capacity_verified': False, 'paid_requests': 0}, indent=2))


if __name__ == '__main__':
    main()
