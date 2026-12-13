"""Prepare and optionally count a fixed blind cohort through P109. No generation."""

import argparse
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo

from owner_photo_trial import verified_inputs
from p109_economy import OUTPUT_LIMIT
from p114_economy_prep import prepare
from p115_hybrid import CountOnly, Prepared, build_payload, exact_count, payload_digest
from s1_acceptance import durable_report

COHORT = ('MV-201', 'MV-202', 'MV-203', 'MV-205', 'MV-207', 'MV-208', 'MV-209',
          'MV-210', 'MV-211', 'MV-212')
BLIND_SHA = '2ef832650531ccf18fe956258d221082ef5772a50471082c3d47f688b514a53f'
PAYLOAD_DIGESTS = {
    "MV-201": "366695b5cdd10382f94bdfad1683c3c6f862b8d9715a85c0eb36a639f16948fa",
    "MV-202": "20fd6e4041e2de2fa68f965fac9bf0f369af1aaf27715013660af491ebb1da7f",
    "MV-203": "581f2375f6cc3260e09f13f1d56ae3e06045893099e90b7a03dc3e2469adcced",
    "MV-205": "2f2d3c3b296ef5f34b36cfebfb44a6faa8621e0c9cf28881ae2dc4b123d82c7c",
    "MV-207": "ccb12d905f9e6e04c5f28cce7642a9b9b495ceb0def728a411f485b2c50cdaff",
    "MV-208": "66b5d86994f71e5b64f8dc9658ebb3b064a2f78ded75d1c3c69ac1a2997c39e6",
    "MV-209": "403e9b203ca21178a06900205e948a2f1b9b7d07ea660c6636a0ce9341c59c03",
    "MV-210": "3e86e73d7ea229d2898cce72d03aa17d94fbff25dfd338c2566d9f0ee214ace6",
    "MV-211": "2ab338abae32a06c2a8760fecd2c9b3645b3b2aea044fced62eac90379426703",
    "MV-212": "092f7373bb32d7e9096442c902d32975a4fa566d90f57ddcdfd2a1de10b6c9cd"
}
INPUT_CAP = 18_000
LOT_CAP_MICROS = 30_000
BATCH_CAP_MICROS = 300_000


def digest(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def source_album(package, manifest, label, directory):
    names = sorted(name for name in manifest if name.startswith(label + '/'))
    if not 2 <= len(names) <= 3:
        raise ValueError(f'{label}: unexpected photo count')
    target = directory / 'originals.zip'
    photos, originals = [], []
    with ZipFile(target, 'x') as archive:
        for slot, name in enumerate(names, 1):
            raw = package.read(name)
            checksum = sha256(raw).hexdigest()
            if name != f'{label}/{slot:02d}.jpg' or checksum != manifest[name]:
                raise ValueError(f'{label}: blind photo mismatch')
            photo = f'photos/{slot:02d}.jpg'
            photos.append(photo)
            originals.append({'photo': slot, 'sha256': checksum})
            archive.writestr(ZipInfo(photo), raw)
        archive.writestr(ZipInfo('lot.json'), json.dumps({
            'lot': 'LOT-' + label.split('-')[1], 'photos': photos, 'originals': originals,
        }))
    return verified_inputs(target)[0]


def prepare_cohort(blind, output):
    if digest(blind) != BLIND_SHA:
        raise ValueError('Blind ZIP SHA-256 mismatch')
    output.mkdir(mode=0o700)
    rows = []
    with TemporaryDirectory() as tmp, ZipFile(blind) as package:
        manifest = {row['file']: row['sha256'] for row in json.loads(package.read('photos.json'))}
        for label in COHORT:
            work = Path(tmp) / label
            work.mkdir()
            seal = source_album(package, manifest, label, work)
            pack = output / label
            indices = list(range(1, len(seal['photo_sha256']) + 1))
            photo_plan = {'hold_archive_sha256': seal['archive_sha256'], 'technical': [], 'roles': {}}
            receipt = prepare(work, pack, {'seal': seal}, photo_plan=photo_plan, selected_indices=indices)
            prepared = build_payload(pack, seal, receipt, {}, work)
            payload = json.dumps(prepared.payload, sort_keys=True, separators=(',', ':')).encode()
            if sha256(payload).hexdigest() != PAYLOAD_DIGESTS[label]:
                raise ValueError('Payload serialization mismatch')
            (pack / 'payload.json').write_bytes(payload)
            rows.append(prepared.receipt | {'benchmark_id': label, 'input_tokens_at_target': INPUT_CAP,
                                           'conditional_ceiling_usd': '0.030000'})
    report = {'blind_sha256': BLIND_SHA, 'paid_requests': 0, 'budget_reserved': False, 'lots': rows}
    durable_report(output / 'preparation.json', report)
    return report


def collect_counts(output, counter):
    preparation = json.loads((output / 'preparation.json').read_bytes())
    rows = preparation['lots']
    if (preparation['blind_sha256'] != BLIND_SHA or tuple(row['benchmark_id'] for row in rows) != COHORT):
        raise ValueError('Unexpected cohort')
    for row in rows:
        label = row['benchmark_id']
        if (row['payload_sha256'] != PAYLOAD_DIGESTS[label]
                or digest(output / label / 'payload.json') != PAYLOAD_DIGESTS[label]):
            raise ValueError(f'{label}: prepared payload differs from the sealed cohort')
    receipts = output / 'counts'
    receipts.mkdir(mode=0o700, exist_ok=True)
    counted = {}
    for row in rows:
        label = row['benchmark_id']
        payload = json.loads((output / label / 'payload.json').read_bytes())
        if payload_digest(payload) != row['payload_sha256']:
            raise ValueError(f'{label}: changed payload')
        path = receipts / f'{label}.json'
        if path.exists():
            result = json.loads(path.read_bytes())
            if result['payload_sha256'] != row['payload_sha256']:
                raise ValueError(f'{label}: changed count receipt')
        else:
            from time import perf_counter
            started = perf_counter()
            tokens = exact_count(Prepared(payload, {}, row), counter.post_count)
            result = {'benchmark_id': label, 'input_tokens': tokens,
                      'payload_sha256': row['payload_sha256'],
                      'candidate_sha256': row['candidate_sha256'],
                      'elapsed_ms': round((perf_counter() - started) * 1000),
                      'paid_requests': 0, 'budget_reserved': False}
            durable_report(path, result)
        tokens = result.get('input_tokens')
        if type(tokens) is not int or tokens <= 0:
            raise ValueError(f'{label}: missing exact count')
        counted[label] = result
    return counted


def count_cohort(output, rates, key, *, receipt_only=False):
    from datetime import datetime, timezone
    from p109_economy import require_rate_check

    if not receipt_only:
        require_rate_check(json.loads(rates.read_bytes()), datetime.now(timezone.utc))
    receipts = collect_counts(output, CountOnly(key))
    report = budget({label: row['input_tokens'] for label, row in receipts.items()})
    if receipt_only:
        report = {'price_status': 'REVIEW_REQUIRED',
                  'conditional_maximum_micros': report['maximum_micros'],
                  'status': 'COUNTED_RATE_UNVERIFIED',
                  'paid_requests': 0, 'budget_reserved': False}
    report['receipts'] = list(receipts.values())
    durable_report(output / 'budget.json', report)
    return report


def budget(counted):
    if set(counted) != set(COHORT) or any(type(tokens) is not int or tokens <= 0 for tokens in counted.values()):
        raise ValueError('Exact counts required for all ten lots')
    amounts = {label: tokens + OUTPUT_LIMIT * 5 for label, tokens in counted.items()}
    total = sum(amounts.values())
    eligible = all(tokens <= INPUT_CAP and amounts[label] <= LOT_CAP_MICROS for label, tokens in counted.items())
    return {'maximum_micros': total, 'per_lot_cap_micros': LOT_CAP_MICROS, 'batch_cap_micros': BATCH_CAP_MICROS,
            'lots': {label: {'input_tokens': counted[label], 'maximum_micros': amounts[label]} for label in COHORT},
            'status': 'OWNER_APPROVAL_REQUIRED' if eligible and total <= BATCH_CAP_MICROS else 'OVER_CAP',
            'paid_requests': 0, 'budget_reserved': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    operation = parser.add_mutually_exclusive_group(required=True)
    operation.add_argument('--prepare', type=Path, metavar='BLIND_ZIP')
    operation.add_argument('--count', type=Path, metavar='REVIEWED_RATES_JSON')
    operation.add_argument('--receipts-only', action='store_true')
    args = parser.parse_args()
    if args.prepare:
        prepare_cohort(args.prepare, args.output)
    else:
        key = os.environ.get('P094_PILOT_OPENAI_API_KEY')
        if not key:
            parser.error('P094_PILOT_OPENAI_API_KEY unavailable in this authorized runtime')
        report = count_cohort(args.output, args.count, key, receipt_only=args.receipts_only)
        print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
