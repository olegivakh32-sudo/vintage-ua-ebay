"""Stable, grant-bound worker for isolated LOTNEXO analysis."""

import argparse
from base64 import b64decode, b64encode
from datetime import datetime, timezone
from decimal import Decimal
from fcntl import LOCK_EX, flock
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

import lotnexo_managed_transport as transport
from analysis_admission import reserve_grant, verify_grant
from owner_lot_pipeline import review
from owner_photo_adaptive import AdaptiveOwnerPhotoBudget
from owner_photo_trial import verified_inputs
from owner_photo_trial_live import evidence_archive, preflight, reserve
from s1_acceptance import StopRun, durable_report, run_lots


def authorize(envelope, public_key, digest, revision):
    if (not isinstance(envelope, dict) or set(envelope) - {'payload', 'signature', 'validation_only'}
            or not {'payload', 'signature'} <= set(envelope)):
        raise StopRun('PRIVATE_GRANT_REQUIRED')
    if not isinstance(envelope['payload'], str) or len(envelope['payload']) > 5500:
        raise StopRun('PRIVATE_GRANT_INVALID')
    if not isinstance(envelope['signature'], str) or len(envelope['signature']) != 88:
        raise StopRun('PRIVATE_GRANT_INVALID')
    payload = b64decode(envelope['payload'], validate=True)
    signature = b64decode(envelope['signature'], validate=True)
    grant = json.loads(payload)
    lot = grant['lot']
    _, cap = verify_grant(payload, signature, public_key, lot=lot, archive_sha256=digest,
                          revision=revision, now=datetime.now(timezone.utc),
                          validation_only=envelope.get('validation_only') is True)
    return lot, cap, payload, signature


def worker(project, directory):
    ref = 'refs/tags/' + transport.SIGNED_TAG
    workflow = f'{transport.REPO}/.github/workflows/{transport.SIGNED_WORKFLOW}@{ref}'
    if (os.environ.get('GITHUB_EVENT_NAME') != 'workflow_dispatch' or os.environ.get('GITHUB_REF') != ref
            or os.environ.get('GITHUB_WORKFLOW_REF') != workflow
            or os.environ.get('GITHUB_WORKFLOW_SHA') != os.environ.get('GITHUB_SHA')):
        raise StopRun('SIGNED_WORKER_CONTEXT_INVALID')
    public_key = bytes.fromhex(os.environ['LOTNEXO_GRANT_PUBLIC_KEY'])
    mode = os.environ.get('LOTNEXO_VALIDATION_ONLY')
    if mode not in {'true', 'false'}:
        raise StopRun('SIGNED_WORKER_MODE_REQUIRED')
    validation_only = mode == 'true'
    approval = None

    def validate(payload, revision):
        nonlocal approval
        envelope = payload.get('grant') or {}
        if envelope.get('validation_only') is not validation_only:
            raise StopRun('PRIVATE_MANIFEST_MODE_MISMATCH')
        approval = authorize(envelope, public_key, payload['sha256'], revision)

    job, run_id, revision, spec, plan, key, archive = transport.receive_archive(
        project, directory, analysis=True, authorize=validate)
    lot, cap, payload, signature = approval
    try:
        with TemporaryDirectory(prefix='lotnexo-originals-') as tmp:
            seal, photos = verified_inputs(archive, Path(tmp))
            if seal['lot'] != lot or seal['archive_sha256'] != spec.sha256 or len(set(seal['photo_sha256'])) != len(photos):
                raise StopRun('SIGNED_INPUT_MISMATCH')
            if validation_only:
                durable_report(directory / 'intake.json', {
                    'seal': seal, 'status': 'VALIDATED_WITHOUT_GENERATION', 'paid_requests': 0,
                    'budget_reserved': False,
                })
                return
            report, secret, taxonomy_token = preflight(os.environ, datetime.now(ZoneInfo('Europe/Kyiv')).date())
            durable_report(directory / 'preflight.json', report | {'revision': revision, 'archive_sha256': spec.sha256})
            local = reserve(directory, seal, revision, maximum=cap)
            output = local / 'evidence'

            def reserve_paid():
                reserve_grant(payload, signature, public_key, lot=lot, archive_sha256=spec.sha256,
                              revision=revision, maximum_plan_usd=Decimal(budget.state['adaptive_plan']['maximum_usd']))

            budget = AdaptiveOwnerPhotoBudget(output, revision, seal, reserve_paid=reserve_paid,
                                             approved_cap=cap, taxonomy_token=taxonomy_token)
            budget.hold_directory = local / 'hold'
            budget.hold_directory.mkdir(mode=0o700)
            import app

            app.OPENAI_API_KEY = secret
            run_lots(budget, {lot: photos}, output)
            card = output / f'{lot}-card.json'
            if card.is_file():
                durable_report(output / 'commercial-review.json',
                               review(json.loads(card.read_bytes()), json.loads(budget.path.read_bytes())))
    except Exception as error:
        durable_report(directory / 'stop.json', {'reason': str(error) if isinstance(error, StopRun) else type(error).__name__})
        raise
    finally:
        encrypted = directory / 'evidence.enc'
        transport.encrypt_analysis_result(encrypted, evidence_archive(directory), key, job, run_id, revision)
        transport.storage.deliver_result(plan, spec, encrypted, run_id, revision)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('submit', 'status', 'worker', 'collect'))
    parser.add_argument('directory', type=Path)
    parser.add_argument('--archive', type=Path)
    parser.add_argument('--grant', type=Path)
    parser.add_argument('--signature', type=Path)
    parser.add_argument('--revision')
    parser.add_argument('--allow-paid', action='store_true')
    options = parser.parse_args()
    transport.configure_storage()
    project = transport.validated_project(os.environ.get('LOTNEXO_PROJECT', ''))
    if options.mode == 'worker':
        worker(project, options.directory)
        return
    operator = transport.Operator(project)
    transport.private_directory(options.directory)
    with (options.directory / '.operator.lock').open('a') as lock:
        flock(lock, LOCK_EX)
        if options.mode == 'submit':
            if not all((options.archive, options.grant, options.signature, options.revision)):
                parser.error('submit requires archive, signed grant and revision')
            envelope = {name: b64encode(path.read_bytes()).decode('ascii')
                        for name, path in (('payload', options.grant), ('signature', options.signature))}
            envelope['validation_only'] = not options.allow_paid
            public_key = bytes.fromhex(os.environ['LOTNEXO_GRANT_PUBLIC_KEY'])
            authorize(envelope, public_key, transport.checksum(options.archive), options.revision)
            transport.stage(operator, options.directory, options.archive, options.revision, grant=envelope)
            transport.dispatch(operator, options.directory, transport.SIGNED_TAG, workflow=transport.SIGNED_WORKFLOW,
                               validation_only=envelope['validation_only'])
        elif options.mode == 'collect':
            transport.collect(operator, options.directory, analysis=True)
        else:
            local = transport.load(options.directory / 'job.json')
            row = operator.row(local['id']) or {}
            if row.get('acknowledged_at'):
                state = 'COLLECTED'
            elif row.get('cleaned_at'):
                state = 'EXPIRED'
            elif row.get('run_id'):
                state = 'CLAIMED_CHECK_RUN'
            elif (options.directory / 'dispatch.json').exists():
                state = 'DISPATCH_UNCONFIRMED_DO_NOT_REPEAT'
            else:
                state = 'NOT_DISPATCHED'
            print(json.dumps({'state': state} | {field: row.get(field) for field in
                             ('run_id', 'acknowledged_at', 'cleaned_at')}))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        raise SystemExit(str(error) if isinstance(error, StopRun) else type(error).__name__) from None
