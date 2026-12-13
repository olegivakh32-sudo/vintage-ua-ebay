"""One-time final control validation with frozen P118.15 scoring and immutable paid history."""
import argparse
from decimal import Decimal
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from cryptography.hazmat.primitives.serialization import load_pem_public_key

from owner_photo_trial import verified_inputs
from p109_economy import OUTPUT_LIMIT, provider
from p115_hybrid import prepare_hold
from product_semantics import score
from scripts.p1182_preflight import digest
from scripts.p1184_once import envelope
from scripts.p1185_receipt_archive import ChecksArchive
from scripts.p1189_cohort import ARCHIVES, LICENSES, files, photos_in, seal_originals
from scripts.p11810_once import CONFIG, COUNT_RUN, COUNT_SHA
from scripts.p11810_review import review
from scripts.p11812_once import run, upper, verify_public

SCOPE = ('MV-908', 'MV-910')
CAP = Decimal('0.03263125')
REFERENCE_SHA = '577681161b96afb009345f94d8a32ecfd528d9b50cd5954005e6ee8e8028f5d5'
SEMANTICS_REVISION = '95684a4645dd13848cb7a5edb9bb3d4fa89eda63'
FROZEN_FILES = {
    'product_semantics.py': 'd03929a4d3c1252535b8ef2578d70bb4084fb16873f15e923ad8fa3a9be975a7',
    'test_product_semantics.py': 'c6c7793386995a29c97ef20beb6f6b2bf40a06073b2d605e8ba5748fc8e2a42f',
}


def preflight():
    if any(digest(Path(name)) != checksum for name, checksum in FROZEN_FILES.items()):
        raise ValueError('P118.15 frozen semantic rule SHA-256 mismatch')
    path = CONFIG / 'p11810-count.json'
    references_path = CONFIG / 'p11814-references.json'
    if digest(path) != COUNT_SHA or digest(references_path) != REFERENCE_SHA:
        raise ValueError('Immutable count or labels changed')
    data = json.loads(path.read_bytes())
    refs = [row for row in json.loads(references_path.read_bytes()) if row['lot'] in SCOPE]
    counts = {row['lot']: row for row in data['lots']}
    if str(data['run']) != COUNT_RUN or tuple(row['lot'] for row in refs) != SCOPE:
        raise ValueError('Unexpected lot scope or count provenance')
    ready, rebuilt = {}, []
    for reference in refs:
        lot = reference['lot']
        counted = counts[lot]
        if (reference['licence_url'] != LICENSES.get(reference['licence']) or not reference['credit']
                or not counted['paid_requests'] == 0 or counted['budget_reserved'] is not False):
            raise ValueError('Source rights or count usage mismatch')
        archive, _ = files(reference['archive'], ARCHIVES[reference['archive']])
        rows = sorted((name, checksum) for name, checksum in photos_in(archive).items()
                      if name.split('/')[0] == reference['source_lot'])
        if [checksum for _, checksum in rows] != [photo['archive_sha256'] for photo in reference['photos']]:
            raise ValueError('Original photos changed')
        with TemporaryDirectory() as work:
            directory = Path(work)
            seal_originals(archive, rows, directory, lot)
            seal = verified_inputs(directory / 'originals.zip')[0]
            plan = {'hold_archive_sha256': seal['archive_sha256'],
                    'worker': list(range(1, len(rows) + 1)), 'roles': {}}
            prepared = prepare_hold(directory, plan, directory,
                                    role_overrides={str(slot): 'product' for slot in plan['worker']})
        if (prepared.receipt['payload_sha256'] != counted['payload_sha256']
                or prepared.receipt['candidate_sha256'] != counted['candidate_sha256']
                or prepared.receipt['vision_quality']['status'] != 'PHOTO_QUALITY_PASSED'
                or len(prepared.lineage['frames']) != counted['photos']
                or prepared.payload['max_output_tokens'] != OUTPUT_LIMIT):
            raise ValueError('Package, quality or output ceiling changed')
        ready[lot] = (prepared.payload, counted, counted['photos'])
        rebuilt.append((reference, prepared))
    if tuple(ready) != SCOPE or sum(upper(row) for _, row, _ in ready.values()) != CAP:
        raise ValueError('Final pilot budget or scope changed')
    return ready, rebuilt


def assess(lot, state, count, rebuilt):
    evidence = review({lot: state}, {lot: count}, rebuilt=rebuilt)['lots'][lot]
    semantic = {}
    for phase in ('vision', 'multisource'):
        relation, reference = score(evidence[f'{phase}_type'], evidence['reference'])
        semantic[phase] = {'relationship': relation, 'reference': reference, 'correct': reference is not None}
    return evidence | {'lot': lot, 'semantic': semantic, 'semantic_correct': semantic['multisource']['correct'],
                       'semantic_revision': SEMANTICS_REVISION}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute', action='store_true')
    args = parser.parse_args()
    ready, rebuilt = preflight()
    verify_public()
    if not args.execute:
        return
    required = {'GITHUB_REPOSITORY_ID': '1360288723', 'GITHUB_ACTOR_ID': '326086844',
                'GITHUB_REF': 'refs/heads/p115-permanent-automation', 'GITHUB_RUN_ATTEMPT': '1',
                'GITHUB_EVENT_NAME': 'workflow_dispatch'}
    run_id = os.environ.get('GITHUB_RUN_ID', '')
    if (any(os.environ.get(key) != value for key, value in required.items())
            or not run_id.isdigit() or run_id != os.environ.get('P11816_RESERVATION_RUN')):
        raise ValueError('Missing final pilot reservation')
    secret = os.environ['P094_PILOT_OPENAI_API_KEY']
    if not secret.strip():
        raise ValueError('Missing provider credential')
    public = load_pem_public_key((CONFIG / 'p1184-receipt-public.pem').read_bytes())
    archive = ChecksArchive(os.environ['GH_TOKEN'], os.environ['GITHUB_SHA'], run_id)

    def save(lot, phase, state):
        archive.save(lot, phase, envelope(public, state))

    def evaluate(lot, state, count):
        return assess(lot, state, count, rebuilt)

    if not run(ready, provider(secret), save, evaluate, scope=SCOPE, cap=CAP,
               gate_key='semantic_correct', notice='P118.16 lot gate'):
        raise SystemExit('Controlled stop: next request was not sent')


if __name__ == '__main__':
    main()
